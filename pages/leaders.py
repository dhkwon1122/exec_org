"""리더급 현황 — 보직장·R.Master(People in SAIT 에서 불러옴, services/leader_sync.py)와 지금 임원, 직접 추가한 리더.
표 칸은 services/leaders.py STATUS_COLUMNS. 칸을 고치면 저장되고 불러오기를 다시 해도 유지된다(과제구분 등).
'상세'를 누르면 임원과 같은 화면(/people/<id>)에서 기록·경력·평가·리더십진단을 본다.
엑셀 내보내기는 늘 전체 명단 — 화면의 칸이 기본, 칸·시트를 골라 더해 내려받거나 메일에 첨부한다."""
import logging
from datetime import date

import dash
import dash_bootstrap_components as dbc
from dash import ALL, MATCH, Input, Output, Patch, State, callback, ctx, dash_table, dcc, html, no_update

from components import change_review, ui
from services import auth, leader_codes, leader_sync, leader_terms, leader_versions, leaders

dash.register_page(__name__, path='/leaders', name='리더', title='업무 기록 · 리더')

_LINK = '상세'
_EDIT = 'edit'  # 줄 맨 앞 ✎ — 누르면 줄 고치기 창
_ROW_META = (_LINK, _EDIT, 'id', 'former', 'ov')
_PLAN_KINDS = [('add', '새 리더'), ('former', '지난 리더로 (리더급에서 빠짐)'),
               ('extras', '경력·발령 · 평가 · 리더십진단')]


def _terms_table(tid: str, cols: list[dict]):
    """✎ 창의 기간 표 (보직 이력·직책 이력) — 보기만, 줄을 누르면 위에서 고친다."""
    return dash_table.DataTable(
        id=tid, data=[], editable=False, page_action='none', cell_selectable=True,
        columns=cols + [{'id': 'start', 'name': '시작일'}, {'id': 'end', 'name': '종료일'},
                        {'id': 'src', 'name': '출처', 'editable': False}, {'id': 'note', 'name': '메모'}],
        style_cell={'fontSize': '0.78rem', 'fontFamily': 'inherit', 'padding': '3px 5px', 'textAlign': 'left',
                    'minWidth': '60px', 'whiteSpace': 'normal', 'height': 'auto'},
        style_header={'fontWeight': 600, 'backgroundColor': 'var(--bs-tertiary-bg)'},
        style_data_conditional=[{'if': {'filter_query': '{covers} = 1'}, 'backgroundColor': 'rgba(13,110,253,.08)'},
                                {'if': {'column_id': 'src'}, 'color': '#6c757d'},
                                {'if': {'state': 'active'}, 'backgroundColor': 'rgba(13,110,253,.2)',
                                 'border': '1px solid rgba(13,110,253,.5)'}],
        style_table={'cursor': 'pointer'})


def layout(att: str = '', **_):
    att = int(att) if str(att or '').isdigit() else None
    from services import excel_import
    att_name = next((f['filename'] for f in excel_import.mail_excel_files(ids=[att])), '') if att else ''
    return html.Div(className='page-wide', children=[
        ui.people_tabs('/leaders'), ui.page_head('리더급 현황', '보직장·임원/Master·DE·Research Master — 칸을 눌러 고치면 저장되고(과제구분 등), 불러오기를 다시 해도 유지됩니다'),
        dcc.Store(id='ld-refresh', data=0),
        dcc.Store(id='ld-info-refresh', data=0),  # 기준일 안내만 다시 (표는 그대로 — 고치는 중인 칸이 지워지지 않게)
        dcc.Store(id='ld-mode', data='view'),  # 'view' 조회 / 'edit' 수정 — 기준일을 바꾸면 조회로
        dbc.Alert([html.I(className='bi bi-envelope-paper me-1'), f"메일 첨부 '{att_name}'을(를) 명단에 올리려면 ",
                   html.B('기준일'), '을 고르고 ', html.B('수정'), '을 누른 뒤, 아래 엑셀 덮어쓰기 칸의 ', html.B('불러오기'),
                   '를 누르세요. 바뀌는 값을 확인하고 덮어씁니다.'],
                  color='info', className='small py-2', dismissable=True) if att_name else None,
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle('기준일 명단 수정')),
            dbc.ModalBody(id='ld-start-body'),
            dbc.ModalFooter([
                dbc.Button('취소', id='ld-start-cancel', color='secondary', outline=True),
                dbc.Button('지금 계산된 명단으로 수정', id='ld-start-keep', color='secondary'),
                dbc.Button('직전 기준일 명단 불러와 수정', id='ld-start-prev', color='primary'),
            ]),
        ], id='ld-start-modal', is_open=False),
        dcc.Store(id='le-key'),  # 줄 고치기 창에서 고치는 줄 id
        dcc.Store(id='le-orig'),  # 줄 고치기 창을 열 때의 위쪽 칸 값 — 바뀐 칸만 저장
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle(id='le-head')),
            dbc.ModalBody([
                html.Div(id='le-person', children=[
                    html.Div(id='le-hint', className='small text-muted mb-2'),
                    html.Div(id='le-body'),
                    dbc.Alert(id='le-error', color='warning', is_open=False, className='small py-1 mt-2 mb-0'),
                ]),
                html.Div(id='le-term-form', style={'display': 'none'}, children=[  # 아래 이력 줄을 누르면 여기서 고친다
                    html.Div(className='p-2 border rounded', style={'background': 'var(--bs-tertiary-bg)'}, children=[
                        html.Div(id='lt-head', className='mb-2'),
                        html.Div(id='lt-fields'),
                        html.Div([dbc.Button('이력 저장', id='lt-save', size='sm', color='primary', className='me-1'),
                                  dbc.Button('이력 지우기', id='lt-delete', size='sm', color='danger', outline=True,
                                             className='me-1'),
                                  dbc.Button('돌아가기', id='lt-back', size='sm', color='secondary', outline=True,
                                             className='me-2'),
                                  html.Span(id='lt-msg', className='small')], className='d-flex align-items-center'),
                    ]),
                ]),
                dcc.Store(id='le-term-id'), dcc.Store(id='lt-orig'),
                html.Hr(className='my-3'),
                html.Div([
                    html.Span('보직·직책 기간', className='fw-semibold me-2'),
                    dbc.Button([html.I(className='bi bi-plus-lg me-1'), '보직'], id='le-add-post', size='sm',
                               color='secondary', outline=True, className='me-1',
                               title='이 기준일부터 맡은 보직(조직장) 기간을 더하고 위에서 엽니다'),
                    dbc.Button([html.I(className='bi bi-plus-lg me-1'), '직책'], id='le-add-title', size='sm',
                               color='secondary', outline=True, className='me-1',
                               title='이 기준일부터 맡은 직책(3. Research Master) 기간을 더하고 위에서 엽니다'),
                    html.Span(id='le-terms-msg', className='small ms-2'),
                ], className='d-flex align-items-center flex-wrap mb-1'),
                html.Div('이력 줄을 누르면 위에서 고칩니다. 파란 줄이 이 기준일에 걸친 기간이고, 명단의 조직·보직구분·보직상세·'
                         '직책구분·수행시작일은 여기서 나옵니다. 종료일이 비어 있으면 지금도 맡고 있는 것.',
                         className='small text-muted mb-1'),
                html.Div('보직 이력', className='small fw-semibold mt-2'),
                _terms_table('le-post-table', [
                    {'id': 'title', 'name': '보직명'},
                    {'id': 'pk', 'name': '보직구분'}, {'id': 'pd', 'name': '보직상세'},
                    {'id': 'L1', 'name': 'Platform'}, {'id': 'L2', 'name': '그룹'}, {'id': 'L3', 'name': '과제/파트'}]),
                html.Div('직책 이력', className='small fw-semibold mt-3'),
                _terms_table('le-title-table', [{'id': 'title', 'name': '직책구분'}]),
            ]),
            dbc.ModalFooter([dbc.Button('취소', id='le-cancel', color='secondary', outline=True),
                             dbc.Button('저장', id='le-save', color='primary')]),
        ], id='le-modal', is_open=False, size='lg', scrollable=True),
        dcc.Download(id='ld-download'),
        dcc.Store(id='lp-plan'),
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle('리더급 현황 엑셀 내보내기')),
            dbc.ModalBody([
                html.Div(id='lx-head', className='small mb-2'),
                html.Div('기본: 화면의 칸 (' + ' · '.join(leaders.DEFAULT_COLUMNS) + ')', className='small text-muted mb-3'),
                html.Div('칸 더하기', className='fw-semibold small mb-1'),
                dbc.Checklist(id='lx-cols', value=[], className='small ms-2 mb-3',
                              options=[{'label': v[0], 'value': k} for k, v in leaders.EXTRA_COLUMNS.items()]),
                html.Div('시트 더하기', className='fw-semibold small mb-1'),
                dbc.Checklist(id='lx-sheets', value=[], className='small ms-2 mb-3',
                              options=[{'label': v, 'value': k} for k, v in leaders.EXTRA_SHEETS.items()]),
                html.Div(id='lx-file', className='small'),
                html.Div('표에서 고친 칸(과제구분 등)을 고쳐 "엑셀 업로드"로 다시 올릴 수도 있습니다 '
                         '(Platform·그룹·부서명·부서원 수는 People in SAIT 값이라 기본은 올리지 않고, 매칭에서 고르면 고칩니다. '
                         '보직 수행기간은 계산하는 칸).', className='small text-muted mt-2'),
            ]),
            dbc.ModalFooter([
                dbc.Button('닫기', id='lx-close', color='secondary', outline=True, className='me-auto'),
                dbc.Button([html.I(className='bi bi-download me-1'), '내려받기'], id='lx-download', color='secondary'),
                dbc.Button([html.I(className='bi bi-envelope me-1'), '메일로 보내기 (엑셀 첨부)'], id='lx-mail',
                           color='primary'),
            ]),
        ], id='lx-modal', is_open=False),
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle('칸 고르기')),
            dbc.ModalBody([
                html.Div(id='lc-head', className='small mb-2'),
                html.Div('기본 칸', className='fw-semibold small mb-1'),
                dbc.Checklist(id='lc-base', options=[{'label': c, 'value': c} for c in leaders.STATUS_COLUMNS],
                              value=[], inline=True, className='small ms-2 mb-3'),  # 보이는 이름은 열 때 다시
                html.Div('더한 칸', className='fw-semibold small mb-1'),
                dbc.Checklist(id='lc-custom', options=[], value=[], inline=True, className='small ms-2 mb-2'),
                dbc.InputGroup([
                    dbc.Input(id='lc-new', placeholder='새 칸 이름 (예: 승진 예정, 비고)', size='sm'),
                    dbc.Button('칸 더하기', id='lc-add', size='sm', color='secondary', outline=True),
                ], size='sm', className='mb-2'),
                html.Div('체크를 풀면 표에서 숨기기만 합니다 — 적어 둔 값은 남아 다시 체크하면 그대로 보입니다. '
                         '더한 칸은 표에서 바로 적을 수 있고, 엑셀 내보내기에도 같은 칸이 나갑니다.', className='small text-muted'),
                html.Hr(className='my-2'),
                html.Div('칸 이름 바꾸기', className='fw-semibold small mb-1'),
                dbc.InputGroup([
                    dbc.Select(id='lc-ren-col', options=[], placeholder='바꿀 칸', style={'maxWidth': '200px'}),
                    dbc.Input(id='lc-ren-new', placeholder='새 이름'),
                    dbc.Button('이름 바꾸기', id='lc-ren-go', color='secondary', outline=True),
                ], size='sm', className='mb-1'),
                html.Div('기본 칸은 보이는 이름만 바뀝니다 (원래 이름을 적으면 되돌림 — 엑셀은 두 이름 다 알아봄). 더한 칸은 오늘 값과 '
                         '모든 기준일 버전의 값까지 새 이름으로 옮깁니다. 모든 기준일에 함께 적용됩니다.', className='small text-muted'),
                dbc.Alert(id='lc-error', color='warning', is_open=False, className='small py-1 mt-2 mb-0'),
            ]),
            dbc.ModalFooter([dbc.Button('취소', id='lc-cancel', color='secondary', outline=True),
                             dbc.Button('이 기준일에 적용', id='lc-save', color='primary')]),
        ], id='lc-modal', is_open=False),
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle('People in SAIT 리더 변경 제안')),
            dbc.ModalBody([
                html.Div(id='lp-head', className='mb-2'),
                html.Div([dbc.Button('전체 선택', id='lp-all', size='sm', color='secondary', outline=True, className='me-1'),
                          dbc.Button('전체 해제', id='lp-none', size='sm', color='secondary', outline=True)],
                         className='mb-2'),
                *[html.Div([html.Div(id=f'lp-title-{k}', className='fw-semibold small mb-1'),
                            dbc.Checklist(id=f'lp-{k}', options=[], value=[], className='small ms-2')],
                           id=f'lp-group-{k}', className='mb-3') for k, _ in _PLAN_KINDS],
                html.Div('바뀐 정보 — 값마다', className='fw-semibold small mb-1'),
                change_review.editor('lp-cells', hint='People in SAIT 값으로 바뀌는 칸입니다. 체크한 값만 반영하고, 체크를 풀면 '
                                                      '지금 값 그대로 두었다가 다음 불러오기 때 다시 보여 줍니다. 머리 아래 칸에 글자를 넣으면 거릅니다.'),
            ]),
            dbc.ModalFooter([
                html.Span('고른 것만 반영합니다. 고르지 않은 것은 지금 값 그대로 두고, 다음 불러오기 때 다시 제안합니다.',
                          className='small text-muted me-auto'),
                dbc.Button('취소', id='lp-cancel', color='secondary', outline=True),
                dbc.Button('선택 반영', id='lp-apply', color='primary'),
            ]),
        ], id='lp-modal', is_open=False, size='xl', scrollable=True),
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle('리더 직접 추가')),
            dbc.ModalBody([
                dbc.Row([
                    dbc.Col([dbc.Label('이름'), dbc.Input(id='ldn-name')], md=4),
                    dbc.Col([dbc.Label('직책'), dbc.Input(id='ldn-assignment', placeholder='예: 팀장')], md=4),
                    dbc.Col([dbc.Label('사번 (선택)'), dbc.Input(id='ldn-sid')], md=4),
                ], className='g-2 mb-2'),
                dbc.Label('조직'), dbc.Input(id='ldn-org', placeholder='예: ○○연구팀'),
                html.Div('사번을 넣으면 다음 불러오기 때 인사 정보 빈 칸·경력·평가·리더십진단이 채워집니다. '
                         '직접 추가한 리더는 직책자 목록에 없어도 그대로 남습니다.', className='small text-muted mt-2'),
                dbc.Alert(id='ldn-error', color='danger', is_open=False, className='mt-3 mb-0'),
            ]),
            dbc.ModalFooter([dbc.Button('취소', id='ldn-cancel', color='secondary', outline=True),
                             dbc.Button('추가', id='ldn-save', color='primary')]),
        ], id='ldn-modal', is_open=False),
        dbc.Row([
            dbc.Col(dbc.Input(id='ld-q', type='search', debounce=True,
                              placeholder='성명·사원번호·조직·과제·Knox ID 검색 (칸별 거르기는 표 머리 아래 칸)'), md=4),
            dbc.Col(dbc.Checkbox(id='ld-former', value=False, label='지난 리더 포함'), md=2,
                    className='d-flex align-items-center'),
            dbc.Col(dbc.Button([html.I(className='bi bi-arrow-repeat me-1'), 'SAIT에서 불러오기'],
                               id='ld-sync', color='secondary', outline=True, className='w-100',
                               disabled=not leader_sync.is_available(),
                               title='조직 직책자(보직장)·R.Master 를 People in SAIT 와 비교해 바뀔 것을 먼저 보여 줍니다 — '
                                     '새 리더·바뀐 정보·지난 리더·경력·평가·리더십진단 중 고른 것만 반영. '
                                     '화면에서 고친 칸은 그대로 둡니다.'),
                    md=2),
            dbc.Col(dbc.ButtonGroup([
                dbc.Button([html.I(className='bi bi-file-earmark-spreadsheet me-1'), '엑셀 업로드'], href='/leaders/import',
                           color='secondary', outline=True,
                           title='리더급 현황 칸·평가·주요 이력 등을 엑셀로 한꺼번에 (임원 엑셀 업로드와 같은 방식)'),
                dbc.Button([html.I(className='bi bi-person-plus me-1'), '직접 추가'], id='ldn-open', color='primary'),
            ], className='w-100'), md=4),
        ], className='g-2 mb-2'),
        dbc.Card(dbc.CardBody([
            html.Div([
                html.Span([html.I(className='bi bi-calendar-check me-1'), '기준일'], className='fw-semibold me-2'),
                dbc.Input(id='ld-date', type='date', size='sm', style={'width': '160px'}, className='me-1',
                          value=date.today().isoformat()),  # 처음에는 늘 오늘 = 지금까지 고친 최신 현황
                dbc.Button('오늘', id='ld-today', size='sm', color='secondary', outline=True, className='me-2'),
                dbc.Button([html.I(className='bi bi-pencil-square me-1'), '수정'], id='ld-edit', size='sm',
                           color='primary', className='me-1',
                           title='이 기준일 명단을 고칩니다 (확정본이 없는 날이면 직전 기준일 명단을 불러올지 먼저 묻습니다)'),
                dbc.Button([html.I(className='bi bi-check2 me-1'), '수정 마침'], id='ld-edit-done', size='sm',
                           color='success', className='me-2', style={'display': 'none'},
                           title='수정을 마치고 조회로 — 오늘이 아닌 기준일은 이 기준일 확정본으로 저장합니다'),
                dbc.Select(id='ld-ver', value='', size='sm', style={'width': '260px'}, className='me-2',
                           options=[{'label': '확정본 기준일로 이동…', 'value': ''}]),
                dbc.Input(id='ld-ver-note', size='sm', placeholder='메모 (예: 상반기 보임)', style={'width': '170px'},
                          className='me-1 ms-auto'),
                dbc.Button('이 기준일 확정본 저장', id='ld-ver-save', size='sm', color='primary', outline=True, className='me-1',
                           title='보이는 명단을 이 기준일 확정본(그때 명단 그대로 남기는 사본)으로 저장합니다 (메모를 바꿀 때도)'),
                dbc.Button([html.I(className='bi bi-download me-1'), '확정본 엑셀'], id='ld-ver-download', size='sm',
                           color='secondary', outline=True, className='me-1', style={'display': 'none'}),
                dbc.Button([html.I(className='bi bi-trash me-1'), '확정본 지우기'], id='ld-ver-delete', size='sm',
                           color='danger', outline=True, style={'display': 'none'}),
            ], className='d-flex align-items-center flex-wrap gap-1'),
            html.Div([
                html.Span('지금 보이는 명단을', className='small text-muted'),
                dbc.Input(id='ld-as-date', type='date', size='sm', style={'width': '160px'}),
                dbc.Button([html.I(className='bi bi-save me-1'), '이 날짜 확정본으로 저장'], id='ld-as-save', size='sm',
                           color='primary', outline=True,
                           title='보이는 명단·칸 그대로 고른 날짜의 확정본으로 남깁니다 (그 날짜 확정본이 있으면 덮어쓰기 — 먼저 묻습니다)'),
                html.Span(className='flex-grow-1'),
                html.Span('확정본', className='small text-muted'),
                dbc.Select(id='ld-del-ver', size='sm', style={'width': '230px'}, options=[], placeholder='지울 확정본 고르기'),
                dbc.Button([html.I(className='bi bi-trash me-1'), '지우기'], id='ld-del-go', size='sm', color='danger',
                           outline=True, title='고른 확정본을 지웁니다 (먼저 묻습니다) — 명단(기간)·사람·기록은 그대로'),
                dcc.ConfirmDialog(id='ld-as-confirm'), dcc.Store(id='ld-as-target'),
                dcc.ConfirmDialog(id='ld-del-confirm'), dcc.Store(id='ld-del-target'),
            ], className='d-flex align-items-center flex-wrap gap-1 mt-2 pt-2 border-top'),
            html.Div(id='ld-ver-info', className='small mt-2'),
            html.Div(id='ld-mode-note', className='small mt-2'),
            html.Div(id='ld-up-wrap', style={'display': 'none'}, children=html.Div(id='ld-up-box', style={'display': 'none'}, className='mt-2', children=[
                dcc.Upload(id='ld-ver-upload', multiple=False, accept='.xlsx,.xlsm,.xls,.csv',
                           children=html.Div([html.I(className='bi bi-upload me-1'),
                                              '이 기준일 명단을 엑셀로 덮어쓰기 — 파일을 끌어 놓거나 눌러서 고르기 '
                                              '(첫 줄은 칸 이름: 성명·사원번호와 리더급 현황 칸, 다른 칸은 더한 칸으로)']),
                           className='border border-2 rounded p-2 small text-muted text-center',
                           style={'borderStyle': 'dashed', 'cursor': 'pointer'}),
                html.Div([dcc.Dropdown(id='ld-up-mail', options=excel_import.mail_file_options(att), value=att,
                                       placeholder='또는 받은 메일의 엑셀 첨부에서 고르기 (파일 이름·메일 제목으로 찾기)',
                                       className='flex-grow-1'),
                          dbc.Button([html.I(className='bi bi-envelope-paper me-1'), '불러오기'], id='ld-up-mail-go',
                                     size='sm', color='secondary', outline=True)],
                         className='d-flex align-items-center gap-2 mt-2'),
                dcc.Store(id='ld-up-data'),
                html.Div(id='ld-up-preview', className='small mt-2'),
                change_review.editor('ld-up-cells'),
                html.Div([
                    dbc.Button('덮어쓰기', id='ld-up-apply', size='sm', color='danger', className='me-2'),
                    dbc.Button('취소', id='ld-up-cancel', size='sm', color='secondary', outline=True),
                ], id='ld-up-actions', style={'display': 'none'}, className='mt-1'),
            ])),
        ], className='py-2'), className='mb-2'),
        dcc.Download(id='ld-ver-dl'),
        dcc.Loading(dbc.Alert(id='ld-msg', is_open=False, dismissable=True, className='py-2 small'), type='dot'),
        html.Div([
            html.Span(id='ld-count', className='small text-muted me-auto'),
            html.Span(id='ld-picked', className='small me-2'),
            html.Span(id='ld-edit-tools', style={'display': 'none'}, children=html.Span(className='d-inline-flex gap-1', children=[
            dbc.Button([html.I(className='bi bi-person-dash me-1'), '명단에서 빼기'], id='ld-delete', size='sm',
                       color='danger', outline=True, className='me-1', disabled=True,
                       title='고른 사람을 이 기준일 명단에서 뺍니다 — 사람·기록은 지우지 않고, 다른 기준일 명단도 그대로. '
                             '아래 "명단에 넣기"로 되돌릴 수 있습니다'),
            dcc.ConfirmDialog(id='ld-delete-confirm'),
            dbc.ButtonGroup([
                dbc.Button(html.I(className='bi bi-arrow-up'), id='ld-up', size='sm', color='secondary', outline=True,
                           disabled=True, title='고른 줄을 한 칸 위로'),
                dbc.Button(html.I(className='bi bi-arrow-down'), id='ld-down', size='sm', color='secondary', outline=True,
                           disabled=True, title='고른 줄을 한 칸 아래로'),
                dbc.Button('편제 순', id='ld-order-reset', size='sm', color='secondary', outline=True,
                           title='이 기준일부터 명단 순서를 조직 편제 순으로 되돌립니다 (이 기준일에 직접 옮긴 순서를 지움)'),
            ], className='me-1'),
            ])),
            dbc.Button([html.I(className='bi bi-layout-three-columns me-1'), '칸 고르기'], id='lc-open', size='sm',
                       color='secondary', outline=True, className='me-1',
                       title='이 기준일 표에 보일 칸을 고르고, 필요한 칸을 더합니다 (기준일마다 따로)'),
            dbc.Button([html.I(className='bi bi-file-earmark-excel me-1'), '엑셀 내보내기'], id='lx-open', size='sm',
                       color='primary', title='기준일 전체 명단 — 화면의 칸 그대로, 필요하면 항목을 더해서 (파일 이름 날짜는 기준일)'),
        ], className='d-flex align-items-center flex-wrap gap-1 mb-2'),
        html.Div(id='ld-add-row', style={'display': 'none'}, children=html.Div(className='d-flex align-items-center flex-wrap gap-1 mb-2', children=[
            dcc.Dropdown(id='ld-add-person', multi=True, placeholder='명단에 넣을 사람 — 이름·사번·Knox ID 로 찾기 (이 앱의 사람 + People in SAIT 임직원 전체)',
                         style={'minWidth': '360px'}, className='me-2'),
            dbc.Button([html.I(className='bi bi-person-plus me-1'), '명단에 넣기'], id='ld-add-go', size='sm',
                       color='secondary', outline=True),
        ])),
        dash_table.DataTable(
            id='ld-table', data=[], row_selectable='multi', selected_row_ids=[], page_action='none', editable=False,
            sort_action='native', filter_action='native', markdown_options={'link_target': '_self'},
            columns=[{'id': c, 'name': c, **({'editable': False} if c in leaders.COMPUTED else {})}
                     for c in leaders.DEFAULT_COLUMNS]
            + [{'id': _LINK, 'name': _LINK, 'presentation': 'markdown', 'editable': False}],
            fixed_rows={'headers': True},
            # 창 크기만큼 — 가로는 남는 폭을 다 쓰고, 세로는 창 높이에서 위쪽 머리만 뺀 만큼 (표 안에서 스크롤)
            style_table={'overflowX': 'auto', 'overflowY': 'auto', 'width': '100%', 'minHeight': '320px',
                         'maxHeight': 'calc(100vh - 140px)'},
            style_cell={'textAlign': 'left', 'fontSize': '0.8rem', 'fontFamily': 'inherit', 'whiteSpace': 'normal',
                        'height': 'auto', 'padding': '4px 6px', 'minWidth': '64px', 'maxWidth': '360px'},
            style_cell_conditional=[{'if': {'column_id': c}, 'textAlign': 'center'}
                                    for c in ('CL',)],
            style_header={'fontWeight': 600, 'backgroundColor': 'var(--bs-tertiary-bg)', 'whiteSpace': 'normal'},
            style_data_conditional=[{'if': {'filter_query': '{former} = 1'}, 'color': '#9aa0a6'},
                                    {'if': {'column_id': _EDIT}, 'cursor': 'pointer', 'color': 'var(--bs-primary)',
                                     'width': '28px', 'textAlign': 'center'}]
            + [{'if': {'column_id': c}, 'backgroundColor': 'var(--bs-tertiary-bg)'} for c in leaders.FROM_DB]
            # People in SAIT 값을 고친 칸 — 노랗게 (비우면 SAIT 값으로 돌아감)
            + [{'if': {'filter_query': f'{{ov}} contains "|{c}|"', 'column_id': c},
                'backgroundColor': 'rgba(255,193,7,.25)'} for c in leaders.FROM_DB],
            css=[{'selector': '.dash-cell-value p', 'rule': 'margin: 0'}],
        ),
        html.Div(['칸을 누르고 고친 뒤 Enter — 바로 저장됩니다. 과제구분처럼 불러올 수 없는 칸을 채우세요. ',
                  'Platform·그룹·부서명·부서원 수(회색)는 사번으로 People in SAIT 에서 읽는 칸인데, 틀리면 고칠 수 있습니다 — '
                  '고친 칸은 노랗게 보이고 다시 불러와도 고친 값이 앞서며, 칸을 비우면 SAIT 값으로 돌아갑니다 '
                  '(부서원 수는 비우면 빈칸으로 저장 — 자동 숫자로는 ✎ 의 \'People in SAIT에서 불러오기\'). '
                  '보직 수행기간은 보직 수행시작일로 계산하는 칸이라 고치지 않습니다. '
                  '보직 수행시작일은 2023.3.1 · 20230301 처럼 넣어도 2023-03-01 로 맞춥니다. ',
                  '"상세"는 기록·경력·평가·리더십진단 화면. 표 머리 아래 칸에 글자를 넣으면 그 칸으로 거릅니다 (예: 보직구분에 팀장). 직책구분·보직구분·보직상세는 ✎ 에서 목록으로 고르거나 직접 적을 수 있습니다.'],
                 className='small text-muted mt-2'),
        html.Div(id='ld-saved', className='small text-success'),
    ])


def _row(r: dict, cols: list[str]) -> dict:
    link = f"[{'지난 리더' if r['former'] else '열기'}](/people/{r['id']})"
    ov = '|' + '|'.join(c for c in r.get('edited') or [] if c in leaders.FROM_DB) + '|'  # SAIT 값을 고친 칸
    return {**{c: r.get(c, '') for c in cols}, _LINK: link, 'id': r['id'], 'former': 1 if r['former'] else 0,
            'ov': ov, _EDIT: '✎'}


def _is_today(day: str | None) -> bool:
    return not day or day == date.today().isoformat()


_LOCKED = tuple(leader_terms.TERM_COMPUTED)  # 기간으로 계산하는 칸 (수행기간)
# ✎ 창 위쪽에서 빼는 칸 — 보직·직책 기간으로 정해져 아래 이력에서만 고친다. 조직 칸(Platform·그룹·과제/파트명)은
# 위에서도 그 기준일 값으로 고칠 수 있다 (비우면 보직의 조직으로)
_FROM_TERMS = _LOCKED + leader_terms.CODE_COLS + leader_terms.TERM_DATE_COLS


def _columns(live: bool, cols: list[str]) -> list[dict]:
    """보이는 칸 — 기간으로 계산하는 칸(수행기간)만 잠근다. People in SAIT 에서 읽는 칸도 고칠 수 있다."""
    locked = _LOCKED
    return [{'id': _EDIT, 'name': '', 'editable': False}] \
        + [{'id': c, 'name': leaders.label(c), **({'editable': False} if c in locked else {})} for c in cols] \
        + [{'id': _LINK, 'name': _LINK, 'presentation': 'markdown', 'editable': False}]


@callback(Output('ld-table', 'data'), Output('ld-count', 'children'), Output('ld-table', 'columns'),
          Output('ld-table', 'selected_row_ids', allow_duplicate=True), Output('ld-table', 'selected_rows'),
          Input('ld-q', 'value'), Input('ld-former', 'value'), Input('ld-refresh', 'data'), Input('ld-date', 'value'),
          prevent_initial_call='initial_duplicate')
def render(q, former, _, day):
    """표를 다시 그리면 고른 줄도 비운다 (줄 번호·id 가 어긋나지 않게)."""
    return (*_render(q, former, day), [])


def _render(q, former, day):
    """기준일 명단 — 보직·직책 기간으로 계산 (services/leader_terms.py)."""
    leader_terms.ensure()
    cols = leaders.live_columns() if _is_today(day) else leader_versions.columns_for(day)
    try:
        rows = leader_terms.roster(day or date.today().isoformat(), q or '', include_former=bool(former))
    except ValueError as e:
        return [], str(e), _columns(True, cols), []
    when = '오늘 기준' if _is_today(day) else f'{day} 기준'
    if not rows:
        hint = ' — "People in SAIT에서 불러오기"나 "직접 추가"로 리더를 넣으세요.' if not q else ''
        return [], f'{when} 리더가 없습니다' + hint, _columns(True, cols), []
    kinds: dict[str, int] = {}
    for r in rows:
        if not r['former']:
            kinds[r['직책구분'] or '-'] = kinds.get(r['직책구분'] or '-', 0) + 1
    n = sum(not r['former'] for r in rows)
    return ([_row(r, cols) for r in rows], f"{when} {n}명 (" + ' · '.join(f'{k} {c}' for k, c in kinds.items()) + ')',
            _columns(True, cols), [])


def _diff_view(d: dict, title: str):
    """버전 비교 — 요약 한 줄과 펼쳐 보는 자세한 내용."""
    if not leader_versions.has_changes(d):
        return html.Div(f'{title}: 바뀐 것 없음', className='text-muted')
    items = [html.Li(['새로 ', html.B(f"{r.get('성명')}"), f" ({r.get('직책구분') or ''} {r.get('부서명') or ''})".rstrip()])
             for r in d['added']]
    items += [html.Li(['빠짐 ', html.B(f"{r.get('성명')}"), f" ({r.get('직책구분') or ''} {r.get('부서명') or ''})".rstrip()])
              for r in d['removed']]
    items += [html.Li([html.B(c['name']), ' — ', '; '.join(f'{col}: {a or "(없음)"} → {b or "(없음)"}' for col, a, b in c['cols'])])
              for c in d['changed']]
    return html.Details([html.Summary(f"{title}: {leader_versions.summary(d)}"), html.Ul(items, className='mb-0 mt-1')])


@callback(Output('ld-ver', 'options'), Output('ld-ver-info', 'children'),
          Output('ld-ver-download', 'style'), Output('ld-ver-delete', 'style'), Output('ld-ver-save', 'style'),
          Output('ld-add-person', 'options'), Output('ld-add-person', 'value'), Output('ld-former', 'disabled'),
          Output('ld-up-box', 'style'), Output('ld-order-reset', 'style'), Output('ld-del-ver', 'options'),
          Input('ld-refresh', 'data'), Input('ld-date', 'value'), Input('ld-info-refresh', 'data'))
def versions(_, day, _info=None):
    out = _versions(day)
    return (*out, [o for o in out[0] if o['value']] or [{'label': '저장된 기준일 없음', 'value': '', 'disabled': True}])


def _versions(day):
    """기준일 안내 — 명단은 보직·직책 기간으로 계산, 그날 확정본이 있으면 확정본과 비교, 없으면 직전 확정본과 비교.
    명단에 넣을 수 있는 사람."""
    vs = leader_versions.list_versions()
    opts = [{'label': '확정본 기준일로 이동…', 'value': ''}] + [
        {'label': f"{v['valid_date']} · {v['count']}명" + (f" · {v['note']}" if v['note'] else ''),
         'value': v['valid_date']} for v in vs]
    hide, show = {'display': 'none'}, {}
    when = '오늘' if _is_today(day) else day
    try:
        rows, _ = leader_versions.rows_for(day or date.today().isoformat())
    except ValueError as e:
        return opts, html.Div(str(e), className='text-danger'), hide, hide, hide, [], [], False, hide, hide
    head = html.Div(f'{when} 기준 명단 — 그날 맡은 보직·직책 기간으로 계산합니다. 칸을 고치면 그날 걸친 기간에 저장되고, '
                    '사람을 빼거나 넣으면 그날부터 기간이 끝나거나 시작됩니다. 기간은 줄 맨 앞 ✎ 에서 봅니다.',
                    className='text-muted')
    v = leader_versions.get(day or date.today().isoformat())
    if v:
        note = html.Div(f"확정본 있음 — 저장 {v['saved_at']} {v['saved_by']}".rstrip()
                        + (f" · {v['note']}" if v['note'] else ''), className='text-success')
        cmp = _diff_view(leader_versions.diff(v['rows'], rows), '확정본과 지금 계산한 명단 비교')
    else:
        prev = leader_versions.previous(day or date.today().isoformat())
        note = None
        cmp = _diff_view(leader_versions.diff(prev['rows'], rows), f"직전 확정본({prev['valid_date']})과 비교") \
            if prev else None
    have = {str(r['person_id']) for r in rows}
    adds = [{'label': c['label'], 'value': c['id']} for c in leaders.people_choices() if str(c['id']) not in have]
    return (opts, [head, note, cmp], show if v else hide, show if v else hide, show, adds, [], False, show, show)


# ── 조회 / 수정 — 기준일을 고르면 조회, '수정'을 눌러야 고친다 ─────────────────────

@callback(Output('ld-mode', 'data'), Output('ld-start-modal', 'is_open'), Output('ld-start-body', 'children'),
          Output('ld-start-prev', 'style'),
          Output('ld-msg', 'children', allow_duplicate=True), Output('ld-msg', 'is_open', allow_duplicate=True),
          Output('ld-msg', 'color', allow_duplicate=True), Output('ld-refresh', 'data', allow_duplicate=True),
          Input('ld-date', 'value'), Input('ld-edit', 'n_clicks'), Input('ld-edit-done', 'n_clicks'),
          Input('ld-start-prev', 'n_clicks'), Input('ld-start-keep', 'n_clicks'), Input('ld-start-cancel', 'n_clicks'),
          State('ld-ver-note', 'value'), State('ld-refresh', 'data'), prevent_initial_call=True)
def set_mode(day, _e, _d, _p, _k, _c, note, r):
    """기준일을 바꾸면 조회로. '수정' — 오늘이거나 그날 확정본이 있으면 바로, 없으면 직전 기준일 명단을 불러올지 묻는다.
    '수정 마침' — 오늘이 아니면 보이는 명단을 그 기준일 확정본으로 저장."""
    nu = no_update
    trig = ctx.triggered_id
    day = day or date.today().isoformat()
    if trig == 'ld-date':
        return 'view', False, nu, nu, nu, nu, nu, nu
    if not (ctx.triggered and ctx.triggered[0]['value']):
        return (nu,) * 8
    try:
        if trig == 'ld-edit':
            st = leader_versions.start_edit(day)
            if st['today'] or st['has']:
                return 'edit', False, nu, nu, nu, nu, nu, nu
            body = [html.P(f"{day} 기준으로 저장된 명단(확정본)이 없습니다."),
                    html.Ul([
                        html.Li([html.B('직전 기준일 명단 불러와 수정'), f" — {st['previous']} 명단을 이 기준일 명단으로 불러온 뒤 고칩니다 "
                                 '(사람·칸 값을 그 명단에 맞춤).'] if st['previous'] else
                                [html.B('직전 기준일 명단 없음'), ' — 이 날짜 앞에 저장된 기준일이 없습니다.']),
                        html.Li([html.B('지금 계산된 명단으로 수정'), ' — 보직·직책 이력으로 계산해 지금 보이는 명단을 그대로 고칩니다.']),
                    ], className='mb-1'),
                    html.Div('어느 쪽이든 고친 내용은 그날 걸친 보직·직책 기간에 저장되어 이후 기준일에도 이어집니다. '
                             '"수정 마침"을 누르면 이 기준일 확정본으로 저장됩니다.', className='small text-muted')]
            return nu, True, body, {} if st['previous'] else {'display': 'none'}, nu, nu, nu, nu
        if trig == 'ld-start-cancel':
            return nu, False, nu, nu, nu, nu, nu, nu
        if trig == 'ld-start-keep':
            return 'edit', False, nu, nu, nu, nu, nu, nu
        if trig == 'ld-start-prev':
            res = leader_versions.load_previous(day, by=auth.current_name())
            msg = f"{res['from']} 명단을 {day} 기준으로 불러왔습니다 ({res['count']}명) — 고친 뒤 '수정 마침'을 누르세요."
            if res['errors']:
                msg += ' 못 옮긴 것: ' + ' / '.join(res['errors'][:5])
            return 'edit', False, nu, nu, msg, True, 'warning' if res['errors'] else 'success', (r or 0) + 1
        if trig == 'ld-edit-done':
            if _is_today(day):
                return 'view', False, nu, nu, '수정을 마쳤습니다 — 오늘 명단은 고친 즉시 저장됩니다.', True, 'success', nu
            prev = leader_versions.get(day)
            v = leader_versions.keep(day, by=auth.current_name(), note=note or (prev['note'] if prev else ''))
            return ('view', False, nu, nu, f"수정을 마치고 {day} 기준 확정본으로 저장했습니다 ({v['count']}명).", True,
                    'success', (r or 0) + 1)
    except ValueError as e:
        return nu, False, nu, nu, str(e), True, 'warning', nu
    return (nu,) * 8


@callback(Output('ld-table', 'editable'), Output('ld-table', 'hidden_columns'), Output('ld-edit', 'style'),
          Output('ld-edit-done', 'style'), Output('ld-edit-tools', 'style'), Output('ld-add-row', 'style'),
          Output('ld-up-wrap', 'style'), Output('ld-mode-note', 'children'),
          Input('ld-mode', 'data'), Input('ld-date', 'value'))
def show_mode(mode, day):
    """조회: 표를 잠그고 ✎·빼기·순서·넣기·엑셀 덮어쓰기를 숨긴다. 수정: 모두 보인다."""
    hide, show = {'display': 'none'}, {}
    when = '오늘' if _is_today(day) else day
    if mode == 'edit':
        note = dbc.Alert([html.I(className='bi bi-pencil-square me-1'), html.B(f'{when} 기준 명단 수정 중'),
                          ' — 칸을 고치면 바로 저장되고 그날부터 이후 기준일에도 이어집니다 (보직·직책 기간). '
                          + ('다 고쳤으면 "수정 마침".' if _is_today(day) else
                             '다 고쳤으면 "수정 마침"(이 기준일 확정본으로 저장).')],
                         color='warning', className='py-1 px-2 mb-0 small')
        return True, [], hide, show, show, show, show, note
    note = html.Div([html.I(className='bi bi-eye me-1'), f'{when} 기준 명단 조회 중 — 고치려면 "수정"을 누르세요.'],
                    className='text-muted')
    return False, [_EDIT], show, hide, hide, hide, hide, note


@callback(Output('ld-date', 'value'), Output('ld-ver', 'value'), Input('ld-ver', 'value'), Input('ld-today', 'n_clicks'),
          prevent_initial_call=True)
def jump(ver, today):
    """저장된 기준일로 이동 · 오늘 — 고르기 칸은 다시 비운다 (같은 콜백 안에서만 — 서로 부르는 고리가 생기지 않게)."""
    if ctx.triggered_id == 'ld-today':
        return (date.today().isoformat(), no_update) if today else (no_update, no_update)
    return (ver, '') if ver else (no_update, no_update)


@callback(Output('ld-msg', 'children', allow_duplicate=True), Output('ld-msg', 'is_open', allow_duplicate=True),
          Output('ld-msg', 'color', allow_duplicate=True), Output('ld-refresh', 'data', allow_duplicate=True),
          Input('ld-ver-save', 'n_clicks'), Input('ld-add-go', 'n_clicks'),
          State('ld-date', 'value'), State('ld-ver-note', 'value'), State('ld-add-person', 'value'),
          State('ld-refresh', 'data'), prevent_initial_call=True)
def keep_version(_s, _a, day, note, add_ids, r):
    """이 기준일로 저장 · 명단에 넣기."""
    nu = no_update
    if not (ctx.triggered and ctx.triggered[0]['value']):
        return (nu,) * 4
    trig, by = ctx.triggered_id, auth.current_name()
    try:
        if trig == 'ld-add-go':
            if not add_ids:
                return '명단에 넣을 사람을 고르세요.', True, 'warning', nu
            ids, notes = _resolve_picks(add_ids, today=_is_today(day))
            if _is_today(day):
                leaders.restore_to_roster(ids)  # 예전에 뺀 리더면 불러오기 제외 목록에서도 푼다
            names = leader_terms.join(ids, day)
            when = '오늘' if _is_today(day) else day
            done = notes + ([f"{when}부터 명단에 넣음: {', '.join(names)} (✎ 에서 보직·직책 기간을 고치세요)"] if names else [])
            return ' · '.join(done) or '이미 그날 명단에 있습니다.', True, 'success', (r or 0) + 1
        v = leader_versions.keep(day or date.today().isoformat(), by=by, note=note or '')
        return f"{v['valid_date']} 기준 명단을 확정본으로 저장했습니다 ({v['count']}명).", True, 'success', (r or 0) + 1
    except ValueError as e:
        return str(e), True, 'warning', nu


def _view_name(day: str) -> str:
    return '오늘 기준 명단' if _is_today(day) else f'{day} 기준 명단'


def _save_as(day: str, target: str, note: str, r):
    try:
        v = leader_versions.save_as(day or '', target, by=auth.current_name(), note=note or '')
    except ValueError as e:
        return str(e), True, 'warning', no_update
    return f"{_view_name(day)}을 {v['valid_date']} 확정본으로 저장했습니다 ({v['count']}명). " \
        f"'확정본 기준일로 이동…'에서 열 수 있습니다.", True, 'success', (r or 0) + 1


@callback(Output('ld-as-confirm', 'displayed'), Output('ld-as-confirm', 'message'), Output('ld-as-target', 'data'),
          Output('ld-msg', 'children', allow_duplicate=True), Output('ld-msg', 'is_open', allow_duplicate=True),
          Output('ld-msg', 'color', allow_duplicate=True), Output('ld-refresh', 'data', allow_duplicate=True),
          Input('ld-as-save', 'n_clicks'), State('ld-as-date', 'value'), State('ld-date', 'value'),
          State('ld-ver-note', 'value'), State('ld-refresh', 'data'), prevent_initial_call=True)
def ask_save_as(n, target, day, note, r):
    """보이는 명단을 다른 기준일로 저장 — 그 날짜 버전이 있으면 덮어쓸지 먼저 묻는다."""
    nu = no_update
    if not n:
        return (nu,) * 7
    if not target:
        return False, nu, nu, '저장할 날짜를 고르세요.', True, 'warning', nu
    old = leader_versions.get(target)
    if old is not None and target != (day or '')[:10]:
        msg = (f"{target} 확정본({old['count']}명" + (f" · {old['note']}" if old['note'] else '') + ')이 이미 있습니다.\n'
               f"{_view_name(day)}으로 덮어쓸까요?")
        return True, msg, target, nu, nu, nu, nu
    return (False, nu, nu, *_save_as(day, target, note, r))


@callback(Output('ld-msg', 'children', allow_duplicate=True), Output('ld-msg', 'is_open', allow_duplicate=True),
          Output('ld-msg', 'color', allow_duplicate=True), Output('ld-refresh', 'data', allow_duplicate=True),
          Input('ld-as-confirm', 'submit_n_clicks'), State('ld-as-target', 'data'), State('ld-date', 'value'),
          State('ld-ver-note', 'value'), State('ld-refresh', 'data'), prevent_initial_call=True)
def do_save_as(n, target, day, note, r):
    if not n or not target:
        return (no_update,) * 4
    return _save_as(day, target, note, r)


@callback(Output('ld-del-confirm', 'displayed'), Output('ld-del-confirm', 'message'), Output('ld-del-target', 'data'),
          Output('ld-msg', 'children', allow_duplicate=True), Output('ld-msg', 'is_open', allow_duplicate=True),
          Output('ld-msg', 'color', allow_duplicate=True),
          Input('ld-del-go', 'n_clicks'), Input('ld-ver-delete', 'n_clicks'), State('ld-del-ver', 'value'),
          State('ld-date', 'value'), prevent_initial_call=True)
def ask_delete_version(_g, _v, picked, day):
    """기준일 버전 지우기 — 늘 먼저 묻는다. 아래 '저장된 기준일'에서 고른 것, 또는 보고 있는 기준일(이 기준일 버전 지우기)."""
    nu = no_update
    if not (ctx.triggered and ctx.triggered[0]['value']):
        return (nu,) * 6
    target = (day if ctx.triggered_id == 'ld-ver-delete' else picked) or ''
    v = leader_versions.get(target) if target else None
    if v is None:
        return False, nu, nu, '지울 확정본을 고르세요.', True, 'warning'
    msg = (f"{v['valid_date']} 확정본({v['count']}명" + (f" · {v['note']}" if v['note'] else '') + ')을 지울까요?\n'
           '저장해 둔 사본만 지웁니다 — 그날 명단은 보직·직책 기간으로 계속 볼 수 있습니다.')
    return True, msg, v['valid_date'], nu, nu, nu


@callback(Output('ld-msg', 'children', allow_duplicate=True), Output('ld-msg', 'is_open', allow_duplicate=True),
          Output('ld-msg', 'color', allow_duplicate=True), Output('ld-refresh', 'data', allow_duplicate=True),
          Input('ld-del-confirm', 'submit_n_clicks'), State('ld-del-target', 'data'), State('ld-refresh', 'data'),
          prevent_initial_call=True)
def do_delete_version(n, target, r):
    if not n or not target:
        return (no_update,) * 4
    leader_versions.delete(target)
    return f'{target} 기준 버전을 지웠습니다 (사람·기록·다른 기준일은 그대로).', True, 'secondary', (r or 0) + 1


@callback(Output('ld-ver-dl', 'data'), Input('ld-ver-download', 'n_clicks'), State('ld-date', 'value'),
          prevent_initial_call=True)
def download_version(n, day):
    v = leader_versions.get(day) if n and day else None
    if v is None:
        return no_update
    return dcc.send_bytes(leader_versions.export_xlsx(v), leader_versions.export_filename(v))


def _save_cells(day: str, key, changes: dict, by: str) -> tuple[list[str], list[str]]:
    """한 줄의 바뀐 칸들을 저장 → (저장한 칸, 못 한 까닭). 그날 걸친 기간(사람 칸은 사람)에 (leader_terms.set_cell)."""
    saved, errors = [], []
    for c, v in changes.items():
        try:
            leader_terms.set_cell(day, int(key), c, v)
            saved.append(c)
        except ValueError as e:
            errors.append(f'{c}: {e}')
    return saved, errors


def _fresh_row(day: str, key, cols: list[str]) -> dict | None:
    """저장한 뒤 표에 다시 넣을 줄 — 수행기간 계산·SAIT 값으로 되돌림·고친 칸 표시까지 반영된 값."""
    r = leader_terms.roster_row(int(key), day)
    return _row(r, cols) if r else None


def _done_message(day, names: list[str], errors: list[str]):
    where = '' if _is_today(day) else f' ({day} 기준)'
    parts = []
    if names:
        parts.append(html.Span(f"저장했습니다{where}: {', '.join(names)}", className='text-success'))
    if errors:
        parts.append(html.Div('저장하지 못한 칸 — ' + ' / '.join(errors), className='text-danger'))
    return parts or no_update


@callback(Output('ld-saved', 'children'), Output('ld-table', 'data', allow_duplicate=True),
          Output('ld-info-refresh', 'data'),
          Input('ld-table', 'data_timestamp'), State('ld-table', 'data'),
          State('ld-table', 'data_previous'), State('ld-date', 'value'), State('ld-table', 'columns'),
          State('ld-info-refresh', 'data'), prevent_initial_call=True)
def save_edit(_ts, rows, prev, day, columns, n):
    """표 칸을 바로 고쳤을 때 — 바뀐 칸만 저장하고, 그 줄만 저장된 값으로 다시 채운다(Patch — 다른 칸을 고치는 중이어도
    지우지 않음). 사번·성명·CL 등은 사람에게, 그 밖의 칸은 그 기준일에 걸친 보직·직책 기간에 (leader_terms.set_cell)."""
    if not prev or not rows:
        return no_update, no_update, no_update
    before = {x['id']: x for x in prev}
    cols = [c['id'] for c in columns or [] if c['id'] not in _ROW_META]
    by = auth.current_name()
    fresh = True  # 기준일 안내(비교)도 다시
    names, errors, patch = [], [], Patch()
    for i, row in enumerate(rows):
        old = before.get(row['id'])
        if old is None:
            continue
        changes = {c: str(row.get(c) or '').strip() for c in row if c not in _ROW_META
                   and (row.get(c) or '') != (old.get(c) or '')}
        if not changes:
            continue
        saved, errs = _save_cells(day, row['id'], changes, by)
        names += [f"{row.get('성명') or ''} {c}" for c in saved]
        errors += [f"{row.get('성명') or ''} {e}" for e in errs]
        new = _fresh_row(day, row['id'], cols)
        if new:
            for c in cols + ['ov']:
                if c in new:
                    patch[i][c] = new[c]
    if names and _is_today(day):
        leader_versions.save_if_changed(by=by, note='화면에서 고침')
    if not names and not errors:
        return no_update, no_update, no_update
    return _done_message(day, names, errors), patch, ((n or 0) + 1 if fresh else no_update)


# ── 줄 고치기 창 (✎) — 칸마다 입력 칸으로: 날짜는 날짜 고르기, O 칸·직책구분은 고르기 ─────────

_PRESETS = {'직책구분': leader_codes.TITLE_OPTIONS, '보직구분': leader_codes.POST_KIND_OPTIONS,
            '보직상세': leader_codes.POST_DETAIL_OPTIONS}  # 기본 보기 (목록에 없는 말도 적을 수 있다)
_NO_OPTIONS = ('사원번호', '성명', 'Knox ID', '보직 수행시작일', '부서원 수')


def _field(c: str, v: str, live: bool, sait: dict, i: int = 0, seen: list[str] | None = None):
    """줄 고치기 칸 하나 — 모두 글자 입력 칸이고, 고를 수 있는 보기(이 칸에 쓰인 값·기본 보기)를 함께 띄운다
    (목록에 없는 값도 그대로 적을 수 있게)."""
    fid = {'type': 'le-f', 'col': c}
    preset = list(_PRESETS.get(c, []))
    opts = list(dict.fromkeys(preset + [x for x in seen or [] if x]))[:80]
    dl = f'le-dl-{i}'
    hint = ("SAIT 값: " + (sait.get(c) or '(없음)')) if live and c in sait else \
        'YYYY-MM-DD (2023.3.1 · 20230301 도 됨)' if c == '보직 수행시작일' else ('고르거나 직접 적기' if opts else '')
    ctl = dbc.Input(id=fid, size='sm', value=v or '', autoComplete='off', placeholder=hint,
                    **({'list': dl} if opts else {}))
    if opts:  # 입력 칸 옆 ▾ — 다른 리더의 이 칸에 쓰인 값을 늘 보이는 목록으로 (datalist 는 적힌 값으로 걸러져 잘 안 보임)
        ctl = dbc.InputGroup([ctl, dbc.DropdownMenu(
            [dbc.DropdownMenuItem(x, id={'type': 'le-o', 'col': c, 'v': k}) for k, x in enumerate(opts)],
            label='', size='sm', color='secondary', align_end=True, direction='down',
            toggle_class_name='border', toggle_style={'background': 'var(--bs-body-bg)', 'color': 'inherit'},
            class_name='le-opts')], size='sm')
    note = (html.Div(f"SAIT 값: {sait.get(c) or '(없음)'} — 비우면 SAIT 값으로", className='text-muted',
                     style={'fontSize': '0.72rem'}) if live and c in sait and c not in leaders.BLANKABLE else None)
    if c in leaders.BLANKABLE:  # 비우면 빈칸으로 저장 — 자동 숫자로는 이 버튼
        ctl = dbc.InputGroup([ctl, dbc.Button('People in SAIT에서 불러오기', id={'type': 'le-sait', 'col': c},
                                              size='sm', color='secondary', outline=True,
                                              title='고친 값·비운 것을 지우고 리더 DB 의 과제/파트명 조직 인원'
                                                    '(People in SAIT 기준, 하위 조직 포함)으로')], size='sm')
        note = html.Div('비우면 빈칸으로 저장', className='text-muted', style={'fontSize': '0.72rem'})
    return dbc.Col([dbc.Label(leaders.label(c), className='small mb-0'), ctl,
                    html.Datalist([html.Option(value=x) for x in opts], id=dl) if opts else None, note],
                   md=4, className='mb-2')


@callback(Output({'type': 'le-f', 'col': '부서원 수'}, 'value', allow_duplicate=True),
          Output('le-orig', 'data', allow_duplicate=True), Output('ld-saved', 'children', allow_duplicate=True),
          Output('ld-refresh', 'data', allow_duplicate=True),
          Input({'type': 'le-sait', 'col': ALL}, 'n_clicks'), State('le-key', 'data'), State('le-orig', 'data'),
          State('ld-date', 'value'), State('ld-refresh', 'data'), prevent_initial_call=True)
def reload_from_sait(clicks, key, orig, day, n):
    """✎ 의 'People in SAIT에서 불러오기' — 고친 값(비운 것 포함)을 지우고 자동 값으로 (바로 저장)."""
    t = ctx.triggered_id
    if not t or not any(clicks or []) or key is None:
        return (no_update,) * 4
    c = t['col']
    leaders.reset_person_status(int(key), c)
    v = str((leader_terms.roster_row(int(key), day or None) or {}).get(c) or '')
    return v, {**(orig or {}), c: v}, f"{c}: People in SAIT 값으로 되돌렸습니다 ({v or '빈칸'}).", (n or 0) + 1


@callback(Output({'type': 'le-f', 'col': MATCH}, 'value'), Input({'type': 'le-o', 'col': MATCH, 'v': ALL}, 'n_clicks'),
          State({'type': 'le-o', 'col': MATCH, 'v': ALL}, 'children'), prevent_initial_call=True)
def pick_option(clicks, labels):
    """▾ 목록에서 고른 값을 입력 칸에 — 고른 뒤에도 그대로 고쳐 적을 수 있다."""
    t = ctx.triggered_id
    if not t or not any(clicks or []):
        return no_update
    k = t['v']
    return labels[k] if k < len(labels or []) and (clicks[k] or 0) > 0 else no_update


@callback(Output('le-modal', 'is_open'), Output('le-head', 'children'), Output('le-hint', 'children'),
          Output('le-body', 'children'), Output('le-key', 'data'), Output('le-error', 'is_open'),
          Output('ld-table', 'active_cell'), Output('le-post-table', 'data'), Output('le-title-table', 'data'),
          Output('le-terms-msg', 'children'), Output('le-orig', 'data'),
          Output('le-person', 'style'), Output('le-term-form', 'style'),
          Input('ld-table', 'active_cell'), State('ld-table', 'derived_viewport_data'), State('ld-table', 'data'),
          State('ld-table', 'columns'), State('ld-date', 'value'), State('ld-mode', 'data'), prevent_initial_call=True)
def open_row_editor(cell, view, rows, columns, day, mode='edit'):
    """줄 맨 앞 ✎ 를 누르면 그 줄의 칸을 입력 칸으로 (표 칸을 바로 고치기보다 한글 입력·날짜 고르기가 편하게)."""
    nu = no_update
    if not cell or cell.get('column_id') != _EDIT or mode != 'edit':  # 조회 중에는 ✎ 를 숨긴다
        return (nu,) * 13
    shown = view if view is not None else rows
    rid = cell.get('row_id')
    row = next((r for r in rows or [] if r['id'] == rid), None) if rid is not None else \
        (shown[cell['row']] if shown and cell.get('row', -1) < len(shown) else None)
    if row is None:
        return (nu,) * 13
    live = _is_today(day)
    cols = [c['id'] for c in columns or [] if c['id'] not in _ROW_META and c['id'] not in _FROM_TERMS]
    sait = leaders.sait_values(int(row['id'])) if live and str(row['id']).isdigit() else {}
    # 이 칸에 다른 리더들이 쓴 값 — 보기로 (사람마다 다른 사번·이름·Knox ID·날짜는 빼고)
    seen = {c: sorted({str(r.get(c) or '').strip() for r in rows or []} - {''}) for c in cols if c not in _NO_OPTIONS}
    body = dbc.Row([_field(c, str(row.get(c) or ''), live, sait, i, seen.get(c)) for i, c in enumerate(cols)],
                   className='g-2')
    when = '오늘 기준' if live else f'{day} 기준'
    hint = (f'{when} 명단의 이 줄을 고칩니다. 아래 칸은 \'저장\'을 눌러야 저장되고 바뀐 칸만 저장합니다 — '
            '과제구분·과제명 등은 그날 걸친 기간에, 사번·성명·CL·Knox ID·부서명은 사람에게. '
            'Platform·그룹·과제/파트명은 비우면 보직의 조직으로 돌아갑니다. 보직구분·보직상세·직책구분·수행시작일은 '
            '맨 아래 보직·직책 이력을 눌러 고칩니다.')
    posts, titles = _term_rows(row['id'], day)
    orig = {c: str(row.get(c) or '').strip() for c in cols}
    return (True, f"{row.get('성명') or ''} 고치기", hint, body, row['id'], False, None, posts, titles, '', orig,
            {}, {'display': 'none'})


def _term_rows(pid, day) -> tuple[list[dict], list[dict]]:
    """→ (보직 이력 줄, 직책 이력 줄)."""
    d = day or date.today().isoformat()
    out = []
    for t in leader_terms.terms_of(int(pid)):
        lv = t['org_levels'] if t['kind'] == leader_terms.POST else {}
        src = ('불러옴(고침)' if t['edited'] else '불러옴') if t['source'] == 'sait' else '직접'
        post = t['kind'] == leader_terms.POST
        out.append({'id': t['id'], 'kind': t['kind'], 'title': t['title'],
                    'pk': leader_terms.post_kind(t) if post else '', 'pd': leader_terms.post_detail(t) if post else '',
                    'L1': lv.get(1, ''), 'L2': lv.get(2, ''),
                    'L3': lv.get(3, ''), 'start': t['start'], 'end': t['end'], 'src': src, 'note': t['note'],
                    'covers': 1 if leader_terms.covers(t, d) else 0})
    return [r for r in out if r['kind'] == leader_terms.POST], [r for r in out if r['kind'] != leader_terms.POST]


_TERM_POST_FIELDS = [('title', '보직명', []), ('pk', '보직구분', leader_codes.POST_KIND_OPTIONS),
                     ('pd', '보직상세', leader_codes.POST_DETAIL_OPTIONS),
                     ('L1', 'Platform', []), ('L2', '그룹', []), ('L3', '과제/파트', [])]
_TERM_TITLE_FIELDS = [('title', '직책구분', leader_codes.TITLE_OPTIONS)]
_SHOW, _HIDE = {}, {'display': 'none'}


def _term_by_id(pid, term_id) -> dict | None:
    return next((t for t in leader_terms.terms_of(int(pid)) if t['id'] == term_id), None)


def _term_values(t: dict) -> dict:
    """이력 하나 → 위 입력 칸 값 (보직구분·보직상세는 지금 보이는 값)."""
    post = t['kind'] == leader_terms.POST
    lv = t['org_levels'] if post else {}
    return {'title': t['title'] or '', 'pk': leader_terms.post_kind(t) if post else '',
            'pd': leader_terms.post_detail(t) if post else '', 'L1': lv.get(1, ''), 'L2': lv.get(2, ''),
            'L3': lv.get(3, ''), 'start': t['start'] or '', 'end': t['end'] or '', 'note': t['note'] or ''}


def _term_input(c: str, label: str, v: str, opts: list[str], md: int = 4, kind: str = 'text', hint: str = ''):
    fid = {'type': 'lt-f', 'col': c}
    ctl = dbc.Input(id=fid, size='sm', value=v or '', type=kind, autoComplete='off', placeholder=hint,
                    **({'list': f'lt-dl-{c}'} if opts else {}))
    if opts:  # ▾ — 코드 목록을 늘 보이게 (목록에 없는 말도 적을 수 있다)
        ctl = dbc.InputGroup([ctl, dbc.DropdownMenu(
            [dbc.DropdownMenuItem(x, id={'type': 'lt-o', 'col': c, 'v': k}) for k, x in enumerate(opts)],
            label='', size='sm', color='secondary', align_end=True, direction='down',
            toggle_class_name='border', toggle_style={'background': 'var(--bs-body-bg)', 'color': 'inherit'},
            class_name='le-opts')], size='sm')
    return dbc.Col([dbc.Label(label, className='small mb-0'), ctl,
                    html.Datalist([html.Option(value=x) for x in opts], id=f'lt-dl-{c}') if opts else None],
                   md=md, className='mb-2')


def _term_form(t: dict):
    """위쪽에 여는 이력 하나 고치기 칸 → (머리말, 입력 칸)."""
    post = t['kind'] == leader_terms.POST
    v = _term_values(t)
    src = ('People in SAIT 에서 불러옴' + (' (고침 — 다시 불러와도 그대로)' if t['edited'] else ' — 고치면 다시 불러와도 그대로'))\
        if t['source'] == 'sait' else '직접 넣음'
    fields = _TERM_POST_FIELDS if post else _TERM_TITLE_FIELDS
    head = [html.Span(f"{t['kind']} 이력 고치기", className='fw-semibold me-2'),
            html.Span(f"{v['start'] or '?'} ~ {v['end'] or '지금'} · {src}", className='small text-muted')]
    body = dbc.Row([_term_input(c, lab, v[c], opts, md=4 if post else 6,
                                hint='코드나 이름 (비우면 보직명으로)' if c in ('pk', 'pd') else
                                ('코드나 이름 — DE·R.Master 등' if not post else ''))
                    for c, lab, opts in fields]
                   + [_term_input('start', '시작일', v['start'], [], md=3, kind='date'),
                      _term_input('end', '종료일 (비우면 지금도 맡음)', v['end'], [], md=3, kind='date'),
                      _term_input('note', '메모', v['note'], [], md=6)], className='g-2')
    return head, body


@callback(Output({'type': 'lt-f', 'col': 'title'}, 'value', allow_duplicate=True),
          Input({'type': 'lt-f', 'col': 'pd'}, 'value'), State('le-term-id', 'data'), prevent_initial_call=True)
def fill_post_name(detail, term_id):
    """보직상세를 고르거나 적으면 보직명에 그 이름(괄호 뺀 것)을 먼저 넣는다 — 그 뒤 보직명을 고쳐도 된다."""
    name = leader_codes.detail_name(detail) if detail else ''
    return name or no_update


@callback(Output({'type': 'lt-f', 'col': MATCH}, 'value'), Input({'type': 'lt-o', 'col': MATCH, 'v': ALL}, 'n_clicks'),
          State({'type': 'lt-o', 'col': MATCH, 'v': ALL}, 'children'), prevent_initial_call=True)
def pick_term_option(clicks, labels):
    return pick_option(clicks, labels)


@callback(Output('le-post-table', 'data', allow_duplicate=True), Output('le-title-table', 'data', allow_duplicate=True),
          Output('le-terms-msg', 'children', allow_duplicate=True), Output('ld-refresh', 'data', allow_duplicate=True),
          Output('lt-head', 'children'), Output('lt-fields', 'children'), Output('lt-msg', 'children'),
          Output('le-term-form', 'style', allow_duplicate=True),
          Output('le-person', 'style', allow_duplicate=True), Output('le-term-id', 'data'), Output('lt-orig', 'data'),
          Input('le-post-table', 'active_cell'), Input('le-title-table', 'active_cell'),
          Input('le-add-post', 'n_clicks'), Input('le-add-title', 'n_clicks'),
          Input('lt-save', 'n_clicks'), Input('lt-delete', 'n_clicks'), Input('lt-back', 'n_clicks'),
          State('le-post-table', 'data'), State('le-title-table', 'data'),
          State({'type': 'lt-f', 'col': ALL}, 'value'), State({'type': 'lt-f', 'col': ALL}, 'id'),
          State('le-term-id', 'data'), State('lt-orig', 'data'), State('le-key', 'data'),
          State('ld-date', 'value'), State('ld-refresh', 'data'), prevent_initial_call=True)
def edit_terms(pcell, tcell, _ap, _at, _s, _d, _b, post_rows, title_rows, values, ids, term_id, orig, pid, day, r):
    """✎ 창의 보직·직책 이력 — 줄을 누르면 위에서 그 이력을 열고 '이력 저장'·'이력 지우기'. 더하기는 이 기준일부터
    새 이력을 만들고 바로 연다."""
    nu = no_update
    out = [nu] * 11
    if pid is None or not str(pid).isdigit():
        return out
    trig = ctx.triggered_id
    if trig not in ('le-post-table', 'le-title-table') and not (ctx.triggered and ctx.triggered[0]['value']):
        return out
    d = day or date.today().isoformat()
    msg, err, refresh, opened = '', '', False, None
    try:
        if trig in ('le-post-table', 'le-title-table'):
            cell, rows = (pcell, post_rows) if trig == 'le-post-table' else (tcell, title_rows)
            if not cell:
                return out
            rid = cell.get('row_id')
            row = next((x for x in rows or [] if x['id'] == rid), None) if rid is not None else \
                ((rows or [])[cell['row']] if cell.get('row', -1) < len(rows or []) else None)
            opened = _term_by_id(pid, row['id']) if row else None
            if opened is None:
                return out
        elif trig in ('le-add-post', 'le-add-title'):
            if trig == 'le-add-post':
                base = leader_terms.roster_row(int(pid), d) or leaders.status_row(int(pid)) or {}
                lv = {i: base.get(c, '') for i, c in enumerate(leader_terms.ORG_COLS, start=1) if base.get(c)}
                t = leader_terms.add_term(int(pid), leader_terms.POST, '', d, '', org_levels=lv,
                                          layer=max(lv) if lv else 0)
                msg = f'{d}부터 보직을 더했습니다 — 위에서 보직상세·보직명·조직을 고치세요.'
            else:
                t = leader_terms.add_term(int(pid), leader_terms.TITLE, leader_codes.RMASTER, d, '')
                msg = f'{d}부터 직책({leader_codes.RMASTER})을 더했습니다 — 다른 직책이면 위에서 고치세요.'
            opened, refresh = _term_by_id(pid, t['id']), True
        elif trig == 'lt-back':
            return [nu, nu, '', nu, [], [], '', _HIDE, _SHOW, None, None]
        elif term_id is not None and trig == 'lt-delete':
            leader_terms.delete_term(int(term_id))
            msg, refresh = '이력을 지웠습니다.', True
            if not leader_terms.terms_of(int(pid)):  # 기간이 하나도 없으면 지난 리더로 (다시 생기지 않게)
                leaders.remove_from_roster([int(pid)])
                msg = '이력을 지웠습니다 — 남은 기간이 없어 명단에서 뺐습니다.'
        elif term_id is not None and trig == 'lt-save':
            t = _term_by_id(pid, int(term_id))
            if t is None:
                raise ValueError('그 이력을 찾지 못했습니다 — 창을 다시 여세요.')
            new = {i['col']: str(v or '').strip() for i, v in zip(ids or [], values or [])}
            old = orig or _term_values(t)
            lv = {i: new.get(f'L{i}', '') for i in (1, 2, 3) if new.get(f'L{i}')}
            fields = {'title': new.get('title', ''), 'start': new.get('start', ''), 'end': new.get('end', ''),
                      'note': new.get('note', '')}
            if t['kind'] == leader_terms.POST:
                fields.update(org_levels=lv, org=lv[max(lv)] if lv else '', layer=max(lv) if lv else 0)
            if t['kind'] == leader_terms.TITLE and not fields['title']:
                raise ValueError('직책구분을 적으세요 (예: 3 또는 R.Master).')
            if any(str(new.get(k, '')) != str(old.get(k, '')) for k in new if k not in ('pk', 'pd')):
                leader_terms.update_term(t['id'], **fields)
            for k, col in (('pk', '보직구분'), ('pd', '보직상세')):
                if k in new and new[k] != str(old.get(k, '')):  # 보직명을 따로 고쳤으면 보직명은 그대로
                    leader_terms.set_post_code(t['id'], col, new[k],
                                               fill_title=new.get('title', '') == str(old.get('title', '')))
            msg, refresh, opened = '이력을 저장했습니다.', True, _term_by_id(pid, t['id'])
        else:
            return out
    except ValueError as e:
        err = str(e)
    posts, titles = _term_rows(pid, day)
    text = html.Span(err, className='text-danger') if err else html.Span(msg, className='text-success')
    if err:  # 열어 둔 칸은 그대로 — 고친 값을 잃지 않게
        return [posts, titles, '', nu, nu, nu, text, nu, nu, nu, nu]
    if opened is None:  # 지웠다 — 사람 칸으로
        return [posts, titles, text, (r or 0) + 1 if refresh else nu, [], [], '', _HIDE, _SHOW, None, None]
    head, body = _term_form(opened)
    return [posts, titles, '', (r or 0) + 1 if refresh else nu, head, body, text, _SHOW, _HIDE,
            opened['id'], _term_values(opened)]


@callback(Output('le-post-table', 'active_cell'), Output('le-title-table', 'active_cell'),
          Input('lt-back', 'n_clicks'), Input('lt-delete', 'n_clicks'), Input('le-key', 'data'),
          prevent_initial_call=True)
def clear_term_pick(*_):
    """돌아가기·지우기·다른 줄 열기 — 고른 이력 칸을 풀어 같은 줄을 다시 누를 수 있게."""
    return None, None


@callback(Output('le-modal', 'is_open', allow_duplicate=True), Output('le-error', 'children'),
          Output('le-error', 'is_open', allow_duplicate=True), Output('ld-saved', 'children', allow_duplicate=True),
          Output('ld-refresh', 'data', allow_duplicate=True),
          Input('le-save', 'n_clicks'), Input('le-cancel', 'n_clicks'),
          State({'type': 'le-f', 'col': ALL}, 'value'), State({'type': 'le-f', 'col': ALL}, 'id'),
          State('le-key', 'data'), State('le-orig', 'data'), State('ld-table', 'data'), State('ld-date', 'value'),
          State('ld-refresh', 'data'), prevent_initial_call=True)
def save_row_editor(_s, _c, values, ids, key, orig, rows, day, r):
    """위쪽 칸 저장 — 창을 열 때의 값과 다른 칸만 (아래 이력에서 고친 뒤 바뀐 명단 값을 옛 값으로 덮지 않게)."""
    nu = no_update
    if not (ctx.triggered and ctx.triggered[0]['value']):
        return (nu,) * 5
    if ctx.triggered_id == 'le-cancel':
        return False, '', False, nu, nu
    row = next((x for x in rows or [] if x['id'] == key), None)
    if row is None:
        return nu, '그 줄을 찾지 못했습니다 — 표를 다시 연 뒤 고치세요.', True, nu, nu
    changes = {}
    for i, v in zip(ids or [], values or []):
        c, v = i['col'], str(v or '').strip()
        if v != str((orig or {}).get(c, row.get(c)) or '').strip():
            changes[c] = v
    if not changes:
        return False, '', False, nu, nu
    by = auth.current_name()
    saved, errors = _save_cells(day, key, changes, by)
    if saved and _is_today(day):
        leader_versions.save_if_changed(by=by, note='화면에서 고침')
    if errors:
        return nu, ' / '.join(errors), True, _done_message(day, [f"{row.get('성명') or ''} {c}" for c in saved], []), \
            ((r or 0) + 1 if saved else nu)
    return False, '', False, _done_message(day, [f"{row.get('성명') or ''} {c}" for c in saved], []), (r or 0) + 1


@callback(Output('ld-delete', 'disabled'), Output('ld-up', 'disabled'), Output('ld-down', 'disabled'),
          Input('ld-table', 'selected_row_ids'))
def can_delete(ids):
    return (not ids,) * 3


@callback(Output('ld-table', 'data', allow_duplicate=True), Output('ld-table', 'selected_rows', allow_duplicate=True),
          Output('ld-table', 'selected_row_ids', allow_duplicate=True), Output('ld-saved', 'children', allow_duplicate=True),
          Output('ld-info-refresh', 'data', allow_duplicate=True), Output('ld-table', 'sort_by', allow_duplicate=True),
          Input('ld-up', 'n_clicks'), Input('ld-down', 'n_clicks'), Input('ld-order-reset', 'n_clicks'),
          State('ld-table', 'selected_row_ids'), State('ld-date', 'value'), State('ld-q', 'value'),
          State('ld-former', 'value'), State('ld-info-refresh', 'data'), prevent_initial_call=True)
def move_rows(_u, _d, _r, ids, day, q, former, n):
    """고른 줄을 한 칸 위/아래로 — 고른 채로 두어 여러 번 누를 수 있다. 순서는 기준일마다 저장 (다음에 저장한 기준일 전까지 이어짐)."""
    nu = no_update
    trig = ctx.triggered_id
    if not (ctx.triggered and ctx.triggered[0]['value']):
        return (nu,) * 6
    if trig == 'ld-order-reset':  # 머리글을 눌러 정렬해 둔 것도 풀어야 편제 순이 보인다
        leaders.reset_order(day)
        data, *_ = _render(q, former, day)
        return data, [], [], '이 기준일부터 명단 순서를 조직 편제 순으로 되돌렸습니다.', nu, []
    if not ids:
        return (nu,) * 6
    leaders.move(ids, trig == 'ld-up', day=day)  # 그 기준일부터의 순서로 저장
    data, *_ = _render(q, former, day)
    picked = {str(i) for i in ids}
    rows = [i for i, r in enumerate(data) if str(r['id']) in picked]
    return data, rows, ids, nu, nu, []


@callback(Output('ld-up-data', 'data'), Output('ld-up-preview', 'children'), Output('ld-up-actions', 'style'),
          Output('ld-msg', 'children', allow_duplicate=True), Output('ld-msg', 'is_open', allow_duplicate=True),
          Output('ld-msg', 'color', allow_duplicate=True), Output('ld-refresh', 'data', allow_duplicate=True),
          Output('ld-ver-upload', 'contents'),
          *change_review.outputs('ld-up-cells'),
          Input('ld-ver-upload', 'contents'), Input('ld-up-apply', 'n_clicks'), Input('ld-up-cancel', 'n_clicks'),
          Input('ld-date', 'value'), Input('ld-up-mail-go', 'n_clicks'),
          State('ld-ver-upload', 'filename'), State('ld-up-data', 'data'), State('ld-refresh', 'data'),
          State('ld-up-cells', 'data'), State('ld-up-cells', 'selected_row_ids'), State('ld-up-mail', 'value'),
          prevent_initial_call=True)
def upload_version(contents, _a, _c, day, _m, filename, data, r, cells, picked, att=None):
    """기준일 명단을 엑셀로 덮어쓰기 — 올리면 바뀌는 값을 하나하나 보여 주고(체크를 풀면 반영에서 뺌),
    '덮어쓰기'를 눌러야 바꾼다."""
    nu, hide = no_update, {'display': 'none'}
    clear = change_review.CLEAR
    trig = ctx.triggered_id
    if trig in ('ld-up-cancel', 'ld-date'):
        return (None, '', hide, nu, nu, nu, nu, None, *clear)
    if trig in ('ld-ver-upload', 'ld-up-mail-go'):
        from services import excel_import
        if trig == 'ld-up-mail-go':  # 받은 메일의 엑셀 첨부를 올린 파일처럼
            if not att:
                return (None, html.Div('불러올 메일 첨부를 고르세요.', className='text-danger'), hide,
                        nu, nu, nu, nu, nu, *clear)
            try:
                contents, filename = excel_import.attachment_upload(int(att))
            except excel_import.ImportError_ as e:
                return (None, html.Div(str(e), className='text-danger'), hide, nu, nu, nu, nu, nu, *clear)
        if not contents:
            return (nu,) * 13
        try:
            up = leader_versions.read_upload(excel_import.parse_upload(contents, filename or ''))
        except (excel_import.ImportError_, ValueError) as e:
            return (None, html.Div(str(e), className='text-danger'), hide, nu, nu, nu, nu, None, *clear)
        rows, _ = leader_versions.rows_for(day or date.today().isoformat())
        changes = leader_versions.cell_changes(rows, up['rows'], up['columns'])
        lines = [html.Div([html.B(f"{filename} — {len(up['rows'])}명"), f" (사람을 찾음 {up['matched']}명)"]),
                 html.Div('칸: ' + ', '.join(up['columns']))]
        if up['unmatched']:
            lines.append(html.Div('등록된 사람을 찾지 못한 줄 (그대로 넣지만 "상세" 화면은 없음): '
                                  + ', '.join(up['unmatched'][:15]) + (' …' if len(up['unmatched']) > 15 else ''),
                                  className='text-warning'))
        if up['ambiguous']:
            lines.append(html.Div('이름이 같은 사람이 여럿이라 고르지 못함 (사원번호를 넣으세요): ' + ', '.join(up['ambiguous']),
                                  className='text-warning'))
        lines.append(html.Div(f'아래 바뀌는 값 중 체크한 것만 {day} 기준 명단에 반영합니다 (엑셀에 없는 칸은 그대로, '
                              '다른 기준일과 사람 정보도 그대로).', className='text-muted'))
        return (up, lines, {}, nu, nu, nu, nu, None, *change_review.show(changes))
    if trig == 'ld-up-apply' and data:
        skip = change_review.skipped(cells, picked)
        try:
            v = leader_versions.replace_from_upload(day or date.today().isoformat(), data, by=auth.current_name(),
                                                    skip=skip)
        except ValueError as e:
            return (nu, html.Div(str(e), className='text-danger'), *(nu,) * 11)
        when = '오늘' if _is_today(day) else day
        msg = html.Div([html.Div(f"{when} 기준 명단에 엑셀을 반영했습니다 ({v['count']}명"
                                 + (f", 빼기로 한 값 {len(skip)}건은 그대로" if skip else '') + ').'),
                        *[html.Div(e, className='text-danger') for e in v['errors'][:15]]])
        return (None, '', hide, msg, True, 'warning' if v['errors'] else 'success', (r or 0) + 1, None, *clear)
    return (nu,) * 13


@callback(Output('ld-delete-confirm', 'displayed'), Output('ld-delete-confirm', 'message'),
          Input('ld-delete', 'n_clicks'), State('ld-table', 'selected_row_ids'), State('ld-table', 'data'),
          State('ld-date', 'value'), prevent_initial_call=True)
def ask_delete(n, ids, rows, day):
    if not n or not ids:
        return no_update, no_update
    names = [r['성명'] for r in rows or [] if r['id'] in set(ids)]
    shown = ', '.join(names[:10]) + (f' 외 {len(names) - 10}명' if len(names) > 10 else '')
    when = '오늘' if _is_today(day) else day
    return True, (f'{len(names)}명을 {when}부터 명단에서 뺄까요?\n{shown}\n\n'
                  '그날 걸친 보직·직책 기간을 전날로 끝냅니다. 그 전 명단과 사람·기록·경력·평가는 그대로이고, '
                  '"명단에 넣기"로 되돌릴 수 있습니다.')


@callback(Output('ld-msg', 'children', allow_duplicate=True), Output('ld-msg', 'is_open', allow_duplicate=True),
          Output('ld-msg', 'color', allow_duplicate=True), Output('ld-refresh', 'data', allow_duplicate=True),
          Output('ld-table', 'selected_row_ids'),
          Input('ld-delete-confirm', 'submit_n_clicks'), State('ld-table', 'selected_row_ids'),
          State('ld-date', 'value'), State('ld-refresh', 'data'), prevent_initial_call=True)
def delete(n, ids, day, r):
    if not n or not ids:
        return (no_update,) * 5
    names = leader_terms.leave([int(i) for i in ids], day)
    when = '오늘' if _is_today(day) else day
    msg = (f"{when}부터 {len(names)}명을 명단에서 뺐습니다 — 그날 걸친 보직·직책 기간을 전날로 끝냈습니다 "
           f"(그 전 명단·사람·기록은 그대로, '명단에 넣기'로 되돌림): " + ', '.join(names[:10])) if names else \
        '그날 걸친 기간이 없어 뺄 사람이 없습니다.'
    return msg, True, 'success' if names else 'warning', (r or 0) + 1, []


@callback(Output('ld-picked', 'children'), Input('ld-table', 'selected_row_ids'))
def picked(ids):
    n = len(ids or [])
    return f'{n}명 고름' if n else ''


@callback(Output('lx-modal', 'is_open'), Output('lx-head', 'children'), Output('lx-file', 'children'),
          Input('lx-open', 'n_clicks'), Input('lx-close', 'n_clicks'), Input('lx-mail', 'n_clicks'),
          State('ld-former', 'value'), State('ld-date', 'value'), prevent_initial_call=True)
def export_window(n_open, _c, _m, former, day):
    if ctx.triggered_id != 'lx-open' or not n_open:
        return False, no_update, no_update  # 닫기·메일(메일 창이 열림)
    live = _is_today(day)
    try:
        n = len(leaders.export_rows(day, bool(former) and live)[0])
    except ValueError as e:
        return True, str(e), ''
    when = '오늘 기준' if live else f'{day} 기준'
    head = f'{when} 전체 명단 {n}명 — 화면 순서' + (' · 지난 리더 포함' if former and live else '')
    return True, head, ['파일 이름: ', html.Code(leaders.export_filename(day or None))]


@callback(Output('ld-download', 'data'), Input('lx-download', 'n_clicks'),
          State('lx-cols', 'value'), State('lx-sheets', 'value'), State('ld-former', 'value'), State('ld-date', 'value'),
          prevent_initial_call=True)
def download(n, cols, sheets, former, day):
    if not n:
        return no_update
    return dcc.send_bytes(leaders.export_xlsx((cols or []) + (sheets or []), include_former=bool(former), day=day),
                          leaders.export_filename(day or None))


@callback(Output('mail-draft', 'data', allow_duplicate=True), Input('lx-mail', 'n_clicks'),
          State('lx-cols', 'value'), State('lx-sheets', 'value'), State('ld-former', 'value'), State('ld-date', 'value'),
          prevent_initial_call=True)
def mail(n, cols, sheets, former, day):
    if not n:
        return no_update
    return leaders.draft_mail((cols or []) + (sheets or []), include_former=bool(former), day=day)


_PLAN_OUT = [Output('lp-head', 'children')] + [
    o for k, _ in _PLAN_KINDS for o in (Output(f'lp-group-{k}', 'style'), Output(f'lp-title-{k}', 'children'),
                                        Output(f'lp-{k}', 'options'), Output(f'lp-{k}', 'value'))]


def _plan_view(plan: dict) -> list:
    items = plan['items']
    head = (f"리더급 {plan['total']}명 확인" + (f" (임원 {plan['execs']}명 포함 — 임원은 현황 칸만)" if plan['execs'] else '')
            + (f" · 제안 {len(items)}건" if items else ' · 바뀐 것이 없습니다.'))
    if plan['skipped_exec']:
        head += f" · 아직 임원 목록에 없는 임원 {len(plan['skipped_exec'])}명은 임원 불러오기에서"
    out = [head]
    for k, title in _PLAN_KINDS:
        opts = [{'label': i['label'], 'value': i['key']} for i in items if i['kind'] == k]
        out += [None if opts else {'display': 'none'}, f'{title} ({len(opts)})', opts, [o['value'] for o in opts]]
    return out


_CELLS_OUT = change_review.outputs('lp-cells')


@callback(Output('lp-modal', 'is_open'), Output('lp-plan', 'data'), Output('lp-apply', 'disabled'), *_PLAN_OUT,
          Output('ld-msg', 'children'), Output('ld-msg', 'is_open'), Output('ld-msg', 'color'),
          Output('ld-refresh', 'data', allow_duplicate=True), *_CELLS_OUT,
          Input('ld-sync', 'n_clicks'), Input('lp-cancel', 'n_clicks'), Input('lp-apply', 'n_clicks'),
          State('lp-plan', 'data'), *[State(f'lp-{k}', 'value') for k, _ in _PLAN_KINDS], State('ld-refresh', 'data'),
          State('lp-cells', 'selected_row_ids'), prevent_initial_call=True)
def sync(n_sync, _c, n_apply, plan, *chosen_and_r):
    """불러오기 → 제안 창(고르기 — 바뀐 정보는 값마다) → 선택 반영. 제안을 만들 때는 DB 를 바꾸지 않는다."""
    nu = no_update
    keep = (nu,) * len(_PLAN_OUT)
    cells_nu = (nu,) * len(_CELLS_OUT)
    trig = ctx.triggered_id
    *chosen, r, picked_cells = chosen_and_r
    if trig == 'lp-cancel':
        return (False, None, nu, *keep, nu, nu, nu, nu, *cells_nu)
    if trig == 'ld-sync' and n_sync:
        try:
            plan = leader_sync.plan_leaders()
        except leader_sync.SyncError as e:
            return (nu, nu, nu, *keep, str(e), True, 'danger', nu, *cells_nu)
        if not plan['items']:
            return (False, None, nu, *keep, _plan_view(plan)[0], True, 'secondary', (r or 0) + 1, *cells_nu)
        cells = [c for i in plan['items'] if i['kind'] == 'set' for c in i.get('cells') or []]
        return (True, {'n': len(plan['items'])}, False, *_plan_view(plan), nu, nu, nu, nu, *change_review.show(cells))
    if trig != 'lp-apply' or not n_apply or not plan:
        return (nu, nu, nu, *keep, nu, nu, nu, nu, *cells_nu)
    keys = [k for vals in chosen for k in (vals or [])] + list(picked_cells or [])
    try:
        res = leader_sync.apply_leaders(keys, by=auth.current_name())
    except leader_sync.SyncError as e:
        return (nu, nu, nu, *keep, str(e), True, 'danger', nu, *cells_nu)
    parts = []
    if res['added']:
        parts.append(f"새 리더 {len(res['added'])}명")
    if res['updated']:
        parts.append(f"정보 바뀜 {len(res['updated'])}명")
    if res['former']:
        parts.append(f"지난 리더로 {len(res['former'])}명")
    if 'extras' in keys:
        parts.append(f"경력 {res['career_added']}건 · 평가 {res['eval_changed']}건 · 리더십진단 {res['leadership_changed']}건")
    msg = ('반영했습니다 — ' + ' · '.join(parts)) if parts else '고른 제안이 없어 바꾸지 않았습니다.'
    if res.get('version'):
        msg += f" (현황이 바뀌어 {res['version']} 유효일 버전으로 남겼습니다)"
    return (False, None, True, *keep, msg, True, 'success' if parts else 'secondary', (r or 0) + 1, *cells_nu)


@callback(*[Output(f'lp-{k}', 'value', allow_duplicate=True) for k, _ in _PLAN_KINDS],
          Output('lp-cells', 'selected_row_ids', allow_duplicate=True), Output('lp-cells', 'selected_rows', allow_duplicate=True),
          Input('lp-all', 'n_clicks'), Input('lp-none', 'n_clicks'),
          *[State(f'lp-{k}', 'options') for k, _ in _PLAN_KINDS], State('lp-cells', 'data'), prevent_initial_call=True)
def select_all(_a, _n, *opts_and_cells):
    *opts, cells = opts_and_cells
    on = ctx.triggered_id == 'lp-all'
    return [[o['value'] for o in (x or [])] if on else [] for x in opts] + [
        [c['id'] for c in cells or []] if on else [], list(range(len(cells or []))) if on else []]


@callback(Output('ldn-modal', 'is_open'), Output('ldn-error', 'children'), Output('ldn-error', 'is_open'),
          Output('ld-refresh', 'data', allow_duplicate=True), Output('ldn-name', 'value'),
          Output('ldn-assignment', 'value'), Output('ldn-sid', 'value'), Output('ldn-org', 'value'),
          Input('ldn-open', 'n_clicks'), Input('ldn-cancel', 'n_clicks'), Input('ldn-save', 'n_clicks'),
          State('ldn-name', 'value'), State('ldn-assignment', 'value'), State('ldn-sid', 'value'),
          State('ldn-org', 'value'), State('ld-refresh', 'data'), prevent_initial_call=True)
def add(_o, _c, _s, name, assignment, sid, org, r):
    nu = no_update
    trig = ctx.triggered_id
    if trig == 'ldn-open':
        return True, '', False, nu, '', '', '', ''
    if trig == 'ldn-cancel':
        return False, '', False, nu, nu, nu, nu, nu
    try:
        leaders.add_leader(name or '', assignment or '', org or '', sid or '')
    except ValueError as e:
        return nu, str(e), True, nu, nu, nu, nu, nu
    return False, '', False, (r or 0) + 1, nu, nu, nu, nu


@callback(Output('lc-modal', 'is_open'), Output('lc-head', 'children'), Output('lc-base', 'value'),
          Output('lc-custom', 'options'), Output('lc-custom', 'value'), Output('lc-new', 'value'),
          Output('lc-error', 'children'), Output('lc-error', 'is_open'),
          Output('ld-refresh', 'data', allow_duplicate=True),
          Input('lc-open', 'n_clicks'), Input('lc-cancel', 'n_clicks'), Input('lc-save', 'n_clicks'),
          Input('lc-add', 'n_clicks'),
          State('ld-date', 'value'), State('lc-base', 'value'), State('lc-custom', 'options'),
          State('lc-custom', 'value'), State('lc-new', 'value'), State('ld-refresh', 'data'),
          prevent_initial_call=True)
def pick_columns(_o, _c, _s, _a, day, base, opts, custom, new, r):
    """칸 고르기 — 기준일마다 따로 (오늘은 오늘 기준 칸, 다른 날은 그날 버전의 칸)."""
    nu = no_update
    trig = ctx.triggered_id
    if not (ctx.triggered and ctx.triggered[0]['value']):
        return (nu,) * 9
    if trig == 'lc-open':
        cols = leader_versions.columns_for(day if not _is_today(day) else '')
        names = list(dict.fromkeys(leader_versions.known_columns() + leaders.custom_columns(cols)))
        when = '오늘 기준' if _is_today(day) else f'{day} 기준'
        own = not _is_today(day) and leader_versions.get(day) is not None
        head = f'{when} 표의 칸입니다. ' + ('바꾸면 이 기준일 확정본에만 적용됩니다.' if own else
                                         '바꾸면 모든 기준일 명단에 함께 적용됩니다 (확정본은 저장할 때의 칸 그대로).')
        return (True, head, [c for c in leaders.STATUS_COLUMNS if c in cols],
                [{'label': n, 'value': n} for n in names], [c for c in cols if c not in leaders.STATUS_COLUMNS],
                '', '', False, nu)
    if trig == 'lc-cancel':
        return (False,) + (nu,) * 8
    if trig == 'lc-add':
        name = (new or '').strip()
        if not name:
            return (nu,) * 6 + ('추가할 칸 이름을 적으세요.', True, nu)
        if name in leaders.STATUS_COLUMNS:
            return (nu, nu, sorted(set(base or []) | {name}, key=leaders.STATUS_COLUMNS.index), nu, nu, '',
                    f'{name} 은(는) 기본 칸이라 체크했습니다.', True, nu)
        opts = list(opts or [])
        if name not in [o['value'] for o in opts]:
            opts.append({'label': name, 'value': name})
        return (nu, nu, nu, opts, list(dict.fromkeys((custom or []) + [name])), '', '', False, nu)
    cols = [c for c in leaders.STATUS_COLUMNS if c in (base or [])] + [o['value'] for o in opts or []
                                                                        if o['value'] in (custom or [])]
    if '성명' not in cols:
        return (nu,) * 6 + ('성명 칸은 늘 보입니다 — 체크해 두세요.', True, nu)
    leader_versions.set_columns(day if not _is_today(day) else '', cols, by=auth.current_name())
    if _is_today(day):  # 오늘 버전도 같은 칸으로
        leader_versions.save_if_changed(by=auth.current_name(), note='칸 바꿈')
    return (False, nu, nu, nu, nu, nu, '', False, (r or 0) + 1)


change_review.register('ld-up-cells')
change_review.register('lp-cells')


@callback(Output('lc-ren-col', 'options'), Output('lc-base', 'options'), Input('lc-modal', 'is_open'),
          Input('ld-refresh', 'data'))
def rename_choices(is_open, _):
    """이름을 바꿀 수 있는 칸 — 기본 칸(보이는 이름)과 지금까지 더한 칸."""
    if not is_open:
        return no_update, no_update
    def lab(c):
        name = leaders.label(c)
        return name if name == c else f'{name} (원래 {c})'
    opts = [{'label': lab(c), 'value': c} for c in leaders.STATUS_COLUMNS] + \
        [{'label': f'{c} (더한 칸)', 'value': c} for c in leader_versions.known_columns()]
    return opts, [{'label': lab(c), 'value': c} for c in leaders.STATUS_COLUMNS]


@callback(Output('lc-error', 'children', allow_duplicate=True), Output('lc-error', 'is_open', allow_duplicate=True),
          Output('ld-refresh', 'data', allow_duplicate=True), Output('lc-ren-new', 'value'),
          Output('lc-error', 'color'),
          Output('lc-custom', 'options', allow_duplicate=True), Output('lc-custom', 'value', allow_duplicate=True),
          Input('lc-ren-go', 'n_clicks'), State('lc-ren-col', 'value'), State('lc-ren-new', 'value'),
          State('lc-custom', 'options'), State('lc-custom', 'value'), State('ld-refresh', 'data'),
          prevent_initial_call=True)
def rename(n, col, new, opts, picked, r):
    """칸 이름 바꾸기 — 바로 저장한다 (칸 고르기 '적용'과 따로)."""
    nu = no_update
    if not n:
        return (nu,) * 7
    try:
        key = leaders.rename_column(col or '', new or '')
    except ValueError as e:
        return str(e), True, nu, nu, 'warning', nu, nu
    except Exception as e:  # noqa: BLE001 — 멈춘 것처럼 보이지 않게 까닭을 보여 준다
        logging.getLogger(__name__).exception('칸 이름 바꾸기 실패 %s → %s', col, new)
        return f'칸 이름을 바꾸지 못했습니다: {type(e).__name__}: {str(e)[:200]}', True, nu, nu, 'danger', nu, nu
    if col in leaders.STATUS_COLUMNS:
        return f"'{col}' 칸을 '{leaders.label(col)}'(으)로 보이게 했습니다.", True, (r or 0) + 1, '', 'success', nu, nu
    opts = [{'label': key if o['value'] == col else o['label'], 'value': key if o['value'] == col else o['value']}
            for o in opts or []]
    picked = [key if v == col else v for v in picked or []]
    return f"'{col}' 칸 이름을 '{key}'(으)로 바꿨습니다 (값도 옮김).", True, (r or 0) + 1, '', 'success', opts, picked


# ── 명단에 넣기 — 이 앱의 사람과 People in SAIT 임직원 전체에서 찾기 ─────────────────────

def _resolve_picks(values, today: bool) -> tuple[list[int], list[str]]:
    """고른 값 → (사람 id, 안내). 's:<사번>' 은 People in SAIT 에서 고른 사람 — 없으면 리더로 새로 넣는다
    (오늘이 아닌 기준일에만 넣을 때는 오늘 명단에는 넣지 않음)."""
    ids, notes = [], []
    for v in values or []:
        if isinstance(v, str) and v.startswith('s:'):
            sid = v[2:]
            found = next((x for x in leader_sync.search_people(sid, limit=50) if x['sid'] == sid), None)
            name = (found or {}).get('name') or sid
            pid, what = leaders.person_for_sait(sid, name, (found or {}).get('position', ''),
                                                (found or {}).get('department', ''), on_roster=today)
            ids.append(pid)
            if what == '새로 넣음':
                notes.append(f'{name} — People in SAIT 에서 새로 넣음')
        else:
            ids.append(int(v))
    return ids, notes


@callback(Output('ld-add-person', 'options', allow_duplicate=True), Input('ld-add-person', 'search_value'),
          State('ld-add-person', 'options'), State('ld-add-person', 'value'), prevent_initial_call=True)
def search_people(q, opts, picked):
    """글자를 치면 이 앱의 사람(리더·지난 리더·임원)과 People in SAIT 임직원 전체에서 찾는다 (이름·사번·Knox ID).
    이미 고른 사람은 목록에 남긴다."""
    q = (q or '').strip()
    if not q:
        return no_update
    keep = [o for o in opts or [] if o['value'] in (picked or [])]
    local = [c for c in leaders.people_choices() if q.lower() in c['label'].lower()]
    have_sids = {c['label'].rsplit(' · ', 1)[-1] for c in leaders.people_choices()}
    out = keep + [{'label': c['label'], 'value': c['id']} for c in local]
    for x in leader_sync.search_people(q):
        if x['sid'] in have_sids:
            continue
        tail = '' if x['current'] else ' (지난 기록)'
        out.append({'label': f"{x['name']} {x['position']} · {x['department']} · SAIT 임직원 · {x['sid']}{tail}"
                            .replace('  ', ' '), 'value': f"s:{x['sid']}"})
    seen, uniq = set(), []
    for o in out:
        if o['value'] not in seen:
            seen.add(o['value'])
            uniq.append(o)
    return uniq[:60]
