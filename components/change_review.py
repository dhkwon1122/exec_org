"""바뀔 값 하나하나를 표로 보여 주고 반영에서 뺄 것을 고르게 하는 칸 — 리더 엑셀 업로드·People in SAIT 리더 불러오기·
기준일 명단 엑셀 덮어쓰기가 같이 쓴다.

바뀜 하나 = {'key', 'kind'(변경·추가·삭제·새 사람·빠지는 사람), 'name', 'column', 'old', 'new'}.
처음에는 모두 체크(반영) — 체크를 풀면 그 값은 지금 값 그대로 둔다. 반영할 때 selected_row_ids 가 고른 key.
"""
import dash_bootstrap_components as dbc
from dash import Input, Output, State, callback, ctx, dash_table, html, no_update

KIND_ORDER = ('새 사람', '추가', '변경', '삭제', '빠지는 사람')


def kind_of(old, new) -> str:
    old, new = str(old or '').strip(), str(new or '').strip()
    if not old and new:
        return '추가'
    if old and not new:
        return '삭제'
    return '변경'


def editor(p: str, hint: str = ''):
    """표 자리 + 모두 선택/해제. p: 표 id (그 id 의 DataTable)."""
    return html.Div(id=f'{p}-box', style={'display': 'none'}, children=[
        html.Div([
            html.Span(id=f'{p}-count', className='small fw-semibold me-auto'),
            dbc.Button('모두 반영', id={'type': 'cr-all', 'p': p}, size='sm', color='secondary', outline=True,
                       className='me-1'),
            dbc.Button('모두 빼기', id={'type': 'cr-none', 'p': p}, size='sm', color='secondary', outline=True),
        ], className='d-flex align-items-center gap-1 mb-1'),
        html.Div(hint or '체크한 것만 반영합니다 — 체크를 풀면 그 값은 지금 그대로 둡니다. 머리 아래 칸에 글자를 넣으면 거릅니다 '
                 '(예: 구분에 삭제, 항목에 Platform).', className='small text-muted mb-1'),
        dash_table.DataTable(
            id=p, data=[], row_selectable='multi', selected_row_ids=[], page_size=50, sort_action='native',
            filter_action='native',
            columns=[{'id': 'kind', 'name': '구분'}, {'id': 'name', 'name': '이름'}, {'id': 'column', 'name': '항목'},
                     {'id': 'old', 'name': '지금 값'}, {'id': 'new', 'name': '새 값'}],
            style_table={'overflowX': 'auto', 'maxHeight': '50vh', 'overflowY': 'auto'},
            style_cell={'textAlign': 'left', 'fontSize': '0.8rem', 'fontFamily': 'inherit', 'whiteSpace': 'normal',
                        'height': 'auto', 'padding': '3px 6px', 'maxWidth': '260px'},
            style_header={'fontWeight': 600, 'backgroundColor': 'var(--bs-tertiary-bg)'},
            style_data_conditional=[
                {'if': {'filter_query': '{kind} = "삭제" || {kind} = "빠지는 사람"'}, 'color': 'var(--bs-danger)'},
                {'if': {'filter_query': '{kind} = "추가" || {kind} = "새 사람"'}, 'color': 'var(--bs-success)'},
                {'if': {'column_id': 'old'}, 'textDecoration': 'line-through', 'color': '#888'},
            ],
        ),
    ])


def rows(changes: list[dict]) -> list[dict]:
    """표 줄 — 구분 순(새 사람·추가·변경·삭제·빠지는 사람), 그 안에서는 들어온 순서."""
    order = {k: i for i, k in enumerate(KIND_ORDER)}
    out = [{**c, 'id': c['key'], 'old': str(c.get('old') or ''), 'new': str(c.get('new') or '')} for c in changes]
    return sorted(out, key=lambda c: order.get(c['kind'], 9))


def show(changes: list[dict]):
    """→ (표 줄, 고른 key 전부, 고른 줄 번호 전부, 칸 style, 세는 글) — 표의 data, selected_row_ids, selected_rows
    (체크 표시는 selected_rows 를 따른다), 칸 style, 세는 글."""
    data = rows(changes)
    counts = {}
    for c in data:
        counts[c['kind']] = counts.get(c['kind'], 0) + 1
    label = (f'바뀌는 값 {len(data)}건 — ' + ' · '.join(f'{k} {counts[k]}' for k in KIND_ORDER if k in counts)) if data \
        else '바뀌는 값이 없습니다.'
    return data, [c['id'] for c in data], list(range(len(data))), ({} if data else {'display': 'none'}), label


def outputs(p: str) -> list:
    """show() 결과를 받을 Output 들."""
    return [Output(p, 'data'), Output(p, 'selected_row_ids'), Output(p, 'selected_rows'), Output(f'{p}-box', 'style'),
            Output(f'{p}-count', 'children')]


CLEAR = ([], [], [], {'display': 'none'}, '')


def skipped(data: list[dict] | None, selected: list | None) -> set[str]:
    """체크를 푼(반영하지 않을) key."""
    picked = set(selected or [])
    return {c['id'] for c in data or [] if c['id'] not in picked}


def register(p: str):
    """'모두 반영'·'모두 빼기' 단추."""
    @callback(Output(p, 'selected_row_ids', allow_duplicate=True), Output(p, 'selected_rows', allow_duplicate=True),
              Input({'type': 'cr-all', 'p': p}, 'n_clicks'), Input({'type': 'cr-none', 'p': p}, 'n_clicks'),
              State(p, 'derived_virtual_data'), State(p, 'data'), State(p, 'selected_row_ids'),
              prevent_initial_call=True)
    def _select(_a, _n, shown, data, picked):
        """거른 채로 누르면 보이는 줄만 고르거나 뺀다."""
        if not (ctx.triggered and ctx.triggered[0]['value']):
            return no_update, no_update
        ids = {c['id'] for c in (shown if shown is not None else data) or []}
        picked = set(picked or [])
        picked = picked | ids if ctx.triggered_id['type'] == 'cr-all' else picked - ids
        data = data or []
        return [c['id'] for c in data if c['id'] in picked], [i for i, c in enumerate(data) if c['id'] in picked]
