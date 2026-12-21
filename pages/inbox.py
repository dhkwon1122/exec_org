"""받은 메일 — POP3 로 가져온 메일의 처리 결과(자동 처리)와 추천(확인 필요), 분류 규칙.
추천 항목(업무 후보·일정(원장님·피플팀장)·임원 부재·임원 정보 변경)은 항목마다 따로 처리하고, 다 봤으면 '처리 완료'."""
import re

import dash
import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, callback, clientside_callback, ctx, dash_table, dcc, html, no_update, Patch

from components import absence_ui, doc_ui, row_form, sched_edit, ui
from services import (absences, auth, db, doc_versions, doc_worker, embed, excel_import, llm, mail_categories,
                      mail_series, mail_threads, mailbox, outbox, reporting, schedule_records, schedules, store)

dash.register_page(__name__, path='/inbox', name='받은 메일', title='업무 기록 · 받은 메일')

KIND = {'schedule': ('일정', 'primary'), 'task': ('업무', 'success'), 'both': ('일정+업무', 'info'),
        'absence': ('임원 부재', 'warning'), 'ignore': ('무시', 'secondary')}
STATUS_COLOR = {'auto': 'success', 'review': 'warning', 'done': 'primary', 'ignored': 'secondary', 'failed': 'danger'}
FILTERS = [('review', '확인 필요'), ('auto', '자동 처리'), ('done', '처리 완료'), ('ignored', '무시'), ('all', '전체')]


def _task_options():
    return [{'label': ('[추적] ' if t['status'] == store.TRACKING else '') + f"#{t['id']} {t['title']}", 'value': t['id']}
            for t in store.list_tasks(status=store.ACTIVE_STATUSES)]


def _user_names() -> list[str]:
    try:
        from services import users
        return [u.get('display_name') or u.get('user_id') for u in users.list_users()]
    except Exception:  # noqa: BLE001 — 사용자 목록을 못 읽어도 직접 적으면 된다
        return []


# 줄 고치기 칸 (components/row_form.py) — 표 칸 대신 입력 칸에서 고르고 적는다
TASK_FIELDS = [
    {'id': 'title', 'label': '업무', 'required': True, 'md': 6},
    {'id': 'due', 'label': '기한', 'type': 'date', 'md': 2},
    {'id': 'assignee', 'label': '담당 (쉼표로 여러 명)', 'md': 4, 'suggest': _user_names},
]
PERSON_FORM = [
    {'id': 'person', 'label': '임원', 'required': True, 'md': 3,
     'suggest': lambda: [p['name'] for p in store.list_people(order='rank', role='all')]},
    {'id': 'field', 'label': '항목', 'md': 2, 'suggest': lambda: list(mailbox.PERSON_FIELDS),
     'placeholder': '직위·소속·별칭·메모 등'},
    {'id': 'value', 'label': '새 값', 'required': True, 'md': 4},
    {'id': 'reason', 'label': '근거', 'md': 3},
]


def _tracking_hint(mail_id: int, task_id) -> list:
    """'추적' 업무에 연결했으면 — 앞으로 같은 메일은 자동으로 이 업무에 연결하도록 권한다."""
    t = store.get_task(int(task_id)) if task_id else None
    if not t or t['status'] != store.TRACKING:
        return []
    m = mailbox.get_mail(mail_id) or {}
    series = mail_series.get(m.get('series_id'))
    if series and series['task_id'] == t['id']:
        return []
    return [' ', dcc.Link([html.I(className='bi bi-arrow-repeat me-1'), '앞으로 오는 같은 메일도 자동으로 이 업무에 연결'],
                          href=f"/mail-series?new={mail_id}&task={t['id']}")]


def layout(mail=None, q=None, **_):
    try:
        mail = int(mail) if mail else None  # 업무의 '출처' 링크(/inbox?mail=…)로 들어오면 그 메일을 바로 연다
    except ValueError:
        mail = None
    cell = {'textAlign': 'left', 'fontSize': '0.85rem', 'fontFamily': 'inherit', 'whiteSpace': 'normal',
            'height': 'auto'}
    return html.Div([
        ui.mail_tabs('/inbox'), dcc.Store(id='ib-sel', data=mail),
        dcc.Store(id='ib-refresh', data=0),
        html.Div([
            html.H3('받은 메일', className='mb-0 me-3', style={'fontSize': '1.6rem', 'fontWeight': 750}),
            dbc.RadioItems(id='ib-filter', value='all' if mail else 'review', inline=True, className='d-flex',
                           inputClassName='btn-check', labelClassName='btn btn-sm btn-outline-secondary me-1',
                           labelCheckedClassName='active', options=[]),
            html.Div(id='ib-status', className='small text-muted ms-auto me-2'),
            dbc.Button([html.I(className='bi bi-arrow-repeat me-1'), '지금 가져오기'], id='ib-fetch', size='sm',
                       color='secondary', outline=True, className='me-2'),
            dbc.Button('분류·자동 처리 설정', href='/settings?tab=mail', size='sm', color='secondary', outline=True),
        ], className='d-flex align-items-center flex-wrap gap-1 mb-3'),
        html.Div([
            html.Span([html.I(className='bi bi-tags me-1'), '분류'], className='small text-muted me-2'),
            dbc.RadioItems(id='ib-cat', value='all', inline=True, className='d-flex flex-wrap',
                           inputClassName='btn-check', labelClassName='btn btn-sm btn-outline-primary me-1 mb-1',
                           labelCheckedClassName='active', options=[], persistence=True, persistence_type='local'),
            dbc.Button(id='ib-cat-run', size='sm', color='link', className='ms-1 p-0 small', style={'display': 'none'}),
            dbc.Input(id='ib-q', type='search', debounce=True, size='sm', className='ms-auto me-3', value=q or '',
                      placeholder='메일 검색 — 제목·보낸 사람·본문 (모든 상태)', style={'maxWidth': '300px'}),
            html.Span(dbc.Switch(id='ib-thread-view', value=True, label='스레드로 묶기', persistence=True,
                                 persistence_type='local', className='small mb-0'),
                      title='RE:/FW: 로 이어진 메일을 한 줄로 모아 봅니다', className='me-3'),
        ], className='d-flex align-items-center flex-wrap mb-2'),
        dcc.Loading(dbc.Alert(id='ib-msg', is_open=False, dismissable=True, className='py-2 small'), type='dot'),
        dbc.Row([
            dbc.Col(html.Div([
                dcc.Store(id='ib-checked', data=[]),
                html.Div([  # 여러 메일을 골라 한 번에 무시·분류
                    dbc.Checkbox(id='ib-chk-all', value=False, label='모두 선택', className='small me-2 mb-0'),
                    html.Span(id='ib-bulk-count', className='small text-muted me-auto'),
                    dbc.Button([html.I(className='bi bi-check2 me-1'), '자동 분류 맞음'], id='ib-bulk-ok', size='sm',
                               color='info', outline=True, className='me-1', disabled=True,
                               title="고른 메일 중 '자동 분류 확인' 표시가 있는 메일을 맞다고 확인 — 목록에서 빠집니다"),
                    dbc.Button([html.I(className='bi bi-slash-circle me-1'), '무시'], id='ib-bulk-ignore', size='sm',
                               color='secondary', outline=True, className='me-1', disabled=True),
                    dbc.Select(id='ib-bulk-cat', size='sm', options=[], placeholder='분류', style={'width': '130px'},
                               className='me-1', disabled=True),
                    dbc.Button('분류 바꾸기', id='ib-bulk-cat-go', size='sm', color='secondary', outline=True,
                               disabled=True),
                    dbc.Button([html.I(className='bi bi-file-earmark-arrow-down me-1'), '원문 다시 읽기'],
                               id='ib-bulk-reread', size='sm', color='secondary', outline=True, disabled=True,
                               title='메일 서버에서 원문을 다시 받아 본문을 새로 읽습니다 (표 읽기가 나아진 뒤 예전 메일에)'),
                ], className='d-flex align-items-center flex-wrap gap-1 mb-2 inbox-bulk'),
                dcc.Store(id='ib-limit', data=PAGE),
                dcc.Loading(html.Div(id='ib-list'), type='dot', delay_show=400),
                dbc.Button(id='ib-more', size='sm', color='secondary', outline=True, className='w-100 mt-1',
                           style={'display': 'none'}),
            ], className='inbox-list-pane'), lg=4),
            dbc.Col(_reader_layout([
                html.Div(id='ib-head'),
                dbc.Alert(id='ib-auto-box', color='info', className='small py-2 mt-2', style={'display': 'none'},
                          children=[  # 규칙·정기 메일 모음이 자동으로 처리한 메일 — 맞는지 한 번 확인
                    html.Div(id='ib-auto-text', className='mb-2'),
                    dbc.Button([html.I(className='bi bi-check2 me-1'), '맞음'], id='ib-auto-ok', size='sm',
                               color='info', className='me-2', title='분류 결과는 그대로 두고 확인 필요 목록에서 뺍니다'),
                    dbc.Button([html.I(className='bi bi-arrow-counterclockwise me-1'), '잘못 분류 — 확인 필요로'],
                               id='ib-auto-bad', size='sm', color='danger', outline=True, className='me-2'),
                    dcc.Link(id='ib-auto-fix', href='/settings?tab=mail', className='small'),
                ]),
                html.Div(id='ib-thread'),
                html.Div(id='ib-ai-box', style={'display': 'none'}, children=[
                    dbc.Card(dbc.CardBody([
                        html.Div([html.I(className='bi bi-stars me-1 text-warning'), 'AI 에게 맡기기'],
                                 className='fw-semibold small mb-1'),
                        html.Div('이 메일로 무엇을 할지 고르세요. 추천 표시는 AI 분류와 본문 모양을 보고 미리 골라 둔 것입니다. '
                                 '결과는 아래에 항목별로 나오고, 항목마다 확인한 뒤 등록합니다. 이미 돌린 분석을 다시 고르면 이전 결과와 '
                                 '아래 피드백을 AI 에게 함께 주고 새로 분석합니다.', className='small text-muted mb-2'),
                        dbc.Checklist(id='ib-ai-actions', options=[], value=[], className='small'),
                        dbc.Textarea(id='ib-ai-feedback', rows=2, className='small mt-2',
                                     placeholder='결과가 틀렸으면 무엇이 틀렸는지 적고 다시 실행하세요 — 예: 10/28 일정은 '
                                                 '피플팀장 일정이 아님 / 부재자는 김영수 부사장 / 업무는 자료 제출 하나뿐'),
                        html.Div(id='ib-ai-history', className='small text-muted mt-1'),
                        html.Div([
                            dbc.Button([html.I(className='bi bi-magic me-1'), 'AI 분석 실행'], id='ib-ai-run',
                                       color='primary', size='sm', className='me-2'),
                            dbc.Button([html.I(className='bi bi-file-earmark-arrow-down me-1'), '원문 다시 읽기'],
                                       id='ib-reread', color='secondary', outline=True, size='sm', className='me-2',
                                       title='메일 서버에서 원문을 다시 받아 본문(표 등)을 새로 읽고 HTML 원문도 저장합니다. '
                                             '분석 결과는 그대로 두니 바뀐 본문으로 보려면 AI 분석을 다시 실행하세요.'),
                            dcc.Loading(html.Span(id='ib-ai-busy', className='small text-muted'), type='dot'),
                        ], className='d-flex align-items-center mt-2'),
                        html.Div(id='ib-ai-summary', className='mt-2'),
                    ]), className='mt-2'),
                ]),
                html.Div(id='ib-attach'),
                html.Div(id='ib-link-box', style={'display': 'none'}, children=[
                    dbc.Card(dbc.CardBody([
                        html.Div([html.I(className='bi bi-link-45deg me-1'), '이 메일과 연결된 업무'],
                                 className='fw-semibold small mb-1'),
                        html.Div(id='ib-linked', className='mb-2'),
                        html.Div(id='ib-rp-box', style={'display': 'none'}, className='mb-2 p-2 border rounded', children=[
                            html.Div([html.I(className='bi bi-megaphone me-1'), '서면 보고로 기록',
                                      html.Span(id='ib-rp-hint', className='text-muted fw-normal ms-2')],
                                     className='fw-semibold small mb-1'),
                            dbc.Row([
                                dbc.Col(dcc.Dropdown(id='ib-rp-task', clearable=False, placeholder='연결된 업무'), md=4),
                                dbc.Col(dbc.Select(id='ib-rp-stage', options=[{'label': x, 'value': x}
                                                                              for x in reporting.STAGES]), md=3),
                                dbc.Col(dbc.ButtonGroup([
                                    dbc.Button('보고 기록', id='ib-rp-add', color='primary', outline=True,
                                               title='그 단계 보고를 마침 (피드백까지 받음) — 날짜는 메일 날짜'),
                                    dbc.Button('대기 중', id='ib-rp-wait', color='warning', outline=True,
                                               title='서면 보고를 올려 두고 피드백을 기다리는 중 — 단계만 기록'),
                                ], className='w-100'), md=5),
                            ], className='g-2'),
                        ]),
                        dbc.Row([
                            dbc.Col(dcc.Dropdown(id='ib-link-task', placeholder='기존 업무에 연결 — 업무 검색'), md=6),
                            dbc.Col(dbc.Button('연결', id='ib-link', color='secondary', outline=True,
                                               className='w-100'), md=2),
                            dbc.Col(dbc.Button('연결하고 처리 완료', id='ib-link-done', color='secondary', outline=True,
                                               className='w-100', title='업무 이력에 연결만 하고 이 메일은 끝낼 때'),
                                    md=4),
                        ], className='g-2 mb-2'),
                        dbc.Button('새 업무로 등록', id='ib-start-new', color='primary', size='sm'),
                        html.Div('연결하거나 만든 업무에는 메일 원문이 "요청" 기록으로 남고, 업무 화면의 출처에 이 메일이 보입니다.',
                                 className='small text-muted mt-2'),
                        html.Hr(className='my-2'),
                        html.Div([html.I(className='bi bi-calendar-event me-1'), '캘린더 일정에 기록으로 연결'],
                                 className='fw-semibold small mb-1'),
                        html.Div(id='ib-sched-linked', className='mb-1'),
                        dbc.Row([
                            dbc.Col(dcc.Dropdown(id='ib-link-sched', placeholder='메일 날짜 앞뒤 2주 일정 · 그 밖은 제목이나 10/28 처럼 검색'),
                                    md=8),
                            dbc.Col(dbc.Button('일정에 연결', id='ib-link-sched-go', color='secondary', outline=True,
                                               className='w-100'), md=4),
                        ], className='g-2'),
                        html.Div('보고 자료·피드백 메일을 그 일정의 기록으로 남깁니다. 이미 업무에 연결한 메일이면 그 기록이 일정에도 '
                                 '묶이고, 아니면 위에서 고른 업무(또는 일정·메일에 나온 임원)에 기록이 남습니다.',
                                 className='small text-muted mt-1'),
                        html.Hr(className='my-2'),
                        html.Div([html.I(className='bi bi-binoculars me-1'), '임원 동향으로 기록',
                                  html.Span(id='ib-trend-done', className='ms-2')], className='fw-semibold small mb-1'),
                        dbc.Row([
                            dbc.Col(dcc.Dropdown(id='ib-trend-people', multi=True,
                                                 placeholder='임원 (메일에 이름·별칭이 나오면 미리 골라 둠)'), md=8),
                            dbc.Col(dbc.Button('동향으로 기록', id='ib-trend', color='secondary', outline=True,
                                               className='w-100'), md=4),
                        ], className='g-2'),
                        html.Div('고른 임원의 기록(임원 화면)에 메일 원문이 "동향"으로 남습니다. 위에서 연결한 업무가 있으면 '
                                 '그 업무에도 걸립니다.', className='small text-muted mt-1'),
                    ]), className='mt-2'),
                ]),
                html.Div(id='ib-task-box', style={'display': 'none'}, children=[
                    html.H6([html.I(className='bi bi-check2-square me-1'), '새 업무 등록 · AI 후보 / 직접 입력',
                             html.Span(id='ib-task-done', className='ms-2')], className='mt-3'),
                    dbc.Row([
                        dbc.Col(dcc.Dropdown(id='ib-parent', placeholder='상위 업무 (비우면 최상위 업무)'), md=8),
                    ], className='g-2 mb-1'),
                    html.Div(id='ib-parent-hint', className='small mb-2'),
                    html.Div(id='ib-tasks-edited'),
                    row_form.editor('ib-tasks', TASK_FIELDS, add_label='업무 추가'),
                    dash_table.DataTable(id='ib-tasks', editable=True, row_deletable=True, data=[],
                                         columns=[row_form.EDIT_COLUMN,
                                                  {'name': '등록', 'id': 'reg', 'editable': False},
                                                  {'name': '업무', 'id': 'title'}, {'name': '기한(YYYY-MM-DD)', 'id': 'due'},
                                                  {'name': '담당 (쉼표로 여러 명)', 'id': 'assignee'}],
                                         style_cell=cell, style_data_conditional=[row_form.EDIT_STYLE]),
                    html.Div([
                        dbc.Button([html.I(className='bi bi-check2 me-1'), '업무로 등록'], id='ib-task-create',
                                   color='primary', size='sm', className='me-2'),
                        html.Span('✎ 로 줄을 고치거나 칸을 바로 고친 뒤 등록하세요. 만들지 않을 줄은 ×. 이미 등록한 줄을 고쳐 '
                                  '다시 누르면 그 업무의 제목·기한·담당을 고칩니다. 메일 원문은 만든 업무마다 "요청" 기록으로 남습니다.',
                                  className='small text-muted'),
                    ], className='mt-1 d-flex align-items-center flex-wrap'),
                ]),
                html.Div(id='ib-sched-box', style={'display': 'none'}, children=[
                    html.Div([
                        html.H6([html.I(className='bi bi-calendar-event me-1'), '일정',
                                 html.Span(id='ib-sched-done', className='ms-2')], className='mb-0 me-3'),
                        dbc.RadioItems(id='ib-sched-owner', inline=True, className='small', value=None,
                                       options=[{'label': f'{v} 일정', 'value': k}
                                                for k, v in schedules.OWNERS.items()]
                                       + [{'label': '임원 부재', 'value': 'absence'}]),
                    ], className='d-flex align-items-center flex-wrap mt-3 mb-1'),
                    html.Div(id='ib-sched-body', children=[
                    html.Div(id='ib-sched-note', className='small text-muted mb-1'),
                    sched_edit.editor('ib-sched'),
                    dash_table.DataTable(id='ib-sched', editable=True, row_deletable=True, data=[],
                                         columns=[sched_edit.EDIT_COLUMN,
                                                  {'name': '상태', 'id': 'state_label', 'editable': False},
                                                  {'name': '날짜', 'id': 'date'},
                                                  {'name': '마지막 날', 'id': 'end_date'},
                                                  {'name': '시작', 'id': 'start_time'},
                                                  {'name': '종료', 'id': 'end_time'}, {'name': '일정', 'id': 'title'},
                                                  {'name': '장소', 'id': 'location'},
                                                  {'name': '참석자', 'id': 'attendees'}, {'name': '세부', 'id': 'details'},
                                                  {'name': '검증', 'id': 'note', 'editable': False}],
                                         style_table={'overflowX': 'auto'}, style_cell={**cell, 'fontSize': '0.8rem'},
                                         style_data_conditional=[sched_edit.EDIT_STYLE]),
                    dbc.Button([html.I(className='bi bi-check2 me-1'), '일정에 반영'], id='ib-sched-apply',
                               color='primary', size='sm', className='mt-1'),
                    ]),
                    html.Div('임원 부재로 옮겼습니다 — 아래 임원 부재 표에서 확인하고 반영하세요. 원장님·피플팀장 일정을 '
                             '고르면 일정 표로 돌아갑니다.', id='ib-sched-moved', className='small text-muted',
                             style={'display': 'none'}),
                ]),
                html.Div(id='ib-abs-box', style={'display': 'none'}, children=[
                    html.H6([html.I(className='bi bi-person-dash me-1'), '임원 부재',
                             html.Span(id='ib-abs-done', className='ms-2')], className='mt-3'),
                    html.Div(id='ib-abs-note', className='small text-muted mb-1'),
                    html.Div(id='ib-abs-edited'),
                    row_form.editor('ib-abs', absence_ui.form_fields(), add_label='부재 추가'),
                    dash_table.DataTable(id='ib-abs', editable=True, row_deletable=True, data=[],
                                         columns=absence_ui.TABLE_COLUMNS,
                                         style_table={'overflowX': 'auto'}, style_cell={**cell, 'fontSize': '0.8rem'},
                                         style_data_conditional=[
                                             row_form.EDIT_STYLE,
                                             {'if': {'filter_query': '{state} = "update"'},
                                              'backgroundColor': 'rgba(13,110,253,.08)'},
                                             {'if': {'filter_query': '{state} = "unknown"'},
                                              'backgroundColor': 'rgba(220,53,69,.08)'},
                                             {'if': {'filter_query': '{state} = "overlap"'},
                                              'backgroundColor': 'rgba(255,193,7,.12)'},
                                             {'if': {'filter_query': '{state} = "same"'}, 'color': '#888'}]),
                    html.Div([
                        dbc.Button([html.I(className='bi bi-check2 me-1'), '부재 일정에 등록'], id='ib-abs-apply',
                                   color='primary', size='sm', className='me-2'),
                        html.Span(f"종류: {', '.join(absences.KINDS)} · 시간대는 선택(예: 09:00~12:00, 오후) · 임원 이름을 고치면 다시 찾습니다. "
                                  '이미 있는 부재와 임원을 못 찾은 줄은 건너뛰고, 이 메일로 등록한 줄을 고쳐 다시 누르면 그 부재를 고칩니다.',
                                  className='small text-muted'),
                    ], className='mt-1 d-flex align-items-center flex-wrap'),
                ]),
                html.Div(id='ib-person-box', style={'display': 'none'}, children=[
                    html.H6([html.I(className='bi bi-person-gear me-1'), '임원 정보 변경',
                             html.Span(id='ib-person-done', className='ms-2')], className='mt-3'),
                    html.Div(id='ib-person-edited'),
                    row_form.editor('ib-person', PERSON_FORM, add_label='변경 추가'),
                    dash_table.DataTable(id='ib-person', editable=True, row_deletable=True, data=[],
                                         columns=[row_form.EDIT_COLUMN,
                                                  {'name': '상태', 'id': 'state_label', 'editable': False},
                                                  {'name': '임원', 'id': 'person'}, {'name': '항목', 'id': 'field'},
                                                  {'name': '지금 값', 'id': 'current', 'editable': False},
                                                  {'name': '새 값', 'id': 'value'}, {'name': '근거', 'id': 'reason'}],
                                         style_table={'overflowX': 'auto'}, style_cell={**cell, 'fontSize': '0.8rem'},
                                         style_data_conditional=[
                                             row_form.EDIT_STYLE,
                                             {'if': {'filter_query': '{state} = "unknown"'},
                                              'backgroundColor': 'rgba(220,53,69,.08)'},
                                             {'if': {'filter_query': '{state} = "same"'}, 'color': '#888'}]),
                    html.Div([
                        dbc.Button([html.I(className='bi bi-check2 me-1'), '임원 정보에 반영'], id='ib-person-apply',
                                   color='primary', size='sm', className='me-2'),
                        html.Span('항목: 직위·소속은 바꾸고, 별칭은 더하고, 메모는 날짜와 함께 덧붙입니다. 그 밖의 이름은 '
                                  '임원의 "추가 항목"으로. 반영하지 않을 줄은 × 로 지우세요.', className='small text-muted'),
                    ], className='mt-1 d-flex align-items-center flex-wrap'),
                ]),
                html.Div(id='ib-pending', className='small mt-3'),
                html.Div(id='ib-actions', className='mt-2', style={'display': 'none'}, children=[
                    dbc.Button([html.I(className='bi bi-check2-all me-1'), '처리 완료'], id='ib-complete',
                               color='primary', className='me-2',
                               title='이 메일은 다 봤음 — 확인 필요 목록과 알림 숫자에서 빠집니다'),
                    dbc.Button('무시', id='ib-ignore', color='secondary', outline=True, className='me-2'),
                    dbc.Button('다시 확인 필요로', id='ib-reopen', color='secondary', outline=True, className='me-2'),
                    dbc.Button([html.I(className='bi bi-reply me-1'), '회신'], id='ib-reply', color='secondary',
                               outline=True, className='me-2'),
                    dbc.Button('이 보낸 사람으로 규칙 만들기', id='ib-rule-link', href='/settings?tab=mail', color='secondary', outline=True),
                ]),
                html.Details([html.Summary('메일 본문', className='small mt-3'),
                              html.Pre(id='ib-body', className='small bg-body-tertiary p-2 rounded',
                                       style={'whiteSpace': 'pre-wrap', 'maxHeight': '50vh', 'overflowY': 'auto'})],
                             id='ib-body-box', style={'display': 'none'}),
                html.Details([html.Summary('원문 모양으로 보기 (표·서식 그대로)', className='small mt-2'),
                              # 메일 HTML 은 샌드박스 iframe 안에서만 — 스크립트·바깥 그림·링크 이동 없이 모양만
                              html.Iframe(id='ib-body-html', sandbox='', className='w-100 border rounded bg-white',
                                          style={'height': '60vh'})],
                             id='ib-html-box', style={'display': 'none'}),
            ]), lg=8),
        ], className='inbox-workspace g-3'),

    ])


def _reader_layout(children):
    """기존 입력·콜백을 유지하며 읽기, 추천 등록, 연결 관리의 작업 영역을 나눈다."""
    nodes = {node.id: node for node in children}
    body = nodes['ib-body-box']
    body.open = True
    body.className = 'mail-source'
    body.children[0].className = 'mail-source-title'
    body.children[1].className = 'mail-message-text'
    body.children[1].style = {'whiteSpace': 'pre-wrap'}
    nodes['ib-html-box'].className = 'detail-section mail-html-source'
    nodes['ib-html-box'].children[0].className = 'detail-section-title'

    links = nodes['ib-link-box']
    groups = [[]]
    for node in links.children[0].children.children:
        if isinstance(node, html.Hr):
            groups.append([])
        else:
            groups[-1].append(node)
    links.children = [ui.detail_section(group[0], group[1:], open=index == 0)
                      for index, group in enumerate(groups)]

    for key in ('ib-task-box', 'ib-abs-box', 'ib-person-box'):
        box = nodes[key]
        footer = box.children[-1]
        action, help_text = footer.children
        footer.children = [action, html.Details([html.Summary('등록 안내'), help_text], className='inline-help')]
        footer.className = 'd-flex align-items-center flex-wrap gap-3 mt-3'

    analysis = nodes['ib-ai-box']
    controls = analysis.children[0].children.children
    analysis.children = ui.detail_section('분석 설정 · 다시 분석', [
        html.P('추출할 항목을 고르고 분석하세요. 수정할 점이 있으면 함께 적어 다시 분석할 수 있습니다.',
               className='small text-muted'), *controls[2:]])

    actions = nodes['ib-actions']
    complete, ignore, reopen, reply, rule = actions.children
    complete.children = [html.I(className='bi bi-check2-all me-1'), '메일 처리 완료']
    complete.className = ''
    reply.className = ''
    actions.className = 'mail-actionbar'
    actions.children = [
        html.Div([reply, dbc.DropdownMenu([
            dbc.DropdownMenuItem('무시', id=ignore.id),
            dbc.DropdownMenuItem('다시 확인 필요로', id=reopen.id),
            dbc.DropdownMenuItem(divider=True),
            dbc.DropdownMenuItem('보낸 사람 규칙 만들기', id=rule.id, href='/settings?tab=mail'),
        ], label='더 보기', color='light', size='sm')], className='d-flex align-items-center gap-2'),
        complete,
    ]
    return html.Div([
        html.Div([html.I(className='bi bi-envelope-open'), html.H5('메일을 선택하세요'),
                  html.P('왼쪽 목록에서 메일을 선택하면 내용과 처리할 항목을 확인할 수 있습니다.')],
                 id='ib-empty-state', className='reader-empty'),
        html.Div([
            html.Div(nodes['ib-head'], className='mail-reader-heading'), nodes['ib-auto-box'], actions,
            dbc.Tabs([dbc.Tab(label='메일 내용', tab_id='content', id='ib-tab-content'),
                      dbc.Tab(label='추천·등록', tab_id='results', id='ib-tab-results'),
                      dbc.Tab(label='연결·관리', tab_id='links', id='ib-tab-links')], id='ib-detail-tabs', active_tab='content',
                     className='mail-detail-tabs'),
            html.Div([
                nodes['ib-body-box'], nodes['ib-html-box'],
                ui.detail_section('첨부 자료', nodes['ib-attach'], open=True, id='ib-attachment-section'),
                ui.detail_section('이전 대화', nodes['ib-thread'], id='ib-thread-section'),
            ], id='ib-view-content', className='mail-view'),
            html.Div([
                html.P('추천 항목을 확인하고 필요한 것만 등록하세요. 메일 처리 완료는 상단에서 별도로 할 수 있습니다.',
                       className='small text-muted mb-3'),
                nodes['ib-pending'],
                *[nodes[key] for key in ('ib-task-box', 'ib-sched-box', 'ib-abs-box', 'ib-person-box')],
                analysis,
            ], id='ib-view-results', className='mail-view mail-results', style={'display': 'none'}),
            html.Div([html.Div(id='ib-series-context', className='small mb-3'), links],
                     id='ib-view-links', className='mail-view', style={'display': 'none'}),
        ], id='ib-reader-shell', style={'display': 'none'}),
    ], className='mail-reader')


@callback(Output('ib-series-context', 'children'), Input('ib-sel', 'data'), Input('ib-refresh', 'data'))
def series_context(sel, _):
    mail = mailbox.get_mail(sel) if sel else None
    return _series_line(mail) if mail else None


@callback(Output('ib-reader-shell', 'style'), Output('ib-empty-state', 'style'), Input('ib-sel', 'data'))
def reader_visibility(sel):
    exists = bool(sel and mailbox.get_mail(sel))
    return ({}, {'display': 'none'}) if exists else ({'display': 'none'}, {})


@callback(Output('ib-detail-tabs', 'active_tab'), Input('ib-sel', 'data'),
          Input('ib-start-new', 'n_clicks'), prevent_initial_call=True)
def reader_destination(_sel, _new):
    return 'results' if ctx.triggered_id == 'ib-start-new' and _new else 'content'


clientside_callback('''function(tab) {
    const hide = {display:'none'};
    return ['content', 'results', 'links'].map(name => name === tab ? {} : hide);
}''', Output('ib-view-content', 'style'), Output('ib-view-results', 'style'), Output('ib-view-links', 'style'),
    Input('ib-detail-tabs', 'active_tab'))


@callback(Output('ib-attachment-section', 'style'), Output('ib-thread-section', 'style'),
          Input('ib-attach', 'children'), Input('ib-thread', 'children'))
def supplementary_visibility(attachments, thread):
    return ({} if attachments else {'display': 'none'}, {} if thread else {'display': 'none'})


# ── 목록 ──────────────────────────────────────────────────────────────

PAGE = 50  # 목록은 한 번에 이만큼 — 많이 그리면 화면(Dash)이 느려진다. 나머지는 '더 보기'


@callback(Output('ib-limit', 'data'), Input('ib-filter', 'value'), Input('ib-cat', 'value'),
          Input('ib-more', 'n_clicks'), Input('ib-q', 'value'), State('ib-limit', 'data'), prevent_initial_call=True)
def page_limit(_f, _c, _m, _q, limit):
    return (limit or PAGE) + PAGE if ctx.triggered_id == 'ib-more' else PAGE


# 메일을 고르면 목록은 다시 그리지 않고 강조 표시만 브라우저에서 옮긴다
clientside_callback(
    """function(sel, ids) { return ids.map(function(i) { return i.id === sel; }); }""",
    Output({'type': 'ib-mail', 'id': ALL}, 'active'), Input('ib-sel', 'data'), State({'type': 'ib-mail', 'id': ALL}, 'id'))


@callback(Output('ib-list', 'children'), Output('ib-filter', 'options'), Output('ib-status', 'children'),
          Output('ib-cat', 'options'), Output('ib-cat-run', 'children'), Output('ib-cat-run', 'style'),
          Output('ib-more', 'children'), Output('ib-more', 'style'),
          Input('ib-filter', 'value'), Input('ib-refresh', 'data'), Input('ib-cat', 'value'),
          Input('ib-thread-view', 'value'), Input('ib-limit', 'data'), Input('ib-q', 'value'), State('ib-sel', 'data'),
          State('ib-checked', 'data'))
def render_list(flt, _, cat='all', threaded=True, limit=PAGE, q='', sel=None, checked=None):
    checked = set(checked or [])
    terms = store.search_terms(q or '')
    if threaded:
        try:  # 이전 버전에서 받은 메일도 스레드로 — 다른 화면 갱신이 하고 있으면 기다리지 않는다
            mail_threads.ensure_all(wait=False)
        except Exception:  # noqa: BLE001 — 스레드 없이도 목록은 보여 준다
            pass
    c = mailbox.counts()
    opts = [{'label': f'{label} {c.get(k, 0)}' if k != 'all' else label, 'value': k} for k, label in FILTERS]
    statuses = None if flt == 'all' or terms else [flt]  # 검색은 처리 완료·무시한 메일까지
    with_auto = flt == 'review' and not terms  # 확인 필요에는 자동 분류를 아직 확인하지 않은 메일도
    n_auto = mailbox.auto_check_count()
    if n_auto:
        opts = [{**o, 'label': f"{o['label']} · 자동 {n_auto}"} if o['value'] == 'review' else o for o in opts]
    cats = mail_categories.list_categories()
    names = {x['id']: x['name'] for x in cats}
    cc = mail_categories.counts(statuses, auto_check=with_auto)
    cat_opts = [{'label': f"전체 {sum(cc.values())}", 'value': 'all'}] + \
        [{'label': f"{x['name']} {cc.get(x['id'], 0)}", 'value': str(x['id'])} for x in cats] + \
        ([{'label': f"미분류 {cc[None]}", 'value': 'none'}] if cc.get(None) else [])
    if cat not in [o['value'] for o in cat_opts]:
        cat = 'all'
    waiting = mail_categories.pending_count()
    run = (f'미분류 {waiting}통 지금 분류', {}) if waiting else ('', {'display': 'none'})
    limit = limit or PAGE
    mails = mailbox.list_mails(statuses, limit=limit + 1, query=q or '', auto_check=with_auto,
                               category=None if cat == 'all' else (cat if cat == 'none' else int(cat)))
    more = ([html.I(className='bi bi-chevron-down me-1'), f'더 보기 ({PAGE}통 더)'], {}) if len(mails) > limit else ('', {'display': 'none'})
    mails = mails[:limit]
    if mailbox.is_configured():
        lr = mailbox.last_run()
        st = (f"POP3 {mailbox.settings()['user']} · {mailbox.settings()['minutes']}분마다"
              + (f" · 마지막 확인 {lr['at']}" + ('' if lr.get('ok') else f" (실패: {lr.get('error', '')[:60]})")
                 if lr else ''))
    else:
        st = 'POP3 미설정 (.env 의 MAIL_POP3_*) — 자동으로 가져오지 않습니다'
    ds = doc_worker.status()
    if ds['minutes'] and llm.is_configured():
        last = ds['last']
        st = [st, html.Br(), f"첨부 문서 자동 요약: {ds['minutes']}분 동안 입력이 없으면 하나씩"
              + (f" · 대기 {ds['pending']}개" if ds['pending'] else ' · 대기 없음')
              + (f" · 마지막 {last['at']} " + (last.get('filename', '') if last.get('ok') else f"(실패: {last.get('error', '')[:60]})")
                 if last else '')]
    similar, sem_note = [], None
    if terms and embed.is_configured():  # 글자가 같지 않아도 뜻이 비슷한 메일 (services/embed.py)
        try:
            similar = mailbox.similar_mails(q, exclude={m['id'] for m in mails}, limit=10)
            if cat != 'all':
                similar = [m for m in similar if str(m['category_id'] or 'none') == cat]
        except embed.EmbedError as e:
            sem_note = html.Div(f'뜻이 비슷한 메일은 찾지 못했습니다 — {e}', className='small text-warning mb-1')
    if not mails and not similar:
        return html.Div([sem_note, html.Div(f"'{q}' 이(가) 들어 있는 메일이 없습니다." if terms else '메일이 없습니다.',
                                            className='small text-muted')]), opts, st, cat_opts, *run, *more

    sizes = mail_threads.sizes([m['thread_key'] for m in mails]) if threaded else {}

    def item(m, n=0):
        kind = KIND.get(m['kind'])
        row = dbc.ListGroupItem([
            html.Div([
                ui.score_badge(m['score']) if 'score' in m else None,
                dbc.Badge(mailbox.STATUS.get(m['status'], m['status']), color=STATUS_COLOR.get(m['status'], 'light'),
                          className='me-1'),
                dbc.Badge(kind[0], color=kind[1], className='me-1') if kind else None,
                dbc.Badge([html.I(className='bi bi-robot me-1'), '자동 분류 확인'], color='info', className='me-1',
                          title='규칙·정기 메일 모음이 자동으로 처리했습니다 — 맞는지 확인하세요') if _auto(m) else None,
                html.Span([html.I(className='bi bi-chat-left-text me-1'), n], className='small text-muted me-1',
                          title=f'같은 스레드의 메일 {n}통') if n > 1 else None,
                html.Span(m['received_at'] or m['mail_date'], className='small text-muted ms-auto',
                          title=f"받은 시각 {m['received_at']} · 메일 날짜 {m['mail_date']}"),
            ], className='d-flex align-items-center mb-1'),
            html.Div(m['subject'], className='fw-semibold text-truncate'),
            html.Div(mailbox.sender_name(m['sender']), className='small text-muted text-truncate'),
            html.Div(m['reason'], className='small text-info text-truncate', title=m['reason'])
            if _auto(m) and m['reason'] else None,
            html.Div(mailbox.snippet(m['body'], terms), className='small text-muted text-truncate')
            if terms else None,
        ], id={'type': 'ib-mail', 'id': m['id']}, n_clicks=0, action=True, active=m['id'] == sel,
            className='py-2 flex-grow-1 min-w-0 border-0')
        # 체크박스는 메일 줄 밖에 — 누를 때 메일이 열리지 않게
        return html.Div([dbc.Checkbox(id={'type': 'ib-chk', 'id': m['id']}, value=m['id'] in checked,
                                      className='ms-2 mt-2'), row],
                        className='list-group-item p-0 d-flex align-items-start inbox-row')

    def items(ms):
        if not threaded:
            return [item(m) for m in ms]
        out = []
        for g in mail_threads.group(ms):  # 스레드의 가장 최근 메일 한 줄 + 나머지는 펼쳐 보기
            out.append(item(g[0], sizes.get(g[0]['thread_key'], len(g))))
            if len(g) > 1:
                open_ = any(m['id'] == sel for m in g[1:])
                out.append(html.Details([
                    html.Summary(f'이 스레드의 이전 메일 {len(g) - 1}통', className='small text-muted ps-5 py-1'),
                    html.Div([item(m) for m in g[1:]], className='inbox-thread'),
                ], open=open_, className='list-group-item p-0 inbox-thread-more'))
        return out

    if terms:  # 검색 결과는 분류로 나누지 않고 최근 순으로 + 뜻이 비슷한 메일
        head = html.Div(f"'{q}' 검색 결과 {len(mails)}통{' 이상' if more[1] == {} else ''} · 모든 상태",
                        className='small text-muted mb-1')
        sim = [html.Div([html.I(className='bi bi-stars me-1'), f'뜻이 비슷한 메일 {len(similar)}통',
                         html.Span(' — 검색어가 그대로 들어 있지 않아도 내용이 가까운 메일', className='text-muted')],
                        className='small fw-semibold mt-3 mb-1'),
               dbc.ListGroup([item(m) for m in similar])] if similar else []
        return (html.Div([sem_note, head, dbc.ListGroup(items(mails)) if mails else None, *sim]),
                opts, st, cat_opts, *run, *more)
    if cat != 'all':
        return dbc.ListGroup(items(mails)), opts, st, cat_opts, *run, *more
    groups: dict = {}  # 전체 — 분류별로 모아서 (분류 순서대로, 미분류는 끝에)
    for m in mails:
        groups.setdefault(m['category_id'] if m['category_id'] in names else None, []).append(m)
    order = [x['id'] for x in cats if x['id'] in groups] + ([None] if None in groups else [])
    view = [html.Details([
        html.Summary([html.Span(names.get(k, '미분류'), className='fw-semibold me-2'),
                      dbc.Badge(len(groups[k]), color='light', text_color='dark', className='border')],
                     className='small mb-1'),
        dbc.ListGroup(items(groups[k]), className='mb-2'),
    ], open=True) for k in order]
    return html.Div(view), opts, st, cat_opts, *run, *more


# ── 여러 메일 한 번에 (무시·분류) ──────────────────────────────────────

@callback(Output('ib-checked', 'data'), Output('ib-bulk-count', 'children'), Output('ib-bulk-ignore', 'disabled'),
          Output('ib-bulk-cat', 'disabled'), Output('ib-bulk-cat-go', 'disabled'), Output('ib-bulk-cat', 'options'),
          Output('ib-bulk-reread', 'disabled'), Output('ib-bulk-ok', 'disabled'),
          Input({'type': 'ib-chk', 'id': ALL}, 'value'), State({'type': 'ib-chk', 'id': ALL}, 'id'))
def checked_mails(values, ids):
    picked = [i['id'] for i, v in zip(ids or [], values or []) if v]
    opts = [{'label': '미분류', 'value': ''}] + [{'label': c['name'], 'value': str(c['id'])}
                                                for c in mail_categories.list_categories()]
    none = not picked
    return picked, f'{len(picked)}통 선택' if picked else '', none, none, none, opts, none, none


@callback(Output({'type': 'ib-chk', 'id': ALL}, 'value'), Input('ib-chk-all', 'value'),
          State({'type': 'ib-chk', 'id': ALL}, 'id'), prevent_initial_call=True)
def check_all(on, ids):
    return [bool(on)] * len(ids or [])


@callback(Output('ib-refresh', 'data', allow_duplicate=True), Output('ib-msg', 'children', allow_duplicate=True),
          Output('ib-msg', 'is_open', allow_duplicate=True), Output('ib-msg', 'color', allow_duplicate=True),
          Output('ib-checked', 'data', allow_duplicate=True), Output('ib-chk-all', 'value'),
          Input('ib-bulk-ignore', 'n_clicks'), Input('ib-bulk-cat-go', 'n_clicks'), Input('ib-bulk-ok', 'n_clicks'),
          State('ib-checked', 'data'), State('ib-bulk-cat', 'value'), State('ib-refresh', 'data'),
          prevent_initial_call=True)
def bulk_action(_i, _c, _ok, picked, cat, n):
    """고른 메일을 한 번에 — 자동 분류 맞음, 무시, 또는 분류 바꾸기 (아직 확인 전인 메일은 그 분류의 처리를 다시)."""
    nu = no_update
    if not picked or not (ctx.triggered and ctx.triggered[0]['value']):
        return nu, nu, nu, nu, nu, nu
    by = auth.current_name() or ''
    if ctx.triggered_id == 'ib-bulk-ok':
        k = mailbox.confirm_auto(picked)
        if not k:
            return nu, "고른 메일 중 '자동 분류 확인' 표시가 있는 메일이 없습니다.", True, 'warning', nu, nu
        return (n or 0) + 1, f'자동 분류가 맞다고 확인했습니다 — {k}통이 확인 필요 목록에서 빠졌습니다.', True, 'success', [], False
    if ctx.triggered_id == 'ib-bulk-ignore':
        for mid in picked:
            mailbox.ignore(mid, by)
        return (n or 0) + 1, f'{len(picked)}통을 무시했습니다.', True, 'secondary', [], False
    if cat is None:
        return nu, '바꿀 분류를 고르세요.', True, 'warning', nu, nu
    redone = failed = 0
    for mid in picked:
        mail_categories.set_category(mid, int(cat) if cat else None, 'manual')
        try:
            redone += mailbox.reprocess_category(mid)
        except Exception:  # noqa: BLE001 — 분류는 바뀌었다. 처리는 'AI 에게 맡기기'로 다시 할 수 있다
            failed += 1
    name = next((c['name'] for c in mail_categories.list_categories() if str(c['id']) == cat), '미분류')
    msg = f"{len(picked)}통을 '{name}'(으)로 옮겼습니다" + (f' — {redone}통은 그 분류에 맞게 다시 처리했습니다' if redone else '') \
        + (f' ({failed}통은 처리 실패 — 메일에서 다시 하세요)' if failed else '') + '.'
    return (n or 0) + 1, msg, True, 'success' if not failed else 'warning', [], False


@callback(Output('ib-sel', 'data'), Input({'type': 'ib-mail', 'id': ALL}, 'n_clicks'),
          Input({'type': 'ib-th', 'id': ALL}, 'n_clicks'), prevent_initial_call=True)
def pick(_, _th):
    if not isinstance(ctx.triggered_id, dict) or not ctx.triggered[0]['value']:
        return no_update
    return ctx.triggered_id['id']


# ── 상세 ──────────────────────────────────────────────────────────────

@callback(Output('ib-head', 'children'), Output('ib-task-box', 'style'), Output('ib-tasks', 'data'),
          Output('ib-parent', 'options'), Output('ib-parent', 'value'), Output('ib-sched-box', 'style'),
          Output('ib-sched', 'data'), Output('ib-sched-note', 'children'), Output('ib-actions', 'style'),
          Output('ib-complete', 'style'), Output('ib-ignore', 'style'), Output('ib-reopen', 'style'),
          Output('ib-body', 'children'), Output('ib-body-box', 'style'), Output('ib-parent-hint', 'children'),
          Output('ib-sched-owner', 'value'), Output('ib-sched-body', 'style'), Output('ib-sched-moved', 'style'),
          Input('ib-sel', 'data'), Input('ib-refresh', 'data'), Input('ib-start-new', 'n_clicks'))
def render_detail(sel, _, _new=None):
    hide, show = {'display': 'none'}, {}
    m = mailbox.get_mail(sel) if sel else None
    if m is None:
        return (html.Div('왼쪽에서 메일을 고르세요.', className='text-muted small'), hide, [], [], None, hide, [], '',
                hide, hide, hide, hide, '', hide, None, None, show, hide)
    open_ = m['status'] in ('review', 'failed')
    kind = KIND.get(m['kind'])
    head = html.Div([
        html.H4(m['subject'], className='mail-subject'),
        html.Div([html.Span(m['sender'], className='mail-sender'),
                  html.Span(m['mail_date'], className='mail-date', title='받은 시각 '+str(m['received_at']))],
                 className='mail-envelope-meta'),
        html.Div([dbc.Badge(mailbox.STATUS.get(m['status'], m['status']), color=STATUS_COLOR.get(m['status'], 'light'),
                            className='me-1'),
                  dbc.Badge(kind[0], color=kind[1], className='me-2') if kind else None,
                  html.Span(m['reason'], title=m['reason'], className='mail-reason')], className='mail-badges'),
        html.Div([
            html.Span([html.I(className='bi bi-tags me-1'), '분류'], className='small text-muted me-2'),
            dbc.Select(id={'type': 'ib-cat-sel', 'id': m['id']}, size='sm', style={'width': '160px'},
                       value=str(m['category_id']) if m['category_id'] else '',
                       options=[{'label': '미분류', 'value': ''}] + [{'label': c['name'], 'value': str(c['id'])}
                                                                    for c in mail_categories.list_categories()]),
            html.Span(mail_categories.SOURCES.get(m['category_source'], ''), className='small text-muted ms-2'),
        ], className='d-flex align-items-center mt-2'),

        html.Div(f"처리: {m['handled_by']} {m['handled_at']}", className='small text-muted mt-1')
        if m['handled_at'] else None,
        dbc.Alert(m['error'], color='danger', className='small py-1 mt-2 mb-0') if m['error'] else None,
    ], className='mail-message-head')
    manual = ctx.triggered_id == 'ib-start-new' if _new else False
    wants_task = manual or m['kind'] in ('task', 'both') or not m['kind'] or m['suggestion'].get('requested_tasks')
    tasks = m['suggestion'].get('tasks') or []
    if manual and not tasks:
        tasks = [{'title': mailbox.clean_subject(m['subject']), 'due': '', 'assignee': ''}]
    sched_rows, note, owner = [], '', None
    if m['schedule_import_id']:
        imp = schedules.get_import(m['schedule_import_id'])
        owner = imp['owner'] if imp else None
        if imp and imp['status'] == 'done':
            sched_rows = sched_edit.table_rows(imp)
            note = imp['error'] or ''
        elif imp:
            note = f"일정 정리 실패: {imp['error']}"
    show_sched = bool(m['schedule_import_id']) and (open_ or bool(sched_rows))
    sug = m['suggestion']
    moved = bool(sug.get('schedule_as_absence'))  # 일정 표를 임원 부재로 옮겼음
    if moved:
        owner = 'absence'
    parent = sug['parent_choice'] if 'parent_choice' in sug else sug.get('parent_task_id')  # 사람이 고른 상위 업무가 먼저
    return (head, show if wants_task and (open_ or tasks) else hide, _task_rows(tasks), _task_options(), parent,
            show if show_sched else hide, sched_rows, note, show,
            show if open_ else hide, show if open_ else hide, hide if open_ else show,
            m['body'], show, _parent_hint(sug), owner, hide if moved else show, show if moved else hide)


def _auto(m: dict) -> bool:
    """규칙·정기 메일 모음이 자동으로 처리했고 아직 확인하지 않은 메일."""
    return bool(m.get('auto_check')) and m['status'] not in ('review', 'failed', 'skipped')


@callback(Output('ib-auto-box', 'style'), Output('ib-auto-text', 'children'), Output('ib-auto-fix', 'children'),
          Output('ib-auto-fix', 'href'), Input('ib-sel', 'data'), Input('ib-refresh', 'data'))
def auto_box(sel, _):
    m = mailbox.get_mail(sel) if sel else None
    if not m or not _auto(m):
        return {'display': 'none'}, None, None, '/settings?tab=mail'
    series = mail_series.get(m['series_id']) if m['series_id'] and m['handled_by'] == mail_series.FILED_BY else None
    what = f"정기 메일 모음 '{series['name']}'에 넣고 처리 완료로" if series else \
        f"규칙으로 '{mailbox.STATUS.get(m['status'], m['status'])}'(으)로"
    text = [html.I(className='bi bi-robot me-1'), html.B('자동 분류됨 — 맞는지 확인하세요. '),
            f'이 메일은 {what} 두었습니다.', html.Div(m['reason'], className='text-muted') if m['reason'] else None]
    if series:
        return {}, text, '모음 조건 보기·고치기', f"/mail-series?series={series['id']}"
    return {}, text, '분류 규칙 고치기', '/settings?tab=mail'


@callback(Output('ib-refresh', 'data', allow_duplicate=True), Output('ib-msg', 'children', allow_duplicate=True),
          Output('ib-msg', 'is_open', allow_duplicate=True), Output('ib-msg', 'color', allow_duplicate=True),
          Input('ib-auto-ok', 'n_clicks'), Input('ib-auto-bad', 'n_clicks'), State('ib-sel', 'data'),
          State('ib-refresh', 'data'), prevent_initial_call=True)
def auto_answer(_ok, _bad, sel, n):
    """자동 분류 확인 — 맞음(목록에서 빼기) / 잘못 분류(확인 필요로, 모음이면 모음에서도 빼기)."""
    if not sel or not (ctx.triggered and ctx.triggered[0]['value']):
        return no_update, no_update, no_update, no_update
    if ctx.triggered_id == 'ib-auto-ok':
        mailbox.confirm_auto([sel])
        return (n or 0) + 1, '자동 분류가 맞다고 확인했습니다.', True, 'success'
    return (n or 0) + 1, mailbox.reject_auto(sel), True, 'warning'


def _series_line(m: dict):
    """정기 메일 모음에 든 메일이면 그 모음으로, 아니면 이 메일로 모음 만들기."""
    series = mail_series.get(m['series_id']) if m.get('series_id') else None
    if series:
        task = store.get_task(series['task_id']) if series['task_id'] else None
        return html.Div([html.I(className='bi bi-collection me-1'), '정기 메일 모음: ',
                         dcc.Link(f"{series['name']} ({series['count']}통)", href=f"/mail-series?series={series['id']}"),
                         *([' → 업무 ', ui.task_link(task)] if task else [])], className='small mt-1')
    return html.Div(dcc.Link([html.I(className='bi bi-arrow-repeat me-1'),
                              '주기적으로 오는 자료로 추적하기 (주간보고처럼 매번 오는 메일 → 추적 업무에 자동 연결)'],
                             href=f"/mail-series?new={m['id']}", className='small'), className='mt-1')


def _parent_hint(sug: dict):
    """상위 업무 추천 근거와 다른 후보 — 후보를 누르면 위 칸이 바뀐다."""
    cands = sug.get('parent_candidates') or []
    pid = sug.get('parent_task_id')
    if not cands and not pid:
        return html.Span('추천할 상위 업무가 없습니다 — 비워 두면 최상위 업무로 만듭니다.', className='text-muted')
    head = [html.I(className='bi bi-stars me-1 text-warning'),
            html.Span(f"추천: {next((c['title'] for c in cands if c['id'] == pid), '')}" if pid else '뚜렷한 추천 없음',
                      className='fw-semibold me-1'),
            html.Span(f"({sug.get('parent_reason')})" if sug.get('parent_reason') else '', className='text-muted')]
    others = [c for c in cands if c['id'] != pid]
    return html.Div([
        html.Div(head),
        html.Div([html.Span('다른 후보: ', className='text-muted me-1')] + [
            dbc.Button(f"#{c['id']} {c['title'][:30]}", id={'type': 'ib-pc', 'id': c['id']}, size='sm', color='light',
                       className='border me-1 mb-1 py-0', title=f"겹치는 낱말: {', '.join(c['hits'])}" if c['hits'] else None)
            for c in others]) if others else None,
    ])


@callback(Output('ib-parent', 'value', allow_duplicate=True), Input({'type': 'ib-pc', 'id': ALL}, 'n_clicks'),
          prevent_initial_call=True)
def pick_candidate(_):
    if not isinstance(ctx.triggered_id, dict) or not ctx.triggered[0]['value']:
        return no_update
    return ctx.triggered_id['id']


def _task_rows(rows: list[dict]) -> list[dict]:
    """업무 후보 표 줄 — ✎ 칸, 이 메일로 등록한 줄은 '#번호 등록됨'."""
    out = []
    for r in rows or []:
        tid = str(r.get('task_id') or '').strip()
        out.append({**r, 'edit': '✎', 'reg': f'#{tid} 등록됨' if tid else ''})
    return out


@callback(Output('ib-refresh', 'data'), Output('ib-msg', 'children'), Output('ib-msg', 'is_open'),
          Output('ib-msg', 'color'),
          Input('ib-complete', 'n_clicks'), Input('ib-ignore', 'n_clicks'), Input('ib-reopen', 'n_clicks'),
          Input('ib-fetch', 'n_clicks'),
          State('ib-sel', 'data'), State('ib-refresh', 'data'), prevent_initial_call=True)
def act(_a, _i, _r, _f, sel, n):
    trig = ctx.triggered_id
    if not ctx.triggered or not ctx.triggered[0]['value']:
        return no_update, no_update, no_update, no_update
    by = auth.current_name()
    if trig == 'ib-fetch':
        if not mailbox.is_configured():
            return no_update, 'POP3 가 설정되지 않았습니다 (.env 의 MAIL_POP3_HOST·USER·PASSWORD).', True, 'warning'
        st = mailbox.run_once()
        if not st['ok']:
            return (n or 0) + 1, f"가져오기 실패: {st['error']}", True, 'danger'
        if st.get('busy'):
            return (n or 0) + 1, '지금 다른 곳(자동 확인)에서 가져오는 중입니다. 잠시 뒤 목록을 보세요.', True, 'info'
        return (n or 0) + 1, f"새 메일 {st['new']}통 (오래돼 건너뜀 {st['skipped']}통)", True, 'success'
    if not sel:
        return no_update, no_update, no_update, no_update
    if trig == 'ib-ignore':
        more = mailbox.ignore(sel, by)
        return (n or 0) + 1, '무시했습니다.' + (f' (같은 스레드의 이전 메일 {more}통도 함께)' if more else ''), True, 'secondary'
    if trig == 'ib-reopen':
        mailbox.reopen(sel)
        return (n or 0) + 1, no_update, False, no_update
    m = mailbox.get_mail(sel)
    left = mailbox.pending_items(m) if m else []
    more = mailbox.complete(sel, by)
    return ((n or 0) + 1, '처리 완료했습니다.' + (f' 같은 스레드의 이전 메일 {more}통도 함께 처리 완료.' if more else '')
            + (f" (처리하지 않고 둔 추천: {', '.join(left)})" if left else ''), True, 'success')


# 원문 HTML 은 바깥 자원을 못 불러오게 (추적 그림 등) — 글·표·서식만 보인다
_HTML_GUARD = ('<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; '
               'img-src data:">')


@callback(Output('ib-body-html', 'srcDoc'), Output('ib-html-box', 'style'),
          Input('ib-sel', 'data'), Input('ib-refresh', 'data'))
def show_html(sel, _):
    """저장해 둔 HTML 원문이 있으면 원문 모양으로 (예전 메일은 '원문 다시 읽기' 뒤에 생긴다)."""
    page = mailbox.mail_html(sel) if sel else ''
    if not page:
        return '', {'display': 'none'}
    page = re.sub(r'''\s(?:src|background)\s*=\s*(["'])\s*(?:https?:)?//[^"']*\1''', ' ', page, flags=re.I)  # 바깥 그림은 아예 빼기
    return _HTML_GUARD + page, {}


def reread_message(r: dict) -> tuple[str, str]:
    """원문 다시 읽기 결과 → (안내, 색)."""
    parts = [f"본문이 바뀐 메일 {r['updated']}통", f"그대로 {r['same']}통"]
    if r['missing']:
        parts.append(f"서버에 원문이 없는 메일 {r['missing']}통 (서버에서 지웠거나 붙여 넣은 메일)")
    tail = ' 바뀐 본문으로 부재·일정을 다시 뽑으려면 AI 에게 맡기기에서 다시 분석하세요.' if r['updated'] else ''
    return '원문을 다시 읽었습니다 — ' + ', '.join(parts) + '.' + tail, 'success' if r['updated'] else 'info'


@callback(Output('ib-refresh', 'data', allow_duplicate=True), Output('ib-msg', 'children', allow_duplicate=True),
          Output('ib-msg', 'is_open', allow_duplicate=True), Output('ib-msg', 'color', allow_duplicate=True),
          Input('ib-reread', 'n_clicks'), Input('ib-bulk-reread', 'n_clicks'),
          State('ib-sel', 'data'), State('ib-checked', 'data'), State('ib-refresh', 'data'), prevent_initial_call=True)
def reread(_one, _many, sel, picked, n):
    """메일 서버에서 원문을 다시 받아 본문을 새로 읽는다 — 고른 메일 하나, 또는 체크한 메일들."""
    if not (ctx.triggered and ctx.triggered[0]['value']):
        return no_update, no_update, no_update, no_update
    ids = picked if ctx.triggered_id == 'ib-bulk-reread' else ([sel] if sel else [])
    if not ids:
        return no_update, no_update, no_update, no_update
    if not mailbox.is_configured():
        return no_update, 'POP3 가 설정되지 않아 원문을 다시 받을 수 없습니다.', True, 'warning'
    try:
        r = mailbox.reread(ids)
    except Exception as e:  # noqa: BLE001 — 연결 실패·가져오는 중
        return no_update, f'원문을 다시 읽지 못했습니다: {str(e)[:200]}', True, 'warning'
    msg, color = reread_message(r)
    return (n or 0) + 1, msg, True, color


# ── 업무 직접 연결·만들기 ─────────────────────────────────────────────

@callback(Output('ib-link-box', 'style'), Output('ib-linked', 'children'), Output('ib-link-task', 'options'),
          Output('ib-link-task', 'value'), Output('ib-attach', 'children'),
          Output('ib-thread', 'children'),
          Input('ib-sel', 'data'), Input('ib-refresh', 'data'))
def render_links(sel, _):
    m = mailbox.get_mail(sel) if sel else None
    if m is None:
        return {'display': 'none'}, None, [], None, None, None
    tasks = {t['id']: t for t in store.list_tasks()}
    linked = [tasks[t] for t in m['task_ids'] if t in tasks]
    view = html.Div([
        html.Div([
            ui.status_badge(t['status']), ui.task_link(t),
            html.Span(reporting.label(t), className='text-muted') if t.get('report_target') else None,
            html.Span(className='me-auto'),
            # 보고 단계뿐 아니라 업무 자체를 끝낼 때 — 완료면 '다시 진행'으로 되돌린다
            (dbc.Button([html.I(className='bi bi-arrow-counterclockwise me-1'), '다시 진행'],
                        id={'type': 'ib-task-status', 'id': t['id'], 'to': 'open'}, color='link', size='sm',
                        className='text-muted p-0', title='완료를 취소하고 진행중으로')
             if t['status'] == '완료' else
             dbc.Button([html.I(className='bi bi-check2-circle me-1'), '완료'],
                        id={'type': 'ib-task-status', 'id': t['id'], 'to': 'done'}, color='success', outline=True,
                        size='sm', className='py-0', title='이 업무를 완료 상태로 (업무 이력에 상태 변경이 남음)')),
            dbc.Button(html.I(className='bi bi-x'), id={'type': 'ib-unlink', 'id': t['id']}, color='link', size='sm',
                       className='text-muted p-0', title='연결 끊기 (업무와 기록은 그대로)'),
        ], className='d-flex align-items-center gap-2 small py-1') for t in linked
    ]) if linked else html.Div('아직 연결된 업무가 없습니다.', className='small text-muted')
    opts = [{'label': f"#{t['id']} {t['title']}" + (' (완료)' if t['status'] == '완료' else ''), 'value': t['id']}
            for t in sorted(tasks.values(), key=lambda t: (t['status'] == '완료', -t['id']))
            if t['id'] not in m['task_ids']]
    docs = doc_versions.for_mails([m['id']])
    attach = dbc.Card(dbc.CardBody([
        html.Div([html.I(className='bi bi-paperclip me-1'), f'첨부 파일 {sum(len(g["files"]) for g in docs)}개'],
                 className='fw-semibold small mb-2'),
        doc_ui.doc_groups(docs, current_mail=m['id']),
        html.Div('파일 이름의 날짜·_r1·_v2·최종 같은 꼬리표를 떼고 같은 문서끼리 묶어, 메일 날짜 순으로 판을 매깁니다.',
                 className='small text-muted mt-2'),
        _excel_upload_links(m['id']),
    ]), className='mt-2') if docs else None
    return {}, view, opts, None, attach, _thread_card(m['id'], tasks)


def _excel_upload_links(mail_id: int):
    """엑셀·CSV 첨부를 임원·리더 엑셀 업로드 화면으로 바로 넘겨 DB 를 고친다 (매칭·미리보기 뒤 반영)."""
    files = excel_import.mail_excel_files(mail_id)
    if not files:
        return None
    return html.Div([
        html.Div([html.I(className='bi bi-file-earmark-spreadsheet me-1'), '엑셀 첨부로 DB 고치기'],
                 className='fw-semibold small mt-3 mb-1'),
        *[html.Div([html.Span(f['filename'], className='me-2 text-break'),
                    dcc.Link('임원 정보로 올리기', href=f"/people/import?att={f['id']}", className='me-2'),
                    dcc.Link('리더 정보로 올리기', href=f"/leaders/import?att={f['id']}", className='me-2'),
                    dcc.Link('리더 명단(기준일)으로 올리기', href=f"/leaders?att={f['id']}")], className='small mb-1')
          for f in files],
        html.Div('업로드 화면에서 열을 맞추고 미리보기로 바뀌는 값을 확인한 뒤 반영합니다.', className='small text-muted'),
    ])


@callback(Output('ib-rp-box', 'style'), Output('ib-rp-task', 'options'), Output('ib-rp-task', 'value'),
          Output('ib-rp-hint', 'children'), Input('ib-sel', 'data'), Input('ib-refresh', 'data'))
def render_report_box(sel, _):
    """연결된 업무가 있으면 '서면 보고로 기록' — 그 업무의 보고 단계를 메일 날짜로."""
    m = mailbox.get_mail(sel) if sel else None
    tasks = [t for t in (store.get_task(i) for i in (m['task_ids'] if m else [])) if t]
    if not tasks:
        return {'display': 'none'}, [], None, ''
    opts = [{'label': f"#{t['id']} {t['title']}", 'value': t['id']} for t in tasks]
    pick = next((t['id'] for t in tasks if t.get('report_target')), tasks[0]['id'])  # 보고 업무 먼저
    return {}, opts, pick, f"메일 날짜 {(m['mail_date'] or '')[:10]} · 메모에 메일 제목"


@callback(Output('ib-rp-stage', 'value'), Input('ib-rp-task', 'value'), Input('ib-refresh', 'data'))
def report_stage_default(task_id, _):
    """고른 업무의 대기 중인 단계 → 다음 단계 → 목표 순으로 미리 고른다."""
    t = store.get_task(int(task_id)) if task_id else None
    p = reporting.progress(t) if t else None
    if not p:
        return reporting.STAGES[0]
    if p['waiting']:
        return max(p['waiting'], key=reporting.STAGES.index)
    return p['next'] or p['target']


@callback(Output('ib-refresh', 'data', allow_duplicate=True), Output('ib-msg', 'children', allow_duplicate=True),
          Output('ib-msg', 'is_open', allow_duplicate=True), Output('ib-msg', 'color', allow_duplicate=True),
          Input('ib-rp-add', 'n_clicks'), Input('ib-rp-wait', 'n_clicks'), State('ib-sel', 'data'),
          State('ib-rp-task', 'value'), State('ib-rp-stage', 'value'), State('ib-refresh', 'data'),
          prevent_initial_call=True)
def record_report(_a, _w, sel, task_id, stage, n):
    if not sel or not ctx.triggered or not ctx.triggered[0]['value']:
        return no_update, no_update, no_update, no_update
    if not task_id:
        return no_update, '보고 상태를 남길 업무를 고르세요.', True, 'warning'
    wait = ctx.triggered_id == 'ib-rp-wait'
    try:
        t = reporting.record_from_mail(sel, int(task_id), stage, wait=wait, by=auth.current_name())
    except ValueError as e:
        return no_update, str(e), True, 'warning'
    return ((n or 0) + 1, [f"#{t['id']} {stage} " + ('보고 올림 (피드백 대기)' if wait else '보고') + '로 남겼습니다 — '
                           + reporting.label(t) + '. ', dcc.Link('업무 열기', href=f"/task/{t['id']}")], True, 'success')


@callback(Output('ib-link-sched', 'options'), Output('ib-link-sched', 'value'), Output('ib-sched-linked', 'children'),
          Input('ib-sel', 'data'), Input('ib-refresh', 'data'), Input('ib-link-sched', 'search_value'),
          State('ib-link-sched', 'value'), State('ib-link-sched', 'options'))
def render_sched_links(sel, _, query, value, current):
    """메일 날짜 앞뒤 2주 일정을 기본으로 보이고, 검색어(제목·장소·참석자 또는 10/28 같은 날짜)를 치면
    그 밖의 일정도 찾아 붙인다."""
    m = mailbox.get_mail(sel) if sel else None
    if m is None:
        return [], None, None
    linked = schedule_records.linked_schedules(m)
    skip = {x['id'] for x in linked}
    mail_day = (m['mail_date'] or '')[:10]
    near = [e for e in schedule_records.schedules_near(mail_day) if e['id'] not in skip]
    opts = [{'label': schedule_records.schedule_label(e), 'value': e['id']} for e in near]
    searching = ctx.triggered_id == 'ib-link-sched'
    if searching and (query or '').strip():
        shown = {e['id'] for e in near}
        # 날짜로 찾으면 라벨에 그 글자가 없어 화면에서 걸러지므로 검색어를 search 에 함께 넣는다.
        opts += [{'label': schedule_records.schedule_label(e, full_date=True) + ' (2주 밖)', 'value': e['id'],
                  'search': schedule_records.schedule_label(e, full_date=True) + ' ' + query}
                 for e in schedule_records.search_schedules(query, mail_day)
                 if e['id'] not in shown and e['id'] not in skip]
    if searching:
        # 고른 일정이 검색어를 바꿔도 목록에서 사라지지 않게
        if value and value not in {o['value'] for o in opts}:
            opts += [o for o in current or [] if o['value'] == value]
        return opts, no_update, no_update
    view = html.Div([html.Div([html.I(className='bi bi-calendar-check me-1 text-success'),
                               dcc.Link(schedule_records.schedule_label(e),
                                        href=f"/calendar?tab={'director' if e['owner'] == 'director' else 'people'}")],
                              className='small') for e in linked]) if linked else None
    return opts, None, view


@callback(Output('ib-refresh', 'data', allow_duplicate=True), Output('ib-msg', 'children', allow_duplicate=True),
          Output('ib-msg', 'is_open', allow_duplicate=True), Output('ib-msg', 'color', allow_duplicate=True),
          Input('ib-link-sched-go', 'n_clicks'), State('ib-sel', 'data'), State('ib-link-sched', 'value'),
          State('ib-link-task', 'value'), State('ib-refresh', 'data'), prevent_initial_call=True)
def link_schedule(n, sel, sid, task_id, r):
    if not n or not sel:
        return no_update, no_update, no_update, no_update
    if not sid:
        return no_update, '연결할 일정을 고르세요.', True, 'warning'
    try:
        res = schedule_records.link_mail(int(sid), sel, auth.current_name(), task_id=task_id)
    except ValueError as e:
        return no_update, str(e), True, 'warning'
    how = '메일 원문으로 새 기록을 남겨' if res['created'] else '이미 업무에 남긴 메일 기록을'
    return (r or 0) + 1, f'{how} 일정에 연결했습니다 — 캘린더에서 일정을 열면 보입니다.', True, 'success'


def _thread_note(mail_id: int) -> str:
    with db.SessionLocal() as s:
        n = len(mail_threads.mail_ids(s, mail_id)) - 1
        s.commit()
    return f' (같은 스레드 메일 {n}통도 함께)' if n > 0 else ''


def _thread_card(mail_id: int, tasks: dict):
    """같은 스레드(RE:/FW:)의 메일 — 받은 메일과 이 시스템에서 보낸 회신을 시간 순으로."""
    th = mail_threads.thread(mail_id)
    if len(th) < 2:
        return None

    def row(x):
        mine = x['dir'] == 'in' and x['id'] == mail_id
        icon = 'bi-envelope' if x['dir'] == 'in' else 'bi-send'
        who = mailbox.sender_name(x['who']) if x['dir'] == 'in' else f"보냄 → {x['who'][:40]}"
        body = [
            html.Div([html.I(className=f'bi {icon} me-1'), html.Span(who, className='fw-semibold me-2'),
                      html.Span(x['date'], className='text-muted me-2'),
                      *[dcc.Link(f'#{t}', href=f'/task/{t}', className='me-1') for t in x['task_ids'] if t in tasks],
                      html.Span(mailbox.STATUS.get(x['status'], x['status']) if x['dir'] == 'in' else
                                ('보냄' if x['status'] == 'sent' else '실패'), className='text-muted ms-auto')],
                     className='d-flex align-items-center'),
            html.Div(x['subject'], className='text-truncate'),
            html.Div(x['snippet'], className='text-muted text-truncate'),
        ]
        cls = 'small py-1 px-2 border-start border-3 mb-1 ' + ('border-primary bg-body-tertiary' if mine else
                                                               'border-secondary' if x['dir'] == 'in' else
                                                               'border-success ms-4')
        if x['dir'] == 'in' and not mine:  # 누르면 그 메일로 (pick)
            return html.Div(body, id={'type': 'ib-th', 'id': x['id']}, n_clicks=0, className=cls + ' inbox-thread-row',
                            role='button')
        return html.Div(body, className=cls)

    n_in = sum(x['dir'] == 'in' for x in th)
    return dbc.Card(dbc.CardBody([
        html.Div([html.I(className='bi bi-chat-left-text me-1'), f'메일 스레드 {len(th)}통',
                  html.Span(f' (받은 {n_in} · 보낸 {len(th) - n_in})' if len(th) > n_in else '',
                            className='text-muted fw-normal')], className='fw-semibold small mb-2'),
        html.Div([row(x) for x in th], style={'maxHeight': '320px', 'overflowY': 'auto'}),
        html.Div('업무에 연결하면 이 스레드의 메일이 모두 함께 연결되고, 나중에 오는 답장·전달도 자동으로 연결됩니다.',
                 className='small text-muted mt-1'),
    ]), className='mt-2')


@callback(Output('ib-refresh', 'data', allow_duplicate=True), Output('ib-msg', 'children', allow_duplicate=True),
          Output('ib-msg', 'is_open', allow_duplicate=True), Output('ib-msg', 'color', allow_duplicate=True),
          Input('ib-link', 'n_clicks'), Input('ib-link-done', 'n_clicks'),
          Input({'type': 'ib-unlink', 'id': ALL}, 'n_clicks'),
          Input({'type': 'ib-task-status', 'id': ALL, 'to': ALL}, 'n_clicks'),
          State('ib-sel', 'data'), State('ib-link-task', 'value'), State('ib-refresh', 'data'),
          prevent_initial_call=True)
def link_actions(_l, _ld, _u, _s, sel, task_id, n):
    trig = ctx.triggered_id
    if not sel or not ctx.triggered or not ctx.triggered[0]['value']:
        return no_update, no_update, no_update, no_update
    by = auth.current_name()
    try:
        if isinstance(trig, dict) and trig.get('type') == 'ib-task-status':
            # id 에는 영문 값만 — 한글이 들어간 패턴 id 는 Dash 가 눌린 버튼을 찾지 못한다(triggered 값이 비어 버림)
            t = mailbox.set_task_status(sel, trig['id'], '완료' if trig['to'] == 'done' else '진행중', by)
            done = t['status'] == '완료'
            return ((n or 0) + 1, [f"#{t['id']} {t['title']} — " + ('완료했습니다. ' if done else '진행중으로 되돌렸습니다. '),
                                   dcc.Link('업무 열기', href=f"/task/{t['id']}")], True, 'success' if done else 'secondary')
        if isinstance(trig, dict):
            cnt = mailbox.unlink_task(sel, trig['id'])
            return ((n or 0) + 1, f"#{trig['id']} 업무와 연결을 끊었습니다" + (f' (같은 스레드 메일 {cnt}통)' if cnt > 1 else '')
                    + ' — 업무와 기록은 그대로.', True, 'secondary')
        if trig in ('ib-link', 'ib-link-done'):
            if not task_id:
                return no_update, '연결할 업무를 고르세요.', True, 'warning'
            done = mailbox.link_task(sel, int(task_id), by)
            if trig == 'ib-link-done':  # 업무 이력에 연결만 하고 이 메일은 끝
                mailbox.complete(sel, by)
                return ((n or 0) + 1, ['업무에 연결하고 처리 완료했습니다. ',
                                       dcc.Link('업무 열기', href=f'/task/{task_id}'),
                                       *_tracking_hint(sel, task_id)], True, 'success')
            return ((n or 0) + 1, ['연결했습니다 — 메일 원문을 업무 기록으로 남겼습니다'
                                   + _thread_note(sel) + '. ',
                                   dcc.Link('업무 열기', href=f'/task/{task_id}'), *_tracking_hint(sel, task_id)]
                    if done else '이미 연결된 업무입니다.',
                    True, 'success' if done else 'info')
    except ValueError as e:
        return no_update, str(e), True, 'danger'
    return no_update, no_update, no_update, no_update


# 일정 표 고치기 (일정 추가·✎ 편집 칸·고치면 다시 대조하고 저장) — components/sched_edit.py
sched_edit.register('ib-sched', (State('ib-sel', 'data'),
                                 lambda sel: (mailbox.get_mail(sel) or {}).get('schedule_import_id')))


# ── 메일 1차 분류 (services/mail_categories.py) ─────────────────────────

@callback(Output('ib-refresh', 'data', allow_duplicate=True), Input({'type': 'ib-cat-sel', 'id': ALL}, 'value'),
          State('ib-refresh', 'data'), prevent_initial_call=True)
def change_category(_, n):
    """메일 하나의 분류를 직접 고른다 (화면이 다시 그려지며 같은 값이 들어올 때는 그대로)."""
    trig = ctx.triggered_id
    if not isinstance(trig, dict) or not ctx.triggered:
        return no_update
    value = ctx.triggered[0]['value']
    m = mailbox.get_mail(trig['id'])
    if m is None or str(m['category_id'] or '') == (value or ''):
        return no_update
    mail_categories.set_category(m['id'], int(value) if value else None, 'manual')
    try:  # 아직 확인 전이면 그 분류에 맞는 처리를 다시 (원장님 일정 → 일정 정리 등)
        mailbox.reprocess_category(m['id'])
    except Exception:  # noqa: BLE001 — 분류는 바뀌었다. 처리는 'AI 에게 맡기기'로 다시 할 수 있다
        pass
    return (n or 0) + 1


@callback(Output('ib-refresh', 'data', allow_duplicate=True), Output('ib-msg', 'children', allow_duplicate=True),
          Output('ib-msg', 'is_open', allow_duplicate=True), Output('ib-msg', 'color', allow_duplicate=True),
          Input('ib-cat-run', 'n_clicks'), State('ib-refresh', 'data'), prevent_initial_call=True)
def run_categorize(n_clicks, n):
    """미분류 메일을 지금 분류 (몇 번에 나눠 — 나머지는 쉬는 시간에)."""
    if not n_clicks:
        return no_update, no_update, no_update, no_update
    done = 0
    try:
        for _ in range(4):
            ids = mail_categories.pending()
            if not ids:
                break
            done += mail_categories.categorize(ids)
    except llm.LLMError as e:
        return (n or 0) + 1, f'분류하다 멈췄습니다 ({done}통 분류) — {e}', True, 'warning'
    left = mail_categories.pending_count()
    return (n or 0) + 1, f'{done}통을 분류했습니다' + (f' — 남은 {left}통은 쉬는 시간에 이어서 분류합니다.' if left else '.'), \
        True, 'success'


# ── 임원 부재 ─────────────────────────────────────────────────────────

@callback(Output('ib-abs-box', 'style'), Output('ib-abs', 'data'), Output('ib-abs-note', 'children'),
          Input('ib-sel', 'data'), Input('ib-refresh', 'data'))
def render_abs(sel, _):
    m = mailbox.get_mail(sel) if sel else None
    if m is None or ('absences' not in m['suggestion'] and m['kind'] != 'absence'):
        return {'display': 'none'}, [], ''
    rows = m['suggestion'].get('absences') or []
    note = m['suggestion'].get('absence_note', '')
    if not rows:
        note = (note + ' ' if note else '') + '부재를 찾지 못했습니다 — 아래 표에 직접 적어도 됩니다.'
    return {}, absence_ui.table_rows(rows) or [absence_ui.blank_row(m['mail_date'])], note


@callback(Output('ib-refresh', 'data', allow_duplicate=True), Output('ib-msg', 'children', allow_duplicate=True),
          Output('ib-msg', 'is_open', allow_duplicate=True), Output('ib-msg', 'color', allow_duplicate=True),
          Input('ib-abs-apply', 'n_clicks'),
          State('ib-sel', 'data'), State('ib-abs', 'data'), State('ib-refresh', 'data'), prevent_initial_call=True)
def abs_actions(_a, sel, rows, n):
    if not sel or not ctx.triggered or not ctx.triggered[0]['value']:
        return no_update, no_update, no_update, no_update
    r = mailbox.apply_absences(sel, rows or [], auth.current_name())
    msg = [f"임원 부재 {r['added']}건 등록" + (f", 고침 {r['updated']}건" if r['updated'] else '')
           + (f", 이미 있음 {r['same']}건" if r['same'] else '')
           + (f", 임원을 못 찾아 건너뜀 {r['unknown']}건" if r['unknown'] else '') + '. ',
           dcc.Link('부재 달력 보기', href='/calendar?tab=absence')]
    return (n or 0) + 1, msg, True, 'success' if r['added'] or r['updated'] else 'secondary'


# ── 추천 표를 고친 내용 저장 (다시 그려도 AI 추천으로 돌아가지 않게) ─────────

_EDIT_TABLES = (('tasks', 'ib-tasks'), ('absences', 'ib-abs'), ('person_updates', 'ib-person'))


def _edit_note(m, key):
    note = mailbox.edit_note(m, key) if m else ''
    if not note:
        return None
    return html.Div([html.I(className='bi bi-pencil-square me-1'), note,
                     dbc.Button('AI 추천으로 되돌리기', id={'type': 'ib-restore', 'key': key}, color='link', size='sm',
                                className='p-0 ms-2 align-baseline')],
                    className='small text-primary mb-1')


@callback(*[Output(f'{table}-edited', 'children') for _, table in _EDIT_TABLES],
          Input('ib-sel', 'data'), Input('ib-refresh', 'data'))
def edit_notes(sel, _n):
    """'직접 고친 내용' 안내 — 메일을 고르거나 다시 그릴 때."""
    m = mailbox.get_mail(sel) if sel else None
    return tuple(_edit_note(m, key) for key, _ in _EDIT_TABLES)


def _status_patch(rows: list[dict], fields: tuple) -> Patch:
    """상태 칸만 바꾸는 부분 갱신 — 표 전체를 다시 넣으면 그새 고친 다른 칸이 지워지므로 (빠르게 여러 칸을 고칠 때)."""
    patch = Patch()
    for i, r in enumerate(rows):
        for f in fields:
            patch[i][f] = r.get(f, '')
    return patch


def _cell_saved(sel, key, table, rows):
    """표 칸을 바로 고치거나 줄을 지웠을 때 — 저장하고 안내를 바꾼다."""
    mailbox.save_edits(sel, key, rows or [])
    return _edit_note(mailbox.get_mail(sel), key)


@callback(Output('ib-tasks-edited', 'children', allow_duplicate=True), Output('ib-tasks', 'data', allow_duplicate=True),
          Input('ib-tasks', 'data_timestamp'), State('ib-sel', 'data'), State('ib-tasks', 'data'),
          prevent_initial_call=True)
def tasks_cell_edited(_ts, sel, rows):
    if not sel:
        return no_update, no_update
    note = _cell_saved(sel, 'tasks', 'ib-tasks', rows)
    return note, _status_patch(_task_rows(rows or []), ('reg', 'edit'))


@callback(Output('ib-abs-edited', 'children', allow_duplicate=True), Output('ib-abs', 'data', allow_duplicate=True),
          Input('ib-abs', 'data_timestamp'), State('ib-sel', 'data'), State('ib-abs', 'data'),
          prevent_initial_call=True)
def abs_cell_edited(_ts, sel, rows):
    """임원 이름·기간을 고치면 상태(신규·겹침·임원 모름·수정)를 다시 매긴다."""
    if not sel:
        return no_update, no_update
    note = _cell_saved(sel, 'absences', 'ib-abs', rows)
    return note, _status_patch(absence_ui.table_rows(rows or []), ('state', 'state_label', 'edit'))


@callback(Output('ib-person-edited', 'children', allow_duplicate=True), Output('ib-person', 'data', allow_duplicate=True),
          Input('ib-person', 'data_timestamp'), State('ib-sel', 'data'), State('ib-person', 'data'),
          prevent_initial_call=True)
def person_cell_edited(_ts, sel, rows):
    if not sel:
        return no_update, no_update
    note = _cell_saved(sel, 'person_updates', 'ib-person', rows)
    return note, _status_patch(_person_rows(rows or []), ('state', 'state_label', 'current', 'edit'))


def _form_finish(key, render):
    """줄 고치기 칸에서 저장 → 메일에 저장하고 상태를 다시 매긴 표."""
    def finish(rows, sel):
        if sel:
            mailbox.save_edits(sel, key, rows)
        return render(rows)
    return finish




@callback(Output('ib-refresh', 'data', allow_duplicate=True), Output('ib-msg', 'children', allow_duplicate=True),
          Output('ib-msg', 'is_open', allow_duplicate=True), Output('ib-msg', 'color', allow_duplicate=True),
          Input({'type': 'ib-restore', 'key': ALL}, 'n_clicks'), State('ib-sel', 'data'), State('ib-refresh', 'data'),
          prevent_initial_call=True)
def restore_ai(_, sel, n):
    if not sel or not isinstance(ctx.triggered_id, dict) or not ctx.triggered[0]['value']:
        return no_update, no_update, no_update, no_update
    key = ctx.triggered_id['key']
    if not mailbox.restore_ai(sel, key):
        return no_update, '되돌릴 AI 추천이 없습니다.', True, 'secondary'
    return (n or 0) + 1, f'{mailbox.EDIT_LABELS[key]} 표를 AI 추천으로 되돌렸습니다.', True, 'info'


# ── 항목별 처리 ──────────────────────────────────────────────────────

def _done_badge(d: dict | None):
    if not d:
        return None
    return dbc.Badge(f"처리됨 {d['n']}건 · {d['at'][5:]}", color='success', className='fw-normal')


@callback(Output('ib-task-done', 'children'), Output('ib-sched-done', 'children'), Output('ib-abs-done', 'children'),
          Output('ib-person-done', 'children'), Output('ib-trend-done', 'children'),
          Output('ib-person-box', 'style'), Output('ib-person', 'data'),
          Output('ib-trend-people', 'options'), Output('ib-trend-people', 'value'), Output('ib-pending', 'children'),
          Input('ib-sel', 'data'), Input('ib-refresh', 'data'))
def render_items(sel, _):
    """항목마다 처리했는지(처리됨 n건), 임원 정보 변경 표, 동향 임원 기본값, 아직 처리하지 않은 추천."""
    m = mailbox.get_mail(sel) if sel else None
    if m is None:
        return (None,) * 5 + ({'display': 'none'}, [], [], [], None)
    sug = m['suggestion']
    done = sug.get('done') or {}
    rows = _person_rows(sug.get('person_updates') or [])
    show_person = 'person_updates' in sug
    people = [{'label': f"{p['name']} {p['position']}".strip() + (' · 리더' if p['role'] == 'leader' else ''),
               'value': p['id']} for p in store.list_people(order='rank', role='all')]
    detected = store.detect_people(f"{m['subject']}\n{m['body']}")
    left = mailbox.pending_items(m) if m['status'] in ('review', 'failed') else []
    pending = html.Div([html.I(className='bi bi-hourglass-split me-1'), '아직 처리하지 않은 추천: ',
                        html.B(', '.join(left)), ' — 필요 없으면 그대로 두고 처리 완료해도 됩니다.'],
                       className='text-muted') if left else None
    return (_done_badge(done.get('tasks')), _done_badge(done.get('schedule')), _done_badge(done.get('absence')),
            _done_badge(done.get('person')), _done_badge(done.get('trend')),
            {} if show_person else {'display': 'none'}, rows or [_blank_person()], people, detected, pending)


def _blank_person() -> dict:
    return {'person': '', 'field': '메모', 'current': '', 'value': '', 'reason': '', 'state': 'unknown',
            'state_label': '', 'edit': '✎'}


_PERSON_STATE = {'new': '변경', 'same': '같음', 'unknown': '임원 모름'}


def _person_rows(rows: list[dict]) -> list[dict]:
    return [{**r, 'state_label': _PERSON_STATE[r['state']], 'edit': '✎'} for r in mailbox.person_update_rows(rows)]


@callback(Output('ib-refresh', 'data', allow_duplicate=True), Output('ib-msg', 'children', allow_duplicate=True),
          Output('ib-msg', 'is_open', allow_duplicate=True), Output('ib-msg', 'color', allow_duplicate=True),
          Input('ib-task-create', 'n_clicks'), Input('ib-sched-apply', 'n_clicks'),
          Input('ib-person-apply', 'n_clicks'), Input('ib-trend', 'n_clicks'),
          State('ib-sel', 'data'), State('ib-tasks', 'data'), State('ib-parent', 'value'), State('ib-sched', 'data'),
          State('ib-person', 'data'), State('ib-trend-people', 'value'), State('ib-refresh', 'data'),
          prevent_initial_call=True)
def item_actions(_t, _s, _p, _d, sel, tasks, parent, sched, person_rows, trend_people, n):
    """추천 항목 하나씩 처리 — 메일 상태는 그대로 두고, 다 됐으면 '처리 완료'."""
    if not sel or not ctx.triggered or not ctx.triggered[0]['value']:
        return no_update, no_update, no_update, no_update
    by, trig = auth.current_name(), ctx.triggered_id
    try:
        if trig == 'ib-task-create':
            r = mailbox.register_tasks(sel, tasks or [], int(parent) if parent else None, by)
            msg = []
            if r['created']:
                msg += ['업무 ', *[dcc.Link(f'#{i} ', href=f'/task/{i}') for i in r['created']],
                        f"{len(r['created'])}건을 등록했습니다. "]
            if r['updated']:
                msg += ['고친 업무 ', *[dcc.Link(f'#{i} ', href=f'/task/{i}') for i in r['updated']],
                        f"{len(r['updated'])}건 (제목·기한·담당)."]
        elif trig == 'ib-sched-apply':
            r = mailbox.apply_schedule(sel, sched or [], by)
            imp = schedules.get_import(mailbox.get_mail(sel)['schedule_import_id'])
            msg = f"{schedules.OWNERS[imp['owner']]} 일정 — 새 일정 {r['added']}건, 바뀐 일정 {r['updated']}건, 이미 있음 {r['same']}건"
        elif trig == 'ib-person-apply':
            r = mailbox.apply_person_updates(sel, person_rows or [], by)
            msg = f"임원 정보 {r['changed']}건 반영" + (f" (건너뜀 {r['skipped']}건 — 같은 값·임원 모름)" if r['skipped'] else '')
        else:
            m = mailbox.get_mail(sel)
            h = mailbox.record_trend(sel, trend_people or [], by, task_id=(m['task_ids'] or [None])[0])
            msg = ['임원 동향으로 기록했습니다 — ',
                   *[dcc.Link(p['name'] + ' ', href=f"/people/{p['id']}") for p in h['people']]]
    except ValueError as e:
        return no_update, str(e), True, 'warning'
    return (n or 0) + 1, msg, True, 'success'


@callback(Output('ib-refresh', 'data', allow_duplicate=True), Output('ib-msg', 'children', allow_duplicate=True),
          Output('ib-msg', 'is_open', allow_duplicate=True), Output('ib-msg', 'color', allow_duplicate=True),
          Input('ib-sched-owner', 'value'), State('ib-sel', 'data'), State('ib-refresh', 'data'),
          prevent_initial_call=True)
def change_owner(owner, sel, n):
    """누구 일정인지 바꾸면 그 사람 일정과 다시 대조한다 (화면이 다시 그려지며 같은 값이 들어올 때는 그대로)."""
    if not owner or not sel:
        return no_update, no_update, no_update, no_update
    try:
        changed = mailbox.set_schedule_owner(sel, owner)
    except ValueError as e:
        return (n or 0) + 1, str(e), True, 'warning'
    if not changed:
        return no_update, no_update, no_update, no_update
    if owner == 'absence':
        return (n or 0) + 1, '일정 표를 임원 부재 후보로 옮겼습니다 — 임원 부재 표에서 확인하고 반영하세요.', True, 'info'
    return ((n or 0) + 1, f'{schedules.OWNERS[owner]} 일정으로 바꿨습니다 — 그 일정과 다시 대조했습니다.', True, 'info')


@callback(Output('mail-changed', 'data', allow_duplicate=True), Input('ib-refresh', 'data'),
          State('mail-changed', 'data'), prevent_initial_call=True)
def notify_sidebar(_, n):
    """사이드바의 '확인 필요' 숫자를 다시 세게 한다 (app.py)."""
    return (n or 0) + 1


# ── AI 에게 맡기기 ────────────────────────────────────────────────────

@callback(Output('ib-ai-box', 'style'), Output('ib-ai-actions', 'options'), Output('ib-ai-actions', 'value'),
          Output('ib-ai-summary', 'children'), Output('ib-ai-run', 'children'), Output('ib-ai-history', 'children'),
          Output('ib-ai-feedback', 'value'),
          Input('ib-sel', 'data'), Input('ib-refresh', 'data'))
def render_ai(sel, _):
    m = mailbox.get_mail(sel) if sel else None
    if m is None:
        return {'display': 'none'}, [], [], None, no_update, None, ''
    rec = dict(mailbox.recommend_actions(m))
    asked = m['suggestion'].get('requested') or []
    ai_on = llm.is_configured()
    opts = []
    for key, label in mailbox.AI_ACTIONS.items():
        off = key in mailbox.LLM_ACTIONS and not ai_on
        opts.append({'label': html.Span([
            label,
            dbc.Badge('추천', color='warning', text_color='dark', className='ms-2') if key in rec else None,
            dbc.Badge('실행함', color='light', text_color='dark', className='ms-1 border') if key in asked else None,
            html.Span(f' — {rec[key]}', className='text-muted') if key in rec else None,
            html.Span(' (LLM 미설정)', className='text-muted') if off else None,
        ]), 'value': key, 'disabled': off})
    value = [k for k in rec if not (k in mailbox.LLM_ACTIONS and not ai_on)] if not asked else []
    sm = m['suggestion'].get('summary')
    summary = dbc.Alert([
        html.Div(sm['title'], className='fw-semibold'),
        html.Div(sm['summary'], style={'whiteSpace': 'pre-wrap'}),
        html.Div([dbc.Badge(f'#{k}', color='light', text_color='dark', className='me-1 border')
                  for k in sm.get('keywords', [])], className='mt-1') if sm.get('keywords') else None,
    ], color='light', className='small mb-0') if sm else None
    conf = m['suggestion'].get('confluence')
    if conf:  # 본문 속 컨플루언스 링크 — 페이지 내용까지 AI 에게 줬는지
        summary = html.Div([summary, html.Div([html.I(className='bi bi-journal-text me-1'),
                                               '함께 읽은 컨플루언스: ' + ' · '.join(conf)],
                                              className='small text-muted mt-1')])
    skipped = m['suggestion'].get('docs_skipped') if 'docs' in asked else None
    if skipped:
        summary = html.Div([summary, html.Details([
            html.Summary(f'요약하지 못한 첨부 {len(skipped)}개', className='small text-muted'),
            html.Ul([html.Li(x) for x in skipped], className='small text-muted mb-0'),
        ], className='mt-2')])
    history = m['suggestion'].get('feedback') or []
    hist = html.Details([
        html.Summary(f'다시 분석한 기록 {len(history)}번'),
        html.Ul([html.Li(f"{h['at']} {h['by']} · {', '.join(h['actions'])}" + (f" — “{h['note']}”" if h['note'] else ''))
                 for h in reversed(history)], className='mb-0'),
    ]) if history else None
    run_label = [html.I(className='bi bi-arrow-repeat me-1'), '다시 분석'] if asked else \
        [html.I(className='bi bi-magic me-1'), 'AI 분석 실행']
    return {}, opts, value, summary, run_label, hist, ''


@callback(Output('ib-refresh', 'data', allow_duplicate=True), Output('ib-msg', 'children', allow_duplicate=True),
          Output('ib-msg', 'is_open', allow_duplicate=True), Output('ib-msg', 'color', allow_duplicate=True),
          Output('ib-ai-busy', 'children'),
          Input('ib-ai-run', 'n_clicks'), State('ib-sel', 'data'), State('ib-ai-actions', 'value'),
          State('ib-ai-feedback', 'value'), State('ib-refresh', 'data'), prevent_initial_call=True)
def run_ai(n, sel, actions, feedback, refresh):
    """고른 분석을 돌린다 — 일정 표·부재 표·업무 후보·요약이 아래에 추천으로 나온다."""
    if not n or not sel:
        return no_update, no_update, no_update, no_update, ''
    try:
        done = mailbox.run_actions(sel, actions or [], auth.current_name(), feedback=feedback or '')
    except (ValueError, llm.LLMError) as e:
        return no_update, str(e), True, 'warning', ''
    parts = ['요약 완료' if k == 'summary' else f'첨부 문서 {v}개 요약 (첨부 목록에 표시)' if k == 'docs' else
             f'{mailbox.AI_ACTIONS[k]} {v}건' for k, v in done.items()]
    tail = '' if set(done) == {'docs'} else ' 아래 항목마다 확인하고 등록하세요.'
    return (refresh or 0) + 1, '분석했습니다 — ' + ', '.join(parts) + '.' + tail, True, 'success', ''


@callback(Output('mail-draft', 'data', allow_duplicate=True), Input('ib-reply', 'n_clicks'), State('ib-sel', 'data'),
          prevent_initial_call=True)
def reply(n, sel):
    """회신 — 받는 사람은 보낸 사람, 원문 인용, 원문 첨부를 골라 다시 보낼 수 있다."""
    if not n or not sel:
        return no_update
    return outbox.draft_reply(sel)


@callback(Output('ib-rule-link', 'href'), Input('ib-sel', 'data'))
def sender_rule_link(sel):
    from email.utils import parseaddr
    from urllib.parse import urlencode
    mail = mailbox.get_mail(sel) if sel else None
    sender = parseaddr(mail['sender'])[1] or mail['sender'] if mail else ''
    return '/settings?' + urlencode({'tab':'mail', 'sender':sender})


# 줄 고치기 칸 콜백 (표마다 — 맨 끝에서: 표 줄 만드는 함수들이 위에 다 있어야 한다)
row_form.register('ib-tasks', TASK_FIELDS, _form_finish('tasks', _task_rows), State('ib-sel', 'data'))
row_form.register('ib-abs', absence_ui.form_fields(), _form_finish('absences', absence_ui.table_rows),
                  State('ib-sel', 'data'),
                  blank=lambda sel: absence_ui.blank_row((mailbox.get_mail(sel) or {}).get('mail_date', '') if sel else ''))
row_form.register('ib-person', PERSON_FORM, _form_finish('person_updates', _person_rows), State('ib-sel', 'data'),
                  blank=lambda _sel: {'field': '메모'})
