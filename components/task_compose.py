"""홈·사이드바에서 함께 사용하는 업무 추가 창과 사용자별 자동 저장 초안."""
import re

import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, callback, clientside_callback, ctx, dcc, html, no_update

from components import drafts as draft_ui, todo_ui
from components.history_form import task_options
from services import auth, reporting, store

FIELDS = ('title', 'desc', 'status', 'assignees', 'assignee-extra', 'start', 'due', 'tags', 'parent', 'report')
CONTENT_FIELDS = ('title', 'desc', 'assignee-extra', 'start', 'due', 'tags', 'report')
OUTS = ('open', 'parent_opts', 'parent', 'assignee_opts', 'assignees', 'title', 'desc', 'start', 'due',
        'tags', 'report', 'error', 'error_open', 'toast', 'toast_open', 'tn', 'status', 'extra')


def _out(**values):
    return tuple(values.get(key, no_update) for key in OUTS)


def open_button(context: str = 'global', label: str = '업무 추가', **kwargs):
    style = {'color': 'primary', 'outline': True, **kwargs}
    return dbc.Button([html.I(className='bi bi-check2-square me-1'), label],
                      id={'type': 'task-compose', 'context': context}, **style)


def layout():
    return html.Div([
        dcc.Store(id='tc-focus'),
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle('업무 추가')),
            dbc.ModalBody([
                dbc.Label('업무 제목', html_for='tc-title'),
                dbc.Input(id='tc-title', placeholder='해야 할 일을 적으세요', className='mb-3'),
                dbc.Row([
                    dbc.Col([dbc.Label('담당자', html_for='tc-assignees'),
                             dcc.Dropdown(id='tc-assignees', multi=True, placeholder='담당자 선택')], md=8),
                    dbc.Col([dbc.Label('마감일', html_for='tc-due'), dbc.Input(id='tc-due', type='date')], md=4),
                ], className='g-3 mb-3'),
                html.Div(id='tc-context', className='small text-muted mb-2'),
                html.Details([
                    html.Summary('추가 설정 · 설명, 상위 업무, 보고 목표', className='composer-toggle'),
                    html.Div([
                        dbc.Label('설명', html_for='tc-desc'), dbc.Textarea(id='tc-desc', rows=3, className='mb-3'),
                        dbc.Row([
                            dbc.Col([dbc.Label('상태'), dbc.Select(id='tc-status', value='진행중',
                                options=[{'label': s, 'value': s} for s in store.STATUSES])], md=4),
                            dbc.Col([dbc.Label('시작일'), dbc.Input(id='tc-start', type='date')], md=4),
                            dbc.Col([dbc.Label('태그 (쉼표로 구분)'), dbc.Input(id='tc-tags')], md=4),
                        ], className='g-3 mb-3'),
                        dbc.Label('목록에 없는 담당자 (쉼표로 구분)'),
                        dbc.Input(id='tc-assignee-extra', className='mb-3'),
                        dbc.Label('상위 업무 (선택)'), dcc.Dropdown(id='tc-parent', placeholder='없음', className='mb-3'),
                        dbc.Label('보고 목표'), dbc.Select(id='tc-report', value='', options=[{'label': '없음', 'value': ''}]
                            + [{'label': stage, 'value': stage} for stage in reporting.STAGES]),
                    ], className='pt-3'),
                ], className='compose-options'),
                draft_ui.widget('tc', 'global-task', hint='입력 항목은 5초마다 자동 저장되며, 창을 닫을 때도 저장됩니다.'),
            ]),
            dbc.ModalFooter([
                dbc.Alert(id='tc-error', color='danger', is_open=False, className='w-100 mb-2'),
                dbc.Button('닫기 · 초안 유지', id='tc-cancel', color='secondary', outline=True),
                dbc.Button('업무 등록', id='tc-save', color='primary'),
            ]),
        ], id='tc-modal', is_open=False, size='lg', scrollable=True),
        dbc.Toast(id='tc-toast', header='업무 추가', icon='success', is_open=False, dismissable=True, duration=6000,
                  style={'position': 'fixed', 'bottom': 76, 'right': 16, 'zIndex': 1040}),
    ])


sync_draft = draft_ui.register('tc', [f'tc-{field}' for field in FIELDS],
    content_fields=[f'tc-{field}' for field in CONTENT_FIELDS], events=[Input('tc-modal', 'is_open')])


def _task_from_path(path: str | None) -> int | None:
    match = re.match(r'^/task/(\d+)', path or '')
    return int(match.group(1)) if match else None


@callback(Output('tc-modal', 'is_open'), Output('tc-parent', 'options'), Output('tc-parent', 'value', allow_duplicate=True),
          Output('tc-assignees', 'options'), Output('tc-assignees', 'value', allow_duplicate=True),
          Output('tc-title', 'value', allow_duplicate=True), Output('tc-desc', 'value', allow_duplicate=True),
          Output('tc-start', 'value', allow_duplicate=True), Output('tc-due', 'value', allow_duplicate=True),
          Output('tc-tags', 'value', allow_duplicate=True), Output('tc-report', 'value', allow_duplicate=True),
          Output('tc-error', 'children'), Output('tc-error', 'is_open'),
          Output('tc-toast', 'children'), Output('tc-toast', 'is_open'),
          Output('todo-changed', 'data', allow_duplicate=True),
          Output('tc-status', 'value', allow_duplicate=True), Output('tc-assignee-extra', 'value', allow_duplicate=True),
          Input({'type': 'task-compose', 'context': ALL}, 'n_clicks'), Input('tc-cancel', 'n_clicks'),
          Input('tc-save', 'n_clicks'),
          State('app-url', 'pathname'), *[State('tc-'+field, 'value') for field in FIELDS],
          State('todo-changed', 'data'), prevent_initial_call=True,
          running=[(Output('tc-save', 'disabled'), True, False)])
def act(_open, _cancel, _save, path, title, desc, status, assignees, extra, start, due, tags, parent, report, tn):
    if not ctx.triggered or not ctx.triggered[0]['value']:
        return _out()
    trigger = ctx.triggered_id
    if isinstance(trigger, dict):
        choices = dict(parent_opts=task_options(), assignee_opts=todo_ui.assignee_options(), toast_open=False)
        meaningful = any(str(value or '').strip() for value in (title, desc, extra, start, due, tags, report))
        if meaningful:
            return _out(open=True, **choices, error='', error_open=False)
        me = (auth.current_user() or {}).get('user_id', '')
        return _out(open=True, **choices, parent=_task_from_path(path), assignees=[f'u:{me}'] if me else [],
                    title='', desc='', start=None, due=None, tags='', report='', status='진행중', extra='',
                    error='', error_open=False)
    if trigger == 'tc-cancel':
        return _out(open=False)
    try:
        if report and report not in reporting.STAGES:
            raise ValueError('보고 목표를 확인하세요.')
        task = store.create_task(title, desc or '', status or '진행중', tags=tags or '', parent_id=parent,
                                  start_date=start or '', due_date=due or '',
                                  assignees=todo_ui.assignees_from(assignees, extra))
        if report:
            reporting.set_target(task['id'], report, auth.current_name())
    except ValueError as error:
        return _out(error=str(error), error_open=True)
    toast = [f"#{task['id']} {task['title']} — ", dcc.Link('업무 열기', href=f"/task/{task['id']}")]
    return _out(open=False, parent=None, assignees=[], title='', desc='', start=None, due=None, tags='', report='',
                status='진행중', extra='', error='', error_open=False, toast=toast, toast_open=True, tn=(tn or 0)+1)


@callback(Output('tc-context', 'children'), Input('tc-parent', 'value'), Input('tc-report', 'value'), Input('tc-status', 'value'))
def context(parent, report, status):
    task = store.get_task(parent) if parent else None
    return [html.Span(['상위 업무: ', html.Strong(task['title'])], className='me-3') if task else None,
            html.Span('보고 목표: '+report, className='me-3') if report else None,
            html.Span('상태: '+status) if status and status != '진행중' else None]


clientside_callback('''function(open) {
    if (!open) return window.dash_clientside.no_update;
    return new Promise(resolve => setTimeout(() => {
        const field = document.getElementById('tc-title');
        if (field) field.focus({preventScroll: true});
        resolve(Date.now());
    }, 300));
}''', Output('tc-focus', 'data'), Input('tc-modal', 'is_open'), prevent_initial_call=True)
