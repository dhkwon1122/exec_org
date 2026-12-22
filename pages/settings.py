"""설정: 아침 요약 메일, 메일 분류·자동 처리, 계정. 용어집·요약 형식과 같은 진입점."""

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, callback, ctx, dash_table, dcc, html, no_update

from components import ui
from components.history_form import task_options
from services import auth, mail_categories, mailbox, morning_digest, users

dash.register_page(__name__, path='/settings', name='설정', title='업무 기록 · 설정')


def layout(tab='digest', sender='', **_):
    tab = tab if tab in ('mail', 'accounts') else 'digest'
    body = {'mail': lambda: mail_settings(sender), 'accounts': account_settings}.get(tab, digest_settings)()
    return html.Div([ui.page_head('설정'), ui.settings_tabs(tab), body])


# ── 계정 (People in SAIT 와 분리된 이 앱만의 계정 — services/users.py) ─────────────

ROLE_LABELS = {'executive_org': '임원조직 담당자'}


def _role_label(role: str) -> str:
    if not role:
        return '(접속 안 됨)'
    return ROLE_LABELS.get(role, role) + ('' if role in auth.allowed_roles() else ' (접속 안 됨)')


def _role_options(extra=()) -> list[dict]:
    roles = sorted(auth.allowed_roles()) + sorted(set(extra) - auth.allowed_roles() - {''})
    return [{'label': _role_label(r), 'value': r} for r in roles] + [{'label': '(접속 안 됨)', 'value': ''}]


def _account_rows() -> list[dict]:
    return [{'user_id': u['user_id'], 'name': u['name'], 'role': u['role'], 'role_label': _role_label(u['role']),
             'email': u['email'], 'state': '임시 비밀번호' if u['must_change_password'] else ''}
            for u in users.list_users()]


def account_settings():
    me = auth.current_user() or {}
    return html.Div([
        html.P('이 시스템의 계정은 People in SAIT 와 따로 관리합니다 — 그쪽이 멈춰도 로그인에는 영향이 없고, '
               '비밀번호를 바꿔도 서로 반영되지 않습니다. 새 계정과 임시 비밀번호는 처음 로그인할 때 새 비밀번호를 '
               '정하게 됩니다.', className='small text-muted'),
        html.Div([html.A([html.I(className='bi bi-key me-1'), f"내 비밀번호 바꾸기 ({me.get('user_id', '')})"],
                         href='/login/password', className='btn btn-sm btn-outline-secondary me-2'),
                  dbc.Button([html.I(className='bi bi-cloud-download me-1'), 'People in SAIT 계정 옮겨 오기'],
                             id='acc-import', size='sm', color='secondary', outline=True,
                             title='People in SAIT 에서 임원조직 담당자 역할인 계정 중 여기 없는 것만 비밀번호째 가져옵니다',
                             style={} if users.people_db_url() else {'display': 'none'})],
                 className='mb-3'),
        dbc.Alert(id='acc-msg', is_open=False, dismissable=True, className='small py-2'),
        dcc.Store(id='acc-refresh', data=0),
        dbc.Row([
            dbc.Col(dash_table.DataTable(
                id='acc-table', row_selectable='single', selected_rows=[], page_size=20,
                columns=[{'name': '아이디', 'id': 'user_id'}, {'name': '이름', 'id': 'name'},
                         {'name': '역할', 'id': 'role_label'}, {'name': '메일', 'id': 'email'},
                         {'name': '상태', 'id': 'state'}],
                style_cell={'textAlign': 'left', 'fontSize': '0.85rem', 'fontFamily': 'inherit'},
                style_data_conditional=[{'if': {'filter_query': '{role_label} contains "접속 안 됨"'}, 'color': '#888'}]),
                lg=7),
            dbc.Col(dbc.Card(dbc.CardBody([
                html.Div(id='acc-form-title', className='fw-semibold small mb-2', children='새 계정'),
                dbc.Label('아이디', className='small mb-0'),
                dbc.Input(id='acc-id', size='sm', className='mb-2', placeholder='로그인 아이디 (AD 아이디와 같게)'),
                dbc.Label('이름', className='small mb-0'),
                dbc.Input(id='acc-name', size='sm', className='mb-2'),
                dbc.Label('메일', className='small mb-0'),
                dbc.Input(id='acc-email', size='sm', type='email', className='mb-2'),
                dbc.Label('역할', className='small mb-0'),
                dbc.Select(id='acc-role', size='sm', className='mb-3', options=_role_options(), value='executive_org'),
                html.Div([
                    dbc.Button('저장', id='acc-save', size='sm', color='primary', className='me-1'),
                    dbc.Button('새 계정', id='acc-new', size='sm', color='secondary', outline=True, className='me-1'),
                    dbc.Button('임시 비밀번호 발급', id='acc-reset', size='sm', color='warning', outline=True,
                               className='me-1', disabled=True),
                    dbc.Button('삭제', id='acc-delete', size='sm', color='danger', outline=True, disabled=True),
                ], className='d-flex flex-wrap gap-1'),
                html.Div('새 계정을 저장하면 임시 비밀번호가 나옵니다 — 본인에게 전해 주세요.',
                         className='small text-muted mt-2'),
            ])), lg=5),
        ], className='g-3'),
    ])


@callback(Output('acc-table', 'data'), Output('acc-table', 'selected_rows'), Output('acc-role', 'options'),
          Input('acc-refresh', 'data'))
def account_table(_):
    rows = _account_rows()
    return rows, [], _role_options(r['role'] for r in rows)


@callback(Output('acc-id', 'value'), Output('acc-id', 'disabled'), Output('acc-name', 'value'),
          Output('acc-email', 'value'), Output('acc-role', 'value'), Output('acc-form-title', 'children'),
          Output('acc-reset', 'disabled'), Output('acc-delete', 'disabled'),
          Input('acc-table', 'selected_rows'), Input('acc-new', 'n_clicks'), State('acc-table', 'data'))
def account_form(selected, _new, rows):
    if ctx.triggered_id == 'acc-new' or not selected or not rows or selected[0] >= len(rows):
        return '', False, '', '', 'executive_org', '새 계정', True, True
    r = rows[selected[0]]
    return r['user_id'], True, r['name'], r['email'], r['role'], f"{r['user_id']} 고치기", False, False


@callback(Output('acc-refresh', 'data'), Output('acc-msg', 'children'), Output('acc-msg', 'color'),
          Output('acc-msg', 'is_open'),
          Input('acc-save', 'n_clicks'), Input('acc-reset', 'n_clicks'), Input('acc-delete', 'n_clicks'),
          Input('acc-import', 'n_clicks'),
          State('acc-id', 'value'), State('acc-id', 'disabled'), State('acc-name', 'value'),
          State('acc-email', 'value'), State('acc-role', 'value'), State('acc-refresh', 'data'),
          prevent_initial_call=True)
def account_action(_s, _r, _d, _i, uid, existing, name, email, role, n):
    """계정 저장(새로 만들기·고치기)·임시 비밀번호·삭제·People in SAIT 에서 옮겨 오기."""
    if not ctx.triggered or not ctx.triggered[0]['value']:
        return no_update, no_update, no_update, no_update
    me = (auth.current_user() or {}).get('user_id', '')
    uid, trig = (uid or '').strip(), ctx.triggered_id
    try:
        if trig == 'acc-import':
            r = users.import_from_people()
            names = ', '.join(r['added'])
            return (n or 0) + 1, (f"{len(r['added'])}개 계정을 옮겨 왔습니다 ({names})." if r['added'] else
                                  '새로 옮겨 올 계정이 없습니다.') + (f" 이미 있는 {r['skipped']}개는 그대로 두었습니다."
                                                                if r['skipped'] else ''), 'success', True
        if not uid:
            return no_update, '아이디를 적으세요.', 'warning', True
        if trig == 'acc-delete':
            if uid == me:
                return no_update, '지금 로그인한 본인 계정은 지울 수 없습니다.', 'warning', True
            users.delete_user(uid)
            return (n or 0) + 1, f'{uid} 계정을 지웠습니다.', 'secondary', True
        if trig == 'acc-reset':
            pw = users.reset_password(uid)
            return (n or 0) + 1, [f'{uid} 임시 비밀번호: ', html.Code(pw, className='fs-6'),
                                  ' — 본인에게 전해 주세요. 로그인하면 새 비밀번호를 정합니다.'], 'warning', True
        if uid == me and role not in auth.allowed_roles():
            return no_update, '본인 계정의 역할을 접속 안 되는 역할로 바꿀 수 없습니다.', 'warning', True
        if existing:
            users.update_user(uid, name, role, email)
            return (n or 0) + 1, f'{uid} 계정을 저장했습니다.', 'success', True
        pw = users.add_user(uid, name, role, email)
        return (n or 0) + 1, [f'{uid} 계정을 만들었습니다. 임시 비밀번호: ', html.Code(pw, className='fs-6'),
                              ' — 본인에게 전해 주세요. 처음 로그인할 때 새 비밀번호를 정합니다.'], 'success', True
    except (ValueError, users.UserDBError) as e:
        return no_update, str(e), 'danger', True


def digest_settings():
    config = morning_digest.settings()
    return html.Div(
        [
            dbc.Card(
                dbc.CardBody(
                    [
                        html.H5('아침 요약 메일'),
                        html.P(
                            '맨 위에 마감이 지났거나 7일 안에 마감이거나 중요 표시(업무 화면의 ☆)한 미완료 업무마다 '
                            '진행 상황·다음 할 일·위험을 정리하고, 아래에 마감·중요·전날 완료·전날 기록 목록을 붙여 보냅니다. '
                            '기본은 매일 오전 7시, 한국 시간입니다.',
                            className='text-muted',
                        ),
                        dbc.Label('수신자 (쉼표로 구분)'),
                        dbc.Input(
                            id='dg-to', value=config['recipients'], className='mb-3'
                        ),
                        dbc.Row(
                            [
                                dbc.Col(
                                    [
                                        dbc.Label('발송 시간'),
                                        dbc.Input(
                                            id='dg-time',
                                            type='time',
                                            value=config['send_time'],
                                        ),
                                    ],
                                    md=4,
                                ),
                                dbc.Col(
                                    [
                                        dbc.Label('시간대'),
                                        dbc.Input(
                                            id='dg-zone', value=config['timezone']
                                        ),
                                    ],
                                    md=4,
                                ),
                                dbc.Col(
                                    [
                                        dbc.Checkbox(
                                            id='dg-weekdays',
                                            label='평일에만 발송',
                                            value=config['weekdays_only'],
                                        ),
                                        dbc.Switch(
                                            id='dg-enabled',
                                            label='예약 발송 켜기',
                                            value=config['enabled'],
                                        ),
                                        dbc.Checkbox(
                                            id='dg-ai',
                                            label='AI 로 업무별 브리핑 다듬기 (끄면 기록을 그대로 정리)',
                                            value=config['ai_summary'],
                                        ),
                                    ],
                                    md=4,
                                ),
                            ],
                            className='g-3 mb-3',
                        ),
                        dbc.Label('앱 접속 주소 (메일의 원문 링크에 사용)'),
                        dbc.Input(
                            id='dg-url',
                            value=config['app_url'],
                            placeholder='http://업무서버:8502',
                            className='mb-3',
                        ),
                        html.Div(
                            [
                                dbc.Button('설정 저장', id='dg-save', color='primary'),
                                dbc.Button(
                                    '오늘 내용 미리보기',
                                    id='dg-preview',
                                    color='secondary',
                                    outline=True,
                                ),
                                dbc.Button(
                                    '미리본 내용을 메일로 작성',
                                    id='dg-compose',
                                    color='secondary',
                                    outline=True,
                                    disabled=True,
                                ),
                            ],
                            className='d-flex flex-wrap gap-2',
                        ),
                        dbc.Alert(
                            id='dg-message', is_open=False, className='mt-3 mb-0'
                        ),
                        html.P(
                            '서버가 계속 실행 중이어야 합니다. 예정 시각 이후 서버가 다시 켜지면 당일분을 발송합니다. '
                            'API 오류·중단으로 발송 여부가 불명확한 경우 중복 방지를 위해 자동 재시도하지 않습니다. '
                            '발송 내역과 실제 수신 여부를 확인한 뒤 미리보기에서 수동 작성할 수 있습니다.',
                            className='small text-muted mt-3 mb-0',
                        ),
                    ]
                ),
                className='mb-3',
            ),
            dcc.Store(id='dg-draft'),
            html.Div(id='dg-preview-view'),
            html.H5('최근 예약 발송 내역', className='mt-3'),
            html.Div(id='dg-history'),
            dcc.Interval(id='dg-refresh', interval=60000),
        ]
    )


def _config(to, at, zone, weekdays, enabled, url, ai=True):
    return dict(
        recipients=to or '',
        send_time=at or '07:00',
        timezone=zone or 'Asia/Seoul',
        weekdays_only=bool(weekdays),
        enabled=bool(enabled),
        app_url=url or '',
        ai_summary=bool(ai),
    )


@callback(
    Output('dg-message', 'children'),
    Output('dg-message', 'is_open'),
    Output('dg-message', 'color'),
    Output('dg-preview-view', 'children'),
    Output('dg-draft', 'data'),
    Output('dg-compose', 'disabled'),
    Input('dg-save', 'n_clicks'),
    Input('dg-preview', 'n_clicks'),
    State('dg-to', 'value'),
    State('dg-time', 'value'),
    State('dg-zone', 'value'),
    State('dg-weekdays', 'value'),
    State('dg-enabled', 'value'),
    State('dg-url', 'value'),
    State('dg-ai', 'value'),
    prevent_initial_call=True,
)
def digest_action(_s, _p, to, at, zone, weekdays, enabled, url, ai=True):
    config = _config(to, at, zone, weekdays, enabled, url, ai)
    try:
        if ctx.triggered_id == 'dg-save':
            saved = morning_digest.save(config, auth.current_name())
            return (
                '설정을 저장했습니다.'
                + (f" {saved['active_from']}부터 발송합니다." if saved['enabled'] else ''),
                True,
                'success',
                no_update,
                no_update,
                no_update,
            )
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(config['timezone'])
        except ZoneInfoNotFoundError:
            raise ValueError('시간대를 확인하세요.') from None
        draft = morning_digest.preview(config=config)
    except ValueError as error:
        return str(error), True, 'danger', no_update, no_update, no_update
    frame = html.Iframe(
        srcDoc=draft['table_html'],
        title='아침 요약 미리보기',
        sandbox='allow-popups allow-popups-to-escape-sandbox',
        className='digest-preview',
        style={
            'width': '100%',
            'height': '600px',
            'background': 'white',
            'border': '1px solid #e8e9ed',
        },
    )
    draft.update(
        to=to or '',
        text='',
        related_kind='digest_preview',
        related_id=draft['day'],
        attachments=[],
    )
    return (
        '미리보기입니다. 발송 설정은 저장 버튼으로 반영하세요.'
        + (f" AI 브리핑 실패: {draft['ai_error']}" if draft.get('ai_error') else ''),
        True,
        'info',
        frame,
        draft,
        False,
    )


@callback(
    Output('mail-draft', 'data', allow_duplicate=True),
    Input('dg-compose', 'n_clicks'),
    State('dg-draft', 'data'),
    prevent_initial_call=True,
)
def compose_digest(_, draft):
    return draft or no_update


@callback(Output('dg-history', 'children'), Input('dg-refresh', 'n_intervals'))
def digest_history(_):
    rows = morning_digest.deliveries()
    labels = {
        'preparing': '준비 중 · 오래 지속되면 확인 필요',
        'sending': '발송 중 · 오래 지속되면 수신 확인',
        'sent': '발송 완료',
        'failed': '실패 · 수신 여부 확인 필요',
    }
    return (
        dbc.ListGroup(
            [
                dbc.ListGroupItem(
                    [
                        html.Strong(
                            r['day'] + ' · ' + labels.get(r['status'], r['status'])
                        ),
                        html.Div(r['recipients'], className='small text-muted'),
                        html.Div(r['error'], className='small text-danger')
                        if r['error']
                        else None,
                        dcc.Link('보낸 메일에서 확인', href='/outbox')
                        if r['outbound_id']
                        else None,
                    ]
                )
                for r in rows
            ]
        )
        if rows
        else dbc.Alert('아직 예약 발송 내역이 없습니다.', color='light')
    )


def mail_settings(sender=''):
    categories = mail_categories.list_categories()
    return html.Div(
        [
            dcc.Store(id='ms-revision', data=0),
            dbc.Alert(id='ms-message', is_open=False),
            html.H5('분류와 처리 방식'),
            html.P(
                '분류별 AI 처리 방식을 정하고, 아래에서 조건·분류·자동 반영 규칙을 한곳에서 관리합니다.',
                className='text-muted',
            ),
            dash_table.DataTable(
                id='ms-categories',
                data=categories,
                editable=True,
                row_deletable=True,
                columns=[
                    {'name': '분류', 'id': 'name'},
                    {'name': '설명', 'id': 'description'},
                    {'name': '처리', 'id': 'action', 'presentation': 'dropdown'},
                ],
                dropdown={
                    'action': {
                        'options': [
                            {'label': v, 'value': k}
                            for k, v in mail_categories.CATEGORY_ACTIONS.items()
                        ]
                    }
                },
                style_cell={
                    'textAlign': 'left',
                    'whiteSpace': 'normal',
                    'height': 'auto',
                    'fontFamily': 'inherit',
                },
                css=[
                    {
                        'selector': '.Select-menu-outer',
                        'rule': 'display:block!important',
                    }
                ],
            ),
            html.Div(
                [
                    dbc.Button(
                        '분류 추가', id='ms-cat-add', color='secondary', outline=True
                    ),
                    dbc.Button('분류 저장', id='ms-cat-save', color='primary'),
                    dbc.Button(
                        'AI 분류 다시',
                        id='ms-cat-redo',
                        color='secondary',
                        outline=True,
                    ),
                ],
                className='d-flex gap-2 my-3 flex-wrap',
            ),
            html.Hr(),
            html.H5('분류·자동 처리 규칙'),
            html.P(
                '분류와 처리 방식은 각각 위에서부터 처음 맞는 규칙을 적용합니다. 분류만 지정하거나 일정·업무 등의 처리와 자동 반영을 함께 지정할 수 있습니다.',
                className='small text-muted',
            ),
            dcc.Dropdown(
                id='ms-rule', options=[], value=0, clearable=False, className='mb-3'
            ),
            dcc.Store(id='ms-sender', data=sender),
            dbc.Row(
                [
                    dbc.Col(
                        [
                            dbc.Label('조건 항목'),
                            dbc.Select(
                                id='ms-field',
                                options=[
                                    {'label': v, 'value': k}
                                    for k, v in mailbox.FIELDS.items()
                                ],
                            ),
                        ],
                        md=3,
                    ),
                    dbc.Col(
                        [dbc.Label('포함할 글자'), dbc.Input(id='ms-pattern')], md=5
                    ),
                    dbc.Col(
                        [
                            dbc.Label('처리'),
                            dbc.Select(
                                id='ms-action',
                                options=[
                                    {'label': v, 'value': k}
                                    for k, v in mailbox.ACTIONS.items()
                                ],
                            ),
                        ],
                        md=4,
                    ),
                    dbc.Col([dbc.Label('분류'), dbc.Select(id='ms-category')], md=4),
                    dbc.Col(
                        [
                            dbc.Label('상위 업무'),
                            dcc.Dropdown(id='ms-parent', options=task_options()),
                        ],
                        md=5,
                    ),
                    dbc.Col([dbc.Label('규칙 이름'), dbc.Input(id='ms-name')], md=3),
                    dbc.Col(
                        dbc.Checkbox(id='ms-auto', label='확인 없이 자동 반영'), md=4
                    ),
                    dbc.Col(
                        dbc.Checkbox(id='ms-active', label='이 규칙 사용', value=True),
                        md=4,
                    ),
                ],
                className='g-3',
            ),
            html.Div(
                [
                    dbc.Button('규칙 저장', id='ms-save', color='primary'),
                    dbc.Button(
                        '규칙 삭제', id='ms-delete', color='danger', outline=True
                    ),
                ],
                className='d-flex gap-2 mt-3',
            ),
            html.Div(id='ms-rules', className='mt-3'),
        ]
    )


@callback(
    Output('ms-rule', 'options'),
    Output('ms-category', 'options'),
    Output('ms-rules', 'children'),
    Input('ms-revision', 'data'),
)
def rule_choices(_):
    rules = mailbox.list_rules()
    return (
        [{'label': '새 규칙', 'value': 0}]
        + [{'label': r['name'], 'value': r['id']} for r in rules],
        [{'label': '분류 지정 안 함', 'value': ''}]
        + [
            {'label': c['name'], 'value': str(c['id'])}
            for c in mail_categories.list_categories()
        ],
        dbc.ListGroup(
            [
                dbc.ListGroupItem(
                    f'{i + 1}. {r["name"]} · {mailbox.ACTIONS[r["action"]]} · '
                    + ('자동' if r['auto'] else '확인 후 반영')
                    + ('' if r['active'] else ' · 사용 중지')
                )
                for i, r in enumerate(rules)
            ]
        ),
    )


@callback(
    *[
        Output('ms-' + name, 'value')
        for name in (
            'field',
            'pattern',
            'action',
            'category',
            'parent',
            'name',
            'auto',
            'active',
        )
    ],
    Input('ms-rule', 'value'),
    State('ms-sender', 'data'),
)
def rule_fields(rid, sender):
    row = next((r for r in mailbox.list_rules() if r['id'] == rid), None)
    if not row:
        return 'sender', sender or '', 'classify', '', None, '', False, True
    return (
        row['field'],
        row['pattern'],
        row['action'],
        str(row['category_id'] or ''),
        row['parent_task_id'],
        row['name'],
        row['auto'],
        row['active'],
    )


@callback(
    Output('ms-message', 'children'),
    Output('ms-message', 'is_open'),
    Output('ms-message', 'color'),
    Output('ms-revision', 'data'),
    Output('ms-categories', 'data'),
    Output('ms-rule', 'value'),
    Output('mail-changed', 'data', allow_duplicate=True),
    Input('ms-save', 'n_clicks'),
    Input('ms-delete', 'n_clicks'),
    Input('ms-cat-add', 'n_clicks'),
    Input('ms-cat-save', 'n_clicks'),
    Input('ms-cat-redo', 'n_clicks'),
    State('ms-rule', 'value'),
    *[
        State('ms-' + name, 'value')
        for name in (
            'field',
            'pattern',
            'action',
            'category',
            'parent',
            'name',
            'auto',
            'active',
        )
    ],
    State('ms-categories', 'data'),
    State('ms-revision', 'data'),
    State('mail-changed', 'data'),
    prevent_initial_call=True,
)
def save_mail(
    _s,
    _d,
    _a,
    _c,
    _r,
    rid,
    field,
    pattern,
    action,
    category,
    parent,
    name,
    auto,
    active,
    rows,
    revision,
    changed,
):
    nu = no_update
    try:
        trigger = ctx.triggered_id
        if trigger == 'ms-cat-add':
            return (
                nu,
                False,
                nu,
                nu,
                (rows or []) + [{'name': '', 'description': '', 'action': ''}],
                nu,
                nu,
            )
        if trigger == 'ms-cat-save':
            mail_categories.save_all(rows or [])
        elif trigger == 'ms-cat-redo':
            mail_categories.reset_auto()
        elif trigger == 'ms-delete':
            if not rid:
                raise ValueError('삭제할 규칙을 선택하세요.')
            mailbox.delete_rule(rid)
        elif trigger == 'ms-save':
            mailbox.save_rule(
                dict(
                    field=field,
                    pattern=pattern,
                    action=action,
                    category_id=category,
                    parent_task_id=parent,
                    name=name,
                    auto=auto,
                    active=active,
                ),
                rid or None,
            )
            if category:
                mail_categories.apply_rules()
    except ValueError as error:
        return str(error), True, 'danger', nu, nu, nu, nu
    return (
        '반영했습니다.',
        True,
        'success',
        (revision or 0) + 1,
        mail_categories.list_categories(),
        0,
        (changed or 0) + 1,
    )
