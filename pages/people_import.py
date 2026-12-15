"""임원 정보 엑셀 일괄 업로드 — 첫 행 제목을 보고 DB 칸을 맞춘 뒤(규칙 + 사내 AI) 미리보기 → 반영.
리더 엑셀 업로드(/leaders/import, pages/leaders_import.py)도 이 화면을 role='leader' 로 쓴다."""
import logging

import dash
import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, callback, ctx, dcc, html, no_update

from components import change_review
from services import auth, excel_import, llm

log = logging.getLogger(__name__)

dash.register_page(__name__, path='/people/import', name='임원 엑셀 업로드', title='업무 기록 · 임원 엑셀 업로드')

_SOURCE = {'rule': ('규칙', 'secondary'), 'ai': ('AI', 'info'), 'new': ('새 항목', 'warning')}


_ROLE = {'exec': ('임원', '/people'), 'leader': ('리더', '/leaders')}


def layout(att: str = '', **_):
    return build('exec', att)


def _mail_options(att: int | None) -> list[dict]:
    files = excel_import.mail_excel_files()
    if att and att not in {f['id'] for f in files}:
        files = excel_import.mail_excel_files(ids=[att]) + files
    return [{'label': excel_import.mail_file_label(f), 'value': f['id']} for f in files]


def build(role: str, att: str = ''):
    att = int(att) if str(att or '').isdigit() else None
    who, back = _ROLE[role]
    leader_tips = [
        html.Li(['리더급 현황 칸 이름(', html.Code('Platform'), ', ', html.Code('그룹'), ', ', html.Code('과제구분'), ', ',
                 html.Code('보직 수행시작일'), ' 등)과 같은 제목은 그 칸에 넣습니다 — 표에서 고친 값처럼 다시 불러와도 유지됩니다. ',
                 '리더 화면의 "엑셀 내보내기"로 받은 파일을 고쳐 올려도 됩니다.']),
    ] if role == 'leader' else []
    return html.Div([
        dcc.Store(id='imp-table'),
        dcc.Store(id='imp-previewed', data=False),
        dcc.Store(id='imp-role', data=role),
        html.Div([dcc.Link([html.I(className='bi bi-arrow-left me-1'), f'{who} 목록'], href=back,
                           className='small text-decoration-none')], className='mb-2'),
        html.H4([html.I(className='bi bi-file-earmark-spreadsheet me-2'), f'{who} 정보 엑셀 일괄 업로드']),
        dbc.Alert([
            html.Div('엑셀(xlsx) 또는 CSV 의 첫 행을 제목으로 읽어, 열마다 DB 의 어느 칸에 넣을지 맞춥니다.'),
            html.Ul([*leader_tips,
                html.Li([f'{who}을 찾는 열: ' if role == 'exec' else f'{who}를 찾는 열: ', html.B('사번'),
                         '(사원번호, 없으면 ', html.B('성명'), ') — 꼭 하나는 있어야 합니다.']),
                html.Li(['평가는 제목에 연도와 종류를 쓰면 됩니다 — 예: ', html.Code('25MBO'), ', ', html.Code('24Mbo'), ', ',
                         html.Code('2024 임원종합평가'), ', ', html.Code("'23 종합"), '. 처음 보는 평가 종류는 새로 만듭니다.']),
                html.Li(['주요 이력 열은 한 칸에 여러 줄(예: ', html.Code('2023.03 상무 승진, AI센터장'),
                         f') — 그 {who}의 주요 이력을 이 내용으로 바꿉니다.']),
                html.Li('규칙으로 모르는 제목은 사내 AI 가 판단하고, 맞는 칸이 없으면 같은 이름의 "추가 항목"을 만듭니다. '
                        '아래 표에서 열마다 바꿀 수 있습니다.'),
                html.Li('빈 칸은 건드리지 않습니다. 반영 전에 미리보기로 몇 건이 바뀌는지 확인하세요.'),
            ], className='mb-0 small'),
        ], color='light', className='small'),
        dcc.Upload(id='imp-upload', children=html.Div([html.I(className='bi bi-upload me-2'),
                                                       '여기로 파일을 끌어 놓거나 눌러서 선택 (xlsx, xls, csv)']),
                   className='border border-2 rounded text-center p-4 mb-2 text-muted',
                   style={'borderStyle': 'dashed', 'cursor': 'pointer'}, multiple=False),
        html.Div([html.Div([html.I(className='bi bi-envelope-paper me-1'), '또는 받은 메일의 엑셀 첨부에서 고르기'],
                           className='small fw-semibold mb-1'),
                  dcc.Dropdown(id='imp-att-pick', options=_mail_options(att), value=att,
                               placeholder='최근 받은 메일의 xlsx·xls·csv 첨부 (파일 이름·메일 제목으로 찾기)')],
                 className='mb-2'),
        dbc.Checkbox(id='imp-ai', value=llm.is_configured(), disabled=not llm.is_configured(),
                     label='모르는 제목은 사내 AI 로 매칭' + ('' if llm.is_configured() else ' (LLM 미설정)'),
                     className='small mb-2'),
        dbc.Alert(id='imp-error', color='danger', is_open=False),
        dcc.Loading(html.Div(id='imp-mapping'), type='dot'),
        html.Div(id='imp-actions', style={'display': 'none'}, children=[
            dbc.Checkbox(id='imp-create', value=False, className='small my-2',
                         label=f"DB 에 없는 사번(또는 이름)은 새 {who}{'으로' if role == 'exec' else '로'} 추가 "
                               '(끄면 건너뛰고 목록만 보여 줌)'),
            html.Div([
                dbc.Button([html.I(className='bi bi-eye me-1'), '미리보기'], id='imp-preview', color='secondary',
                           outline=True, className='me-2'),
                dbc.Button([html.I(className='bi bi-check2 me-1'), '반영'], id='imp-apply', color='primary',
                           disabled=True),
            ]),
        ]),
        dcc.Loading(html.Div(id='imp-result', className='mt-3'), type='dot'),
        change_review.editor('imp-cells', hint='미리보기로 찾은 바뀌는 값입니다. 체크한 것만 반영하고, 체크를 풀면 그 칸은 지금 값 그대로 '
                                               '둡니다 (새 사람 줄의 체크를 풀면 그 사람은 추가하지 않습니다). 머리 아래 칸에 글자를 넣으면 거릅니다.'),
    ])


def _mapping_table(table: dict, mapping: list[dict], role: str = 'exec'):
    opts = excel_import.target_options(mapping, role)
    rows = []
    for m in mapping:
        label, color = _SOURCE.get(m['source'], ('', 'light'))
        rows.append(html.Tr([
            html.Td(dbc.Checkbox(id={'type': 'imp-use', 'index': m['index']}, value=m['target'] != 'ignore',
                                 className='mb-0'), title='체크를 풀면 이 열은 올리지 않습니다'),
            html.Td(html.B(m['header'])),
            html.Td(', '.join(m['samples']) or '-', className='small text-muted', style={'maxWidth': '260px'}),
            html.Td(dcc.Dropdown(id={'type': 'imp-target', 'index': m['index']}, options=opts, value=m['target'],
                                 clearable=False, style={'minWidth': '260px'})),
            html.Td([dbc.Badge(label, color=color, className='me-1'), html.Span(m['reason'], className='small')]),
        ]))
    return html.Div([
        html.Div(f"{len(table['rows'])}행 · {len(table['headers'])}열을 읽었습니다. 열마다 넣을 칸을 확인하고, "
                 "올리지 않을 열은 왼쪽 체크를 푸세요.", className='small text-muted mb-1'),
        html.Div([
            dbc.Button('전체 선택', id='imp-use-all', size='sm', color='secondary', outline=True, className='me-1'),
            dbc.Button('전체 해제', id='imp-use-none', size='sm', color='secondary', outline=True, className='me-1'),
            dbc.Button('추가 항목 열만 해제', id='imp-use-noattr', size='sm', color='secondary', outline=True,
                       className='me-1', title="기존 칸에 맞지 않아 '추가 항목'으로 새로 만들 열"),
            dbc.Button('평가 열만 선택', id='imp-use-eval', size='sm', color='secondary', outline=True,
                       className='me-2', title='사번·성명과 평가 열만 남기기'),
            html.Span(id='imp-use-count', className='small text-muted'),
        ], className='d-flex align-items-center flex-wrap gap-1 mb-2'),
        dbc.Table([html.Thead(html.Tr([html.Th('올림'), html.Th('엑셀 제목'), html.Th('예시 값'), html.Th('넣을 칸'),
                                       html.Th('판단')])),
                   html.Tbody(rows)], size='sm', hover=True, responsive=True, className='align-middle small'),
    ])


@callback(Output('imp-table', 'data'), Output('imp-mapping', 'children'), Output('imp-actions', 'style'),
          Output('imp-error', 'children'), Output('imp-error', 'is_open'), Output('imp-result', 'children'),
          Output('imp-apply', 'disabled'), Output('imp-upload', 'contents'),
          Input('imp-upload', 'contents'), State('imp-upload', 'filename'), State('imp-ai', 'value'),
          State('imp-role', 'data'), prevent_initial_call=True)
def on_upload(contents, filename, use_ai, role='exec'):
    """읽은 뒤 업로드 칸을 비운다 — 같은 파일을 고쳐 다시 끌어 놓아도 다시 읽게."""
    if not contents:
        return (no_update,) * 8
    return _read(contents, filename, use_ai, role or 'exec')


@callback(Output('imp-table', 'data', allow_duplicate=True), Output('imp-mapping', 'children', allow_duplicate=True),
          Output('imp-actions', 'style', allow_duplicate=True), Output('imp-error', 'children', allow_duplicate=True),
          Output('imp-error', 'is_open', allow_duplicate=True), Output('imp-result', 'children', allow_duplicate=True),
          Output('imp-apply', 'disabled', allow_duplicate=True),
          Input('imp-att-pick', 'value'), State('imp-ai', 'value'), State('imp-role', 'data'),
          prevent_initial_call='initial_duplicate')
def on_mail_pick(att, use_ai, role='exec'):
    """받은 메일 첨부를 고르면(메일 화면의 '엑셀 업로드로 열기'로 들어와도) 파일을 올린 것처럼 읽는다."""
    if not att:
        return (no_update,) * 7
    try:
        contents, filename = excel_import.attachment_upload(int(att))
    except excel_import.ImportError_ as e:
        return None, None, {'display': 'none'}, str(e), True, None, True
    return _read(contents, filename, use_ai, role or 'exec', source='받은 메일 첨부 ')[:7]


def _read(contents, filename, use_ai, role, source=''):
    fail = lambda msg: (None, None, {'display': 'none'}, msg, True, None, True, None)  # noqa: E731
    try:
        table = excel_import.parse_upload(contents, filename)
        mapping = excel_import.suggest_mapping(table['headers'], table['rows'], use_ai=bool(use_ai), role=role)
    except excel_import.ImportError_ as e:
        return fail(f'{filename}: {e}')
    except Exception as e:  # noqa: BLE001 — 화면에 아무것도 안 나오지 않게
        log.exception('엑셀 업로드 읽기 실패 %s', filename)
        return fail(f'{filename}: 파일을 읽다가 오류가 났습니다 ({type(e).__name__}: {str(e)[:200]})')
    where = f" · 시트 '{table['sheet']}'" if table.get('sheet') else ''
    return (table, [html.Div([html.I(className='bi bi-file-earmark me-1'), source, filename,
                              html.Span(where, className='text-muted fw-normal small')], className='fw-semibold mb-1'),
                    _mapping_table(table, mapping, role)], {}, '', False, None, True, None)


def _summary(r: dict, applied: bool, role: str = 'exec'):
    who, back = _ROLE[role]
    changes = [html.Li(f'{k}: {n}건') for k, n in r['changes'].items() if n]
    body = [html.Div(f"{'반영 완료' if applied else '미리보기'} — {r['rows']}행 중 {r['matched']}명 확인"
                     + (f", 새 {who} {len(r['created'])}명" if r['created'] else ''), className='fw-semibold'),
            html.Ul(changes, className='mb-1') if changes else html.Div('바뀌는 값이 없습니다.', className='small')]
    if r['created']:
        body.append(html.Div('새로 추가' + ('' if applied else '할') + f' {who}: ' + ', '.join(r['created']), className='small'))
    if r.get('promoted'):
        body.append(html.Div(('임원으로 올린' if applied else '임원으로 올릴') + ' 리더 (같은 사번 — 기록은 그대로): '
                             + ', '.join(r['promoted']), className='small'))
    if r['unmatched']:
        body.append(html.Div(f"DB 에 없어 건너뜀 {len(r['unmatched'])}건: " + ', '.join(r['unmatched'][:30])
                             + (' …' if len(r['unmatched']) > 30 else ''), className='small text-danger'))
    if r['ambiguous']:
        body.append(html.Div('같은 이름이 여럿이라 건너뜀(사번 열을 쓰세요): ' + ', '.join(r['ambiguous']),
                             className='small text-danger'))
    if applied:
        body.append(dcc.Link(f'{who} 목록으로', href=back, className='small'))
    return dbc.Alert(body, color='success' if applied else 'secondary')


@callback(Output('imp-result', 'children', allow_duplicate=True), Output('imp-apply', 'disabled', allow_duplicate=True),
          *change_review.outputs('imp-cells'),
          Input('imp-preview', 'n_clicks'), Input('imp-apply', 'n_clicks'),
          State('imp-table', 'data'), State({'type': 'imp-target', 'index': ALL}, 'value'),
          State({'type': 'imp-use', 'index': ALL}, 'value'), State('imp-create', 'value'), State('imp-role', 'data'),
          State('imp-cells', 'data'), State('imp-cells', 'selected_row_ids'),
          prevent_initial_call=True)
def preview_or_apply(_p, _a, table, targets, use, create, role='exec', cells=None, picked=None):
    """미리보기 → 바뀌는 값 하나하나를 표로 (체크를 풀면 반영에서 뺌) → 반영."""
    role = role or 'exec'
    nu = no_update
    if not table or ctx.triggered_id not in ('imp-preview', 'imp-apply') or not ctx.triggered[0]['value']:
        return (nu,) * 7
    apply = ctx.triggered_id == 'imp-apply'
    final = excel_import.exclude_columns(targets, use)
    skip = change_review.skipped(cells, picked) if apply else set()
    try:
        r = excel_import.run(table, final, create_missing=bool(create), apply=apply, by=auth.current_name(), role=role,
                             skip=skip)
    except excel_import.ImportError_ as e:
        return dbc.Alert(str(e), color='danger'), True, *change_review.CLEAR
    skipped = [h for h, t, u in zip(table['headers'], targets, use) if not u and t != 'ignore']
    out = _summary(r, apply, role)
    if skipped:
        out.children.insert(1, html.Div('올리지 않은 열: ' + ', '.join(skipped), className='small text-muted'))
    if apply:
        if skip:
            out.children.insert(1, html.Div(f'체크를 풀어 반영하지 않은 값 {len(skip)}건은 그대로 두었습니다.',
                                            className='small text-muted'))
        return out, True, *change_review.CLEAR  # 반영 뒤에는 다시 미리보기해야 반영 가능
    return out, False, *change_review.show(r['cells'])


@callback(Output('imp-apply', 'disabled', allow_duplicate=True),
          Input({'type': 'imp-target', 'index': ALL}, 'value'), Input({'type': 'imp-use', 'index': ALL}, 'value'),
          Input('imp-create', 'value'), prevent_initial_call=True)
def mapping_changed(*_):
    return True  # 매칭이나 올릴 열을 바꾸면 미리보기를 다시 해야 반영할 수 있다


@callback(Output({'type': 'imp-use', 'index': ALL}, 'value'),
          Input('imp-use-all', 'n_clicks'), Input('imp-use-none', 'n_clicks'), Input('imp-use-noattr', 'n_clicks'),
          Input('imp-use-eval', 'n_clicks'),
          State({'type': 'imp-use', 'index': ALL}, 'value'), State({'type': 'imp-target', 'index': ALL}, 'value'),
          prevent_initial_call=True)
def bulk_select(_a, _n, _x, _e, use, targets):
    trig = ctx.triggered_id
    if not ctx.triggered or not ctx.triggered[0]['value']:
        return [no_update] * len(use)
    if trig == 'imp-use-all':
        return [True] * len(use)
    if trig == 'imp-use-none':
        return [False] * len(use)
    if trig == 'imp-use-noattr':
        return [u and not str(t).startswith('attr:') for u, t in zip(use, targets)]
    if trig == 'imp-use-eval':
        return [str(t).startswith(('eval:', 'key:')) for t in targets]
    return [no_update] * len(use)


@callback(Output('imp-use-count', 'children'), Input({'type': 'imp-use', 'index': ALL}, 'value'))
def count_used(use):
    return f'{sum(bool(u) for u in use)} / {len(use)}열 올림' if use else ''


change_review.register('imp-cells')
