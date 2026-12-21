"""임원 목록 — 최근에 기록된 임원이 위로. 오른쪽은 최근 동향."""
import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, callback, ctx, dash_table, dcc, html, no_update

from components import ui
from services import people_columns, people_sync, store

dash.register_page(__name__, path='/people', name='임원', title='업무 기록 · 임원')


def person_form(prefix: str):
    """임원 추가·수정 입력칸 (목록 화면의 추가 창, 임원 화면의 수정 창에서 같이 씀)."""
    return [
        dbc.Row([
            dbc.Col([dbc.Label('이름'), dbc.Input(id=f'{prefix}-name')], md=4),
            dbc.Col([dbc.Label('직위'), dbc.Input(id=f'{prefix}-position', placeholder='예: 부사장')], md=4),
            dbc.Col([dbc.Label('소속'), dbc.Input(id=f'{prefix}-org', placeholder='예: ○○연구센터')], md=4),
        ], className='g-2 mb-2'),
        dbc.Label('사번'),
        dbc.Input(id=f'{prefix}-sid', className='mb-1', placeholder='예: 12345678 (모르면 비워 두기)'),
        html.Div(id=f'{prefix}-sid-hint', className='small text-muted mb-2',
                 children='사번을 넣으면 "People in SAIT에서 불러오기"가 이 사번으로 직위·소속·입사일 등을 채웁니다. '
                          '비어 있을 때만 넣을 수 있습니다.'),
        dbc.Label('별칭 (쉼표 구분)'),
        dbc.Input(id=f'{prefix}-aliases', className='mb-1', placeholder='예: 김부사장, 김 부사장, 센터장님'),
        html.Div('원문에서 이 사람을 부르는 다른 이름들 — 이름이나 별칭이 나오면 그 기록이 자동으로 연결됩니다.',
                 className='small text-muted mb-2'),
        dbc.Label('메모 (경력·관심 분야 등)'), dbc.Textarea(id=f'{prefix}-note', rows=3),
        dbc.Alert(id=f'{prefix}-error', color='danger', is_open=False, className='mt-3 mb-0'),
    ]


def layout(**_):
    return html.Div([
        ui.people_tabs('/people'), ui.page_head('임원 기록'),
        dcc.Store(id='pl-refresh', data=0),
        dcc.Store(id='ps-plan'),
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle('People in SAIT 변경 제안')),
            dbc.ModalBody(_plan_layout()),
            dbc.ModalFooter([
                html.Span('고른 것만 반영합니다. 고르지 않은 덮어쓰기는 지금 값을 유지하고 다음에 기본 해제로 제안합니다.',
                          className='small text-muted me-auto'),
                dbc.Button('취소', id='ps-cancel', color='secondary', outline=True),
                dbc.Button('선택 반영', id='ps-apply', color='primary'),
            ]),
        ], id='ps-modal', is_open=False, size='lg', scrollable=True),
        dcc.Location(id='pl-redirect', refresh='callback-nav'),
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle('임원 추가')),
            dbc.ModalBody(person_form('pn')),
            dbc.ModalFooter([dbc.Button('취소', id='pn-cancel', color='secondary', outline=True),
                             dbc.Button('추가', id='pn-save', color='primary')]),
        ], id='pn-modal', is_open=False, size='lg'),
        dcc.Store(id='pl-all', data=False),
        dbc.Row([
            dbc.Col(dbc.Input(id='pl-q', type='search', debounce=True,
                              placeholder='사번·이름·직위·소속·학력·별칭·메모 검색'), md=3),
            dbc.Col(dbc.Button(id='pl-all-btn', color='secondary', outline=True, className='w-100'), md=3),
            dbc.Col(dbc.Button([html.I(className='bi bi-arrow-repeat me-1'), 'People in SAIT에서 불러오기'],
                               id='pl-sync', color='secondary', outline=True, className='w-100',
                               disabled=not people_sync.is_available(),
                               title='People in SAIT 인사 정보에서 직급이 임원(' +
                                     '/'.join(people_sync.exec_positions()) + ')인 사람의 정보를 '
                                     '비교해 추가·변경할 것을 제안합니다. 고른 것만 반영하고 별칭·메모·기록은 그대로 둡니다.'), md=3),
            dbc.Col(dbc.ButtonGroup([
                dbc.Button([html.I(className='bi bi-file-earmark-spreadsheet me-1'), '엑셀 업로드'], href='/people/import',
                           color='secondary', outline=True, title='사번·평가(25MBO 등)·주요 이력 등을 엑셀로 한꺼번에'),
                dbc.Button([html.I(className='bi bi-person-plus me-1'), '직접 추가'], id='pn-open', color='primary'),
            ], className='w-100'), md=3),
        ], className='g-2 mb-2'),
        dcc.Store(id='pl-views-changed', data=0),
        dbc.Row([
            dbc.Col(dbc.InputGroup([
                dbc.InputGroupText([html.I(className='bi bi-layout-three-columns me-1'), '보기']),
                dbc.Select(id='pl-view', value=DEFAULT_VIEW, persistence=True, persistence_type='local'),
            ], size='sm'), md=4),
            dbc.Col(dbc.InputGroup([
                dbc.Input(id='pl-view-name', placeholder='지금 열을 이 이름으로 저장 (예: 평가 보기)', size='sm'),
                dbc.InputGroupText(dbc.Checkbox(id='pl-view-share', value=False, label='모두에게 공유',
                                                className='small mb-0')),
                dbc.Button('보기 저장', id='pl-view-save', color='secondary', outline=True, size='sm'),
            ], size='sm'), md=6),
            dbc.Col(dcc.ConfirmDialogProvider(
                dbc.Button([html.I(className='bi bi-trash me-1'), '보기 삭제'], color='link', size='sm',
                           className='text-danger'),
                id='pl-view-del', message='고른 보기를 지울까요? (열 고르기만 지워지고 임원 정보는 그대로입니다)'),
                md=2),
        ], className='g-2 mb-1'),
        dbc.Alert(id='pl-view-msg', is_open=False, duration=5000, className='small py-1 px-2 mb-1'),
        dbc.Row([
            dbc.Col(dcc.Dropdown(id='pl-cols', multi=True, persistence=True, persistence_type='local',
                                 placeholder='열 추가 — 엑셀로 올린 항목·평가·주요 이력·보직·메모 등'), md=5),
            dbc.Col(dbc.Button([html.I(className='bi bi-pencil-square me-1'), '표에서 수정'], id='pl-edit-btn',
                               color='secondary', outline=True, className='w-100',
                               title='CL·소속·보직·별칭·메모·추가 항목·평가 등급을 표에서 바로 고칩니다'), md=2),
            dbc.Col(dbc.Checkbox(id='pl-export-all', value=False, label='모든 항목 + 평가·주요 이력 시트',
                                 className='small'), md=3, className='d-flex align-items-center'),
            dbc.Col(dbc.Button([html.I(className='bi bi-file-earmark-arrow-down me-1'), '엑셀 내보내기'], id='pl-export',
                               color='secondary', outline=True, className='w-100',
                               title='지금 목록(검색·재직/전체)을 보이는 열 그대로, 또는 모든 항목으로'), md=2),
        ], className='g-2 mb-2'),
        dcc.Download(id='pl-download'),
        dcc.Loading(dbc.Alert(id='pl-sync-msg', is_open=False, dismissable=True, className='py-2 small'), type='dot'),
        html.Div(id='pl-count', className='small text-muted mb-1'),
        dcc.Store(id='pl-editing', data=False),
        html.Div(id='pl-edit-box', style={'display': 'none'}, className='mb-4', children=[
            html.Div(['칸을 눌러 고친 뒤 ', html.B('저장'), '을 누르세요. 회색 칸(재직상태·입사일 등 People in SAIT 에서 '
                      '불러오는 칸과 나이·연차·근속 같은 계산값)은 고칠 수 없습니다. 사번은 비어 있는 칸(노란색)만 채울 수 '
                      '있습니다. 바꾼 내용은 임원 기록에 남습니다.'],
                     className='small text-muted mb-2'),
            dash_table.DataTable(id='pl-edit-table', data=[], columns=[], editable=True, page_action='none',
                                 style_table={'overflowX': 'auto', 'maxHeight': '70vh', 'overflowY': 'auto'},
                                 fixed_rows={'headers': True},
                                 style_cell={'textAlign': 'left', 'fontSize': '0.82rem', 'fontFamily': 'inherit',
                                             'whiteSpace': 'pre-wrap', 'height': 'auto', 'minWidth': '90px',
                                             'maxWidth': '320px'},
                                 style_header={'fontWeight': 600}),
            html.Div([
                dbc.Button([html.I(className='bi bi-check2 me-1'), '저장'], id='pl-edit-save', color='primary',
                           className='me-2'),
                dbc.Button('수정 마치기', id='pl-edit-done', color='secondary', outline=True),
            ], className='mt-2'),
            dbc.Alert(id='pl-edit-msg', is_open=False, className='small py-2 mt-2 mb-0'),
        ]),
        html.Div(id='pl-list', className='mb-4'),
        html.H6('최근 임원 동향', className='text-muted'),
        html.Div(id='pl-recent'),
    ])


def _num(v, unit=''):
    return '-' if v is None else f'{v}{unit}'


def _status_cell(p):
    if p.get('status_manual'):  # 화면에서 직접 정한 재직상태 (People in SAIT 반영 전)
        gone = p['status_manual'] in ('퇴직', '전출')
        return dbc.Badge(p['status_manual'] + '*', color='secondary' if gone else 'success' if p['status_manual'] == '재직'
                         else 'warning', text_color=None if gone or p['status_manual'] == '재직' else 'dark',
                         title=f"{p['status_manual_at']} 직접 정함 — People in SAIT 반영 전")
    if p['hr_state'] == 'former':
        return dbc.Badge('퇴직·전출', color='secondary')
    status = p['employment_status'] or ('재직' if p['hr_state'] == 'current' else '-')
    return dbc.Badge(status, color='success' if status == '재직' else 'warning', text_color=None
                     if status == '재직' else 'dark') if status != '-' else '-'


_HEAD = ['사번', 'CL', '재직상태', '성명', '연차', '나이', '최종학력', '입사일', '근속', '소속', '기록']


def _cell(v):
    """추가 열 칸 — 여러 줄(주요 이력)은 줄을 살린다."""
    if v in ('', None):
        return '-'
    text = str(v)
    return html.Div(text, style={'whiteSpace': 'pre-wrap', 'minWidth': '160px' if '\n' in text else None})


def _people_table(people, extra: list[str] | None = None):
    """extra: 기본 열 뒤에 더 보일 열 (services/people_columns.py 열쇠)."""
    extra = [k for k in extra or [] if k not in people_columns.DEFAULT]
    more = people_columns.values(people, extra) if extra else [{} for _ in people]
    rows = []
    for i, p in enumerate(people):
        name = [dcc.Link(p['name'], href=f"/people/{p['id']}", className='fw-semibold')]
        if not p['active']:
            name.append(dbc.Badge('추적 중지', color='light', text_color='secondary', className='ms-1 border'))
        rows.append(html.Tr([
            html.Td(p['source_id'] or '-', className='text-muted'),
            html.Td(p['position'] or '-'),
            html.Td(_status_cell(p)),
            html.Td(name, title='별칭: ' + ', '.join(p['aliases']) if p['aliases'] else None),
            html.Td(_num(p['grade_years'], '년차'), title=f"승격일 {p['promotion_date']}" if p['promotion_date'] else None),
            html.Td(_num(p['age'], '세'), title=f"{p['birth_year']}년생" if p['birth_year'] else None),
            html.Td(p['education'] or '-'),
            html.Td(p['hire_date'] or '-'),
            html.Td(_num(p['tenure'], '년')),
            html.Td(p['org'] or '-', className='small'),
            html.Td([f"{p['count']}건", html.Div(p['last_at'][:10], className='text-muted')
                     if p['last_at'] else None], className='small text-nowrap'),
            *[html.Td(_cell(more[i][k]), className='small') for k in extra],
        ], className='text-muted' if not p['employed'] else None))
    for row in rows:
        cells = row.children
        row.children = [cells[3], *cells[:3], *cells[4:]]
    headings = [_HEAD[3], *_HEAD[:3], *_HEAD[4:], *[people_columns.label(k) for k in extra]]
    table = dbc.Table([html.Thead(html.Tr([html.Th(h, className='text-nowrap') for h in headings])), html.Tbody(rows)],
                     hover=True, size='sm', responsive=True, className='people-table align-middle mb-0 small')
    cards = [dbc.Card(dbc.CardBody([
        dcc.Link(f"{p['name']} {p['position']}", href=f"/people/{p['id']}", className='record-title'),
        html.Div(p['org'], className='text-muted small'),
        html.Div(f"기록 {p['count']}건 · 최근 {p['last_at'][:10] or '-'}", className='small mt-2'),
    ]), className='mb-2') for p in people]
    return html.Div([html.Div(table, className='people-desktop'), html.Div(cards, className='people-mobile')])


@callback(Output('pl-all', 'data'), Input('pl-all-btn', 'n_clicks'), State('pl-all', 'data'),
          prevent_initial_call=True)
def toggle_all(n, show_all):
    return not show_all if n else no_update


@callback(Output('pl-list', 'children'), Output('pl-count', 'children'), Output('pl-all-btn', 'children'),
          Output('pl-recent', 'children'),
          Input('pl-q', 'value'), Input('pl-all', 'data'), Input('pl-refresh', 'data'),
          Input('history-changed', 'data'), Input('pl-cols', 'value'))
def render(q, show_all, _, _h, cols=None):
    people = people_columns.list_people(q, show_all)
    if people:
        rows = _people_table(people, cols)
    elif q:
        rows = dbc.Alert('검색 결과가 없습니다.', color='light')
    else:
        rows = dbc.Alert('등록된 임원이 없습니다. "People in SAIT에서 불러오기" 또는 "직접 추가"로 등록하세요.',
                         color='light')
    n_emp = sum(p['employed'] for p in people)
    no_sid = sum(1 for p in people if not p['source_id'])
    count = (f'전체 {len(people)}명 (재직 {n_emp} · 퇴직·전출 등 {len(people) - n_emp})' if show_all
             else f'재직 중인 임원 {len(people)}명')
    if no_sid:  # 사번이 없으면 People in SAIT 불러오기로 정보가 채워지지 않는다
        count = [count, html.Span(f' · 사번 없음 {no_sid}명 — "표에서 수정"이나 임원 화면의 "수정"에서 채우세요',
                                  className='text-warning-emphasis')]
    btn = ([html.I(className='bi bi-people me-1'), '재직 임원만 보기'] if show_all
           else [html.I(className='bi bi-clock-history me-1'), '전체 조회 (퇴직·전출 포함)'])
    recent = store.search_history('', entry_types=['동향'], limit=15)
    recent_view = dbc.ListGroup([ui.history_card(h, show_task=True, actions=False) for h in recent]) if recent \
        else html.Div('아직 동향 기록이 없습니다.', className='small text-muted')
    return rows, count, btn, recent_view


@callback(Output('pn-modal', 'is_open'), Output('pn-error', 'children'), Output('pn-error', 'is_open'),
          Output('pl-redirect', 'pathname'), Output('pn-name', 'value'), Output('pn-position', 'value'),
          Output('pn-org', 'value'), Output('pn-aliases', 'value'), Output('pn-note', 'value'),
          Input('pn-open', 'n_clicks'), Input('pn-cancel', 'n_clicks'), Input('pn-save', 'n_clicks'),
          State('pn-name', 'value'), State('pn-position', 'value'), State('pn-org', 'value'),
          State('pn-aliases', 'value'), State('pn-note', 'value'), State('pn-sid', 'value'),
          prevent_initial_call=True)
def add_person(_o, _c, _s, name, position, org, aliases, note, sid=''):
    nu = no_update
    if ctx.triggered_id not in ('pn-open', 'pn-cancel', 'pn-save'):
        return (nu,) * 9
    if ctx.triggered_id == 'pn-open':
        return True, '', False, nu, '', '', '', '', ''
    if ctx.triggered_id == 'pn-cancel':
        return False, '', False, nu, nu, nu, nu, nu, nu
    try:
        p = store.create_person(name, position or '', org or '', aliases or '', note or '', source_id=sid or '')
    except ValueError as e:
        return True, str(e), True, nu, nu, nu, nu, nu, nu
    return False, '', False, f"/people/{p['id']}", nu, nu, nu, nu, nu


_PLAN_KINDS = [('add', '새 임원 추가'), ('past', '과거 임원 추가'), ('link', '직접 등록한 임원에 사번 연결'),
               ('set', '정보 변경 — 덮어쓸지')]
_PLAN_HINTS = {'add': "'성+직위' 별칭(예: 김부사장)도 함께 넣습니다",
               'past': '지금은 임원이 아닌 사람 — 퇴직·전출로 넣되 추적 상태로 두어 기록을 계속 남깁니다(재직 임원 목록에는 안 보임)',
               'link': '연결해야 아래 정보 변경도 반영됩니다',
               'set': '왼쪽이 지금 값, 오른쪽이 People in SAIT 값'}


def _plan_layout():
    """제안 창 내용 — 체크 목록은 콜백 State 로 읽으므로 처음부터 자리를 만들어 둔다."""
    return [
        html.Div(id='ps-head', className='mb-3'),
        html.Div([
            html.Div([html.Span('덮어쓸 항목', className='fw-semibold me-2'),
                      html.Span('체크를 풀면 그 항목은 모든 임원에게서 덮어쓰지 않습니다 (빈 칸 채우기는 그대로). '
                                '반영하면 이 설정을 기억해 다음 불러오기의 기본값이 됩니다.', className='small text-muted')],
                     className='mb-1'),
            dbc.Checklist(id='ps-fields', inline=True, value=[], className='ms-2 small',
                          options=[{'label': v, 'value': k} for k, v in people_sync.ALL_FIELDS.items()]),
        ], className='mb-3 p-2 border rounded'),
        *[html.Div([
            html.Div([html.Span(id=f'ps-title-{kind}', className='fw-semibold me-2'),
                      html.Span(_PLAN_HINTS[kind], className='small text-muted')], className='mb-1'),
            dbc.Checklist(id=f'ps-{kind}', options=[], value=[], className='ms-2'),
        ], id=f'ps-group-{kind}', className='mb-3') for kind, _ in _PLAN_KINDS],
        dbc.Alert(id='ps-missing', color='warning', is_open=False, className='small py-2 mb-0'),
    ]


def _plan_view(plan: dict) -> list:
    """제안을 화면 값으로: 머리말, 종류별 (보이기, 제목, 옵션, 기본 선택), 빠진 임원 경고."""
    items, keys = people_sync.proposals(plan), set(people_sync.default_keys(plan))
    n_auto = len(plan['items']) - len(items)
    head = (f"People in SAIT 현재 임원 {plan['total']}명·과거 임원 {plan['past_total']}명 확인 — 제안 {len(items)}건, "
            f"변동 없음 {plan['unchanged']}명")
    if n_auto:
        head += f" · 비어 있는 인사 정보 {n_auto}건 채움"
    if plan['career_new']:
        head += f" · 경력 이력 새로 {plan['career_new']}건(반영하면 함께 쌓임)"
    elif not items:
        head += ' · 반영할 변경이 없습니다.'
    out = [head]
    for kind, title in _PLAN_KINDS:
        opts = [{'label': i['label'], 'value': i['key']} for i in items if i['kind'] == kind]
        out += [None if opts else {'display': 'none'}, f'{title} ({len(opts)})', opts,
                [o['value'] for o in opts if o['value'] in keys]]
    missing = plan['missing']
    out += [['People in SAIT 최신 인원에 없는 임원(퇴임·이동?): ', ', '.join(missing),
             ' — 반영하면 퇴직·전출로 표시되고 추적은 계속됩니다(멈추려면 임원 화면에서 "추적 중지")'] if missing else '',
            bool(missing)]
    out.append(sorted(set(people_sync.ALL_FIELDS) - people_sync.protected_fields()))  # 덮어쓸 항목
    return out


_PLAN_OUTPUTS = [Output('ps-head', 'children')] + [
    o for kind, _ in _PLAN_KINDS for o in (Output(f'ps-group-{kind}', 'style'), Output(f'ps-title-{kind}', 'children'),
                                           Output(f'ps-{kind}', 'options'), Output(f'ps-{kind}', 'value'))
] + [Output('ps-missing', 'children'), Output('ps-missing', 'is_open'), Output('ps-fields', 'value')]


@callback(Output('ps-modal', 'is_open'), Output('ps-plan', 'data'), Output('ps-apply', 'disabled'), *_PLAN_OUTPUTS,
          Output('pl-sync-msg', 'children'), Output('pl-sync-msg', 'is_open'), Output('pl-sync-msg', 'color'),
          Output('pl-refresh', 'data', allow_duplicate=True),
          Input('pl-sync', 'n_clicks'), Input('ps-cancel', 'n_clicks'), Input('ps-apply', 'n_clicks'),
          State('ps-plan', 'data'), *[State(f'ps-{kind}', 'value') for kind, _ in _PLAN_KINDS],
          State('ps-fields', 'value'), State('pl-refresh', 'data'), prevent_initial_call=True)
def sync_from_people_in_sait(n_sync, _c, n_apply, plan, *chosen_and_n):
    nu = no_update
    keep = (nu,) * len(_PLAN_OUTPUTS)
    trig = ctx.triggered_id
    if trig is None or not ctx.triggered[0]['value']:
        return (nu,) * 3 + keep + (nu,) * 4
    if trig == 'ps-cancel':
        return (False, None, nu) + keep + (nu,) * 4
    if trig == 'pl-sync':
        try:
            plan = people_sync.plan_sync()
        except people_sync.SyncError as e:
            return (nu,) * 3 + keep + (str(e), True, 'danger', nu)
        return (True, plan, not (plan['items'] or plan['career_new']), *_plan_view(plan), nu, False, nu, nu)
    if trig != 'ps-apply' or not plan:
        return (nu,) * 3 + keep + (nu,) * 4
    *chosen, fields, n = chosen_and_n
    try:
        people_sync.set_protected_fields(set(people_sync.ALL_FIELDS) - set(fields or []))  # 다음 불러오기의 기본값
        r = people_sync.apply_sync(plan, [k for v in chosen for k in (v or [])])
    except people_sync.SyncError as e:
        return (nu,) * 3 + keep + (str(e), True, 'danger', nu)
    lines = [html.Div(f"반영 완료 — 추가 {len(r['added'])}명, 과거 임원 {len(r['past_added'])}명, 연결 {len(r['linked'])}명, "
                      f"정보 갱신 {len(r['updated'])}명, 유지 {len(r['kept'])}건, 경력 이력 {r['career_added']}건")]
    for label, key in (('추가', 'added'), ('과거 임원', 'past_added'), ('연결', 'linked'), ('갱신', 'updated'),
                       ('유지', 'kept'),
                       ('건너뜀(그 사이 바뀜)', 'skipped')):
        if r[key]:
            lines.append(html.Div(f'{label}: ' + ', '.join(r[key])))
    return (False, None, nu) + keep + (lines, True, 'success', (n or 0) + 1)


@callback(Output('pl-cols', 'options'), Input('pl-refresh', 'data'))
def column_options(_):
    """고를 수 있는 열 — 엑셀로 새 항목·평가를 올리면 여기에 생긴다."""
    return people_columns.catalog()


@callback(Output('pl-download', 'data'), Input('pl-export', 'n_clicks'), State('pl-q', 'value'),
          State('pl-all', 'data'), State('pl-cols', 'value'), State('pl-export-all', 'value'),
          prevent_initial_call=True)
def export(n, q, show_all, cols, everything):
    """지금 목록(검색·재직/전체)을 엑셀로 — 보이는 열 그대로, 또는 모든 항목 + 평가·주요 이력 시트."""
    if not n:
        return no_update
    people = people_columns.list_people(q, show_all)
    keys = people_columns.all_keys() if everything else \
        people_columns.DEFAULT + [k for k in cols or [] if k not in people_columns.DEFAULT]
    return dcc.send_bytes(people_columns.export_xlsx(people, keys, detail_sheets=bool(everything)),
                          people_columns.export_filename())


# ── 표에서 바로 고치기 ──────────────────────────────────────────────

@callback(Output('pl-editing', 'data'), Output('pl-edit-btn', 'disabled'),
          Input('pl-edit-btn', 'n_clicks'), Input('pl-edit-done', 'n_clicks'), prevent_initial_call=True)
def toggle_edit(_open, _done):
    on = ctx.triggered_id == 'pl-edit-btn'
    return on, on


def _edit_keys(cols):
    return people_columns.DEFAULT + [k for k in cols or [] if k not in people_columns.DEFAULT]


@callback(Output('pl-edit-box', 'style'), Output('pl-list', 'style'), Output('pl-edit-table', 'data'),
          Output('pl-edit-table', 'columns'), Output('pl-edit-table', 'style_data_conditional'),
          Input('pl-editing', 'data'), Input('pl-q', 'value'), Input('pl-all', 'data'), Input('pl-cols', 'value'),
          Input('pl-refresh', 'data'))
def render_edit(editing, q, show_all, cols, _):
    if not editing:
        return {'display': 'none'}, {}, no_update, no_update, no_update
    people = people_columns.list_people(q, show_all)
    keys = _edit_keys(cols)
    data = [{'id': p['id'], **{k: '' if v is None else v for k, v in row.items()}}
            for p, row in zip(people, people_columns.values(people, keys))]
    columns = [{'name': people_columns.label(k), 'id': k, 'editable': people_columns.editable(k)} for k in keys]
    gray = [{'if': {'column_id': k}, 'backgroundColor': 'var(--bs-tertiary-bg)', 'color': 'var(--bs-secondary-color)'}
            for k in keys if not people_columns.editable(k)]
    # 사번은 비어 있는 칸만 채울 수 있다 — 이미 있는 사번은 회색, 빈 칸은 노랗게 (채워 주세요)
    gray += [{'if': {'column_id': 'source_id', 'filter_query': '{source_id} != ""'},
              'backgroundColor': 'var(--bs-tertiary-bg)', 'color': 'var(--bs-secondary-color)'},
             {'if': {'column_id': 'source_id', 'filter_query': '{source_id} = ""'},
              'backgroundColor': 'rgba(255,193,7,.15)'}]
    return {}, {'display': 'none'}, data, columns, gray


@callback(Output('pl-edit-msg', 'children'), Output('pl-edit-msg', 'is_open'), Output('pl-edit-msg', 'color'),
          Output('pl-refresh', 'data', allow_duplicate=True),
          Input('pl-edit-save', 'n_clicks'), State('pl-edit-table', 'data'), State('pl-cols', 'value'),
          State('pl-refresh', 'data'), prevent_initial_call=True)
def save_edits(n, rows, cols, r):
    if not n:
        return no_update, no_update, no_update, no_update
    from services import auth
    try:
        res = people_columns.save_edits(rows or [], _edit_keys(cols), auth.current_name())
    except ValueError as e:
        return str(e), True, 'danger', no_update
    if not res['cells']:
        return '바뀐 칸이 없습니다.', True, 'secondary', no_update
    return f"{res['people']}명 · {res['cells']}칸을 저장했습니다.", True, 'success', (r or 0) + 1


# ── 저장한 보기 ──────────────────────────────────────────────────────

DEFAULT_VIEW = 'default'  # 기본 보기 (빈 값은 고르기 상자가 고를 수 없는 자리로 다룬다)

def _me():
    from services import auth
    u = auth.current_user() or {}
    return u.get('user_id', ''), auth.current_name()


@callback(Output('pl-view', 'options'), Input('pl-views-changed', 'data'), Input('pl-refresh', 'data'))
def view_options(_v, _r):
    uid, _ = _me()
    opts = [{'label': '기본 보기 (기본 열만)', 'value': DEFAULT_VIEW}]
    for v in people_columns.list_views(uid):
        mine = v['owner_id'] == uid
        tag = ' · 공유' if v['shared'] else ''
        if not mine:
            tag = f" · {v['owner_name'] or '다른 사람'} 공유"
        opts.append({'label': f"{v['name']} ({len(v['columns'])}열{tag})", 'value': str(v['id'])})
    return opts


@callback(Output('pl-cols', 'value', allow_duplicate=True), Output('pl-view-name', 'value', allow_duplicate=True),
          Output('pl-view-share', 'value', allow_duplicate=True), Input('pl-view', 'value'),
          prevent_initial_call='initial_duplicate')
def apply_view(view_id):
    """보기를 고르면 그 열로. 화면을 처음 열 때 '기본 보기'면 마지막에 고른 열을 그대로 둔다."""
    if not view_id or view_id == DEFAULT_VIEW:
        return ([], '', False) if ctx.triggered_id == 'pl-view' else (no_update, no_update, no_update)
    uid, _ = _me()
    v = next((x for x in people_columns.list_views(uid) if str(x['id']) == str(view_id)), None)
    if v is None:
        return no_update, no_update, no_update
    return v['columns'], v['name'] if v['owner_id'] == uid else '', v['shared'] if v['owner_id'] == uid else False


@callback(Output('pl-views-changed', 'data'), Output('pl-view', 'value'), Output('pl-view-msg', 'children'),
          Output('pl-view-msg', 'is_open'), Output('pl-view-msg', 'color'),
          Input('pl-view-save', 'n_clicks'), Input('pl-view-del', 'submit_n_clicks'),
          State('pl-view-name', 'value'), State('pl-cols', 'value'), State('pl-view-share', 'value'),
          State('pl-view', 'value'), State('pl-views-changed', 'data'), prevent_initial_call=True)
def manage_view(_s, _d, name, cols, shared, view_id, n):
    uid, uname = _me()
    try:
        if ctx.triggered_id == 'pl-view-save':
            v = people_columns.save_view(name, cols or [], uid, uname, bool(shared))
            return (n or 0) + 1, str(v['id']), f"'{v['name']}' 보기를 저장했습니다.", True, 'success'
        if not view_id or view_id == DEFAULT_VIEW:
            return no_update, no_update, '지울 보기를 고르세요 (기본 보기는 지울 수 없습니다).', True, 'warning'
        people_columns.delete_view(int(view_id), uid)
        return (n or 0) + 1, DEFAULT_VIEW, '보기를 지웠습니다.', True, 'secondary'
    except ValueError as e:
        return no_update, no_update, str(e), True, 'warning'


@callback(Output('pn-sid', 'value'), Input('pn-open', 'n_clicks'), prevent_initial_call=True)
def clear_new_sid(_):
    return ''


@callback(Output('ps-set', 'value', allow_duplicate=True), Input('ps-fields', 'value'), State('ps-plan', 'data'),
          prevent_initial_call=True)
def choose_fields(fields, plan):
    """'덮어쓸 항목'을 바꾸면 그 항목의 정보 변경 제안을 한꺼번에 고르거나 푼다 (사람별로 다시 고칠 수 있다)."""
    if not plan or ctx.triggered_id != 'ps-fields':
        return no_update
    return people_sync.set_keys_for(plan, fields)
