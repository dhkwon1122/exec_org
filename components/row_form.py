"""추천 표 줄 고치기 칸 — 표 칸 안에서 바로 고치는 것(한글 입력이 끊기거나 글자를 통째로 덮어쓰기 쉬움) 대신
줄 맨 앞 ✎ 를 누르면 표 위에 입력 칸이 열린다. 날짜는 날짜 고르기, 종류는 고르기, 임원 이름은 등록된 이름 목록에서
고르거나 직접 적는다. '저장'하면 그 줄만 바꾸고 바로 저장(finish)한 뒤 표를 다시 그린다.

받은 메일 화면의 업무 후보·임원 부재·임원 정보 변경 표와 캘린더의 '부재 메일로 가져오기' 표가 같이 쓴다
(일정 표는 components/sched_edit.py).

필드: {'id', 'label', 'type': 'text'|'date'|'select', 'options': [..] (select), 'suggest': () -> [이름] (text 의
고르기 목록), 'required': bool, 'placeholder', 'md': 칸 너비(12 기준)}
"""
import dash_bootstrap_components as dbc
from dash import Input, Output, State, callback, ctx, html, no_update

EDIT_COLUMN = {'name': '', 'id': 'edit', 'editable': False}
EDIT_STYLE = {'if': {'column_id': 'edit'}, 'cursor': 'pointer', 'color': 'var(--bs-primary)', 'width': '28px',
              'textAlign': 'center'}


def with_edit(rows: list[dict]) -> list[dict]:
    """표 줄마다 ✎ 칸."""
    return [{**r, 'edit': '✎'} for r in rows or []]


def _input(p: str, f: dict):
    fid = f'{p}-rf-{f["id"]}'
    if f.get('type') == 'select':
        return dbc.Select(id=fid, size='sm', options=[{'label': o, 'value': o} for o in f.get('options') or []])
    extra = {'list': f'{fid}-list'} if f.get('suggest') else {}
    return dbc.Input(id=fid, type='date' if f.get('type') == 'date' else 'text', size='sm',
                     placeholder=f.get('placeholder', ''), autoComplete='off', **extra)


def editor(p: str, fields: list[dict], add_label: str = '줄 추가', hint: str = ''):
    """표 위에 놓을 '줄 추가' 단추 + 접힌 입력 칸. p: 표 id."""
    cols = []
    for f in fields:
        cols.append(dbc.Col([
            dbc.Label(f['label'] + (' *' if f.get('required') else ''), className='small mb-0'),
            _input(p, f),
            html.Datalist(id=f'{p}-rf-{f["id"]}-list') if f.get('suggest') else None,
        ], md=f.get('md', 3)))
    return html.Div([
        html.Div([
            dbc.Button([html.I(className='bi bi-plus-lg me-1'), add_label], id=f'{p}-rf-add', color='secondary',
                       outline=True, size='sm', className='me-2'),
            html.Span(hint or '줄 맨 앞 ✎ 를 누르면 입력 칸에서 고칠 수 있습니다 (표 칸을 바로 고쳐도 됩니다). 넣지 않을 줄은 ×.',
                      className='small text-muted'),
        ], className='d-flex align-items-center flex-wrap mb-1'),
        dbc.Collapse(dbc.Card(dbc.CardBody([
            html.Div(id=f'{p}-rf-head', className='small fw-semibold mb-2'),
            dbc.Row(cols, className='g-2 mb-2'),
            html.Div([
                dbc.Button('저장', id=f'{p}-rf-save', color='primary', size='sm', className='me-2'),
                dbc.Button('취소', id=f'{p}-rf-cancel', color='secondary', outline=True, size='sm', className='me-2'),
                dbc.Button([html.I(className='bi bi-trash me-1'), '이 줄 빼기'], id=f'{p}-rf-delete', color='link',
                           size='sm', className='text-danger p-0 ms-auto'),
            ], className='d-flex align-items-center'),
            dbc.Alert(id=f'{p}-rf-error', color='danger', is_open=False, className='small py-1 px-2 mt-2 mb-0'),
        ]), className='mb-2 border-primary'), id=f'{p}-rf-open', is_open=False),
        html.Div(id=f'{p}-rf-idx', style={'display': 'none'}),  # 고치는 줄 번호 ('new' = 새 줄)
    ])


def register(p: str, fields: list[dict], finish, context: State, blank=None):
    """콜백 등록.
    finish(rows, context 값) → 표에 다시 넣을 줄 (저장·상태 다시 매기기). 줄에는 표에 없는 칸(등록한 id 등)도 그대로 남는다.
    blank(context 값) → 새 줄의 기본값."""
    ids = [f['id'] for f in fields]
    suggests = [f for f in fields if f.get('suggest')]

    @callback(Output(f'{p}-rf-open', 'is_open'), Output(f'{p}-rf-idx', 'children'), Output(f'{p}-rf-head', 'children'),
              *[Output(f'{p}-rf-{k}', 'value') for k in ids],
              *[Output(f'{p}-rf-{f["id"]}-list', 'children') for f in suggests],
              Output(f'{p}-rf-error', 'is_open'), Output(f'{p}-rf-delete', 'style'),
              Input(f'{p}-rf-add', 'n_clicks'), Input(p, 'active_cell'), State(p, 'data'), context,
              prevent_initial_call=True)
    def open_editor(_n, cell, rows, ctx_value):
        rows = rows or []
        lists = [[html.Option(value=v) for v in f['suggest']()] for f in suggests]
        if ctx.triggered_id == f'{p}-rf-add':
            if not _n:
                return (no_update,) * (5 + len(ids) + len(suggests))
            base = (blank(ctx_value) if blank else {}) or {}
            return (True, 'new', '새 줄', *[base.get(k, '') or '' for k in ids], *lists, False, {'display': 'none'})
        if not cell or cell.get('column_id') != 'edit' or cell.get('row', -1) >= len(rows):
            return (no_update,) * (5 + len(ids) + len(suggests))
        r = rows[cell['row']]
        return (True, str(cell['row']), f"{cell['row'] + 1}번째 줄 고치기", *[r.get(k, '') or '' for k in ids],
                *lists, False, {})

    @callback(Output(p, 'data', allow_duplicate=True), Output(f'{p}-rf-open', 'is_open', allow_duplicate=True),
              Output(f'{p}-rf-error', 'children'), Output(f'{p}-rf-error', 'is_open', allow_duplicate=True),
              Output(p, 'active_cell'),
              Input(f'{p}-rf-save', 'n_clicks'), Input(f'{p}-rf-cancel', 'n_clicks'), Input(f'{p}-rf-delete', 'n_clicks'),
              State(f'{p}-rf-idx', 'children'), State(p, 'data'), *[State(f'{p}-rf-{k}', 'value') for k in ids],
              context, prevent_initial_call=True)
    def save(_s, _c, _d, idx, rows, *vals):
        *vals, ctx_value = vals
        trig = ctx.triggered_id
        if not (ctx.triggered and ctx.triggered[0]['value']):
            return (no_update,) * 5
        if trig == f'{p}-rf-cancel':
            return no_update, False, '', False, None
        rows = [dict(r) for r in rows or []]
        pos = int(idx) if str(idx).isdigit() and int(idx) < len(rows) else None
        if trig == f'{p}-rf-delete':
            if pos is not None:
                rows.pop(pos)
            return with_edit(finish(rows, ctx_value)), False, '', False, None
        new = {k: str(v or '').strip() for k, v in zip(ids, vals)}
        missing = [f['label'] for f in fields if f.get('required') and not new[f['id']]]
        if missing:
            return no_update, True, f"{', '.join(missing)}을(를) 적으세요.", True, no_update
        if pos is None:
            rows.append({**((blank(ctx_value) if blank else {}) or {}), **new})
        else:
            rows[pos] = {**rows[pos], **new}
        return with_edit(finish(rows, ctx_value)), False, '', False, None
