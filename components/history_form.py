"""이력 입력 폼 — 업무 상세와 홈의 "빠른 기록"에서 같이 쓴다."""
import base64

import dash_bootstrap_components as dbc
from dash import Input, Output, State, callback, dcc, html, no_update

from components import drafts
from services import confluence, db, enrich, llm, store

# 유형별 기록 양식 — 빈 칸에서 '양식' 버튼을 누르면 채워진다. 나중에 검색·회고할 때 필요한 것
# (누가/무엇을/왜/다음에 할 일)이 빠지지 않게 하는 용도이고, 받아 적은 원문을 붙여넣을 때는 쓰지 않아도 된다.
TEMPLATES = {
    '피드백': '누가(이름/직책):\n받은 피드백:\n- \n요청 사항(기한):\n- \n내 대응/생각:\n',
    '동향': ('대상 임원:\n출처(누구에게·어떤 자리에서 / 직접 확인·전언·추정):\n동향 내용(관심사·발언·움직임):\n- \n'
           '시사점·우리 쪽 대응:\n'),
    '회의': '회의명/참석:\n논의:\n- \n결정:\n- \n후속 조치(담당·기한):\n- \n',
    '결정': '결정 내용:\n배경/이유:\n검토했지만 택하지 않은 안:\n결정자:\n영향·후속 조치:\n',
    '진행': '한 일:\n- \n다음 할 일:\n- \n막힌 점/도움 필요:\n',
    '이슈': '현상:\n원인(추정):\n영향:\n대응·담당:\n',
    '요청': '요청자:\n요청 내용:\n기한:\n',
    '보고': '보고 대상:\n보고 내용:\n받은 의견·지시:\n',
    '메모': '',
}

TIPS = [
    '한 건 = 한 사건: 회의 1번, 피드백 1건, 결정 1건씩 따로 남기면 나중에 찾기 쉽다.',
    '받아 적은 원문은 다듬지 말고 그대로 — 요약·키워드는 AI가 붙인다.',
    '일시는 "일이 있었던 때"로 (나중에 몰아서 적어도 날짜순으로 정렬된다).',
    '사람 이름·조직·문서명은 원문에 그대로 — 검색 키워드가 된다.',
    '"결정"은 이유와 버린 대안까지 — 몇 달 뒤 "왜 이렇게 했지?"에 답해준다.',
    '임원 동향은 업무 없이 임원만 골라 남겨도 된다. 출처와 확인 정도(직접 들음/전언/추정)를 꼭 적는다.',
    '임원 이름·별칭이 원문에 나오면 그 임원에게 자동으로 연결된다 (임원 화면에서 별칭 등록).',
    '근거 자료(메일·컨플·공유폴더 경로)는 아래 "관련 자료"에 붙인다. 원문 속 링크는 자동으로 붙는다.',
]


def _opts(values):
    return [{'label': v, 'value': v} for v in values]


def task_options(exclude: int | None = None) -> list[dict]:
    """이력을 걸 업무 고르기 — 진행 중인 업무 먼저, 완료된 업무는 뒤에."""
    tasks = sorted(store.list_tasks(), key=lambda t: (t['status'] == '완료', -t['id']))
    return [{'label': f"#{t['id']} {t['title']}" + (' (완료)' if t['status'] == '완료' else ''), 'value': t['id']}
            for t in tasks if t['id'] != exclude]


def people_options() -> list[dict]:
    """임원과 리더(services/leaders.py) — 리더는 '· 리더 직책' 표시."""
    def label(p):
        if p['role'] == 'leader':
            return f"{p['name']} · 리더 {p['assignment']}".strip() + (f" · {p['org']}" if p['org'] else '')
        return f"{p['name']} {p['position']}".strip() + (f" · {p['org']}" if p['org'] else '')
    return [{'label': label(p), 'value': p['id']}
            for p in sorted(store.list_people(role='all'), key=lambda p: (p['role'] == 'leader', p['name']))]


def history_form(prefix: str = 'h', compact: bool = False, people_value: list[int] | None = None,
                 default_type: str = '메모', draft_context: str | None = None, *, body_first=False, connections=()):
    """공통 기록 폼. body_first면 본문부터 보여 주고 부가 항목은 접으며 저장은 모달 하단에서 한다."""
    ai_on = llm.is_configured()
    widths = {'type': dict(xs=5), 'when': dict(xs=7), 'file': dict(xs=12)} if compact else \
        {'type': dict(xs=6, md=3), 'when': dict(xs=6, md=4), 'file': dict(xs=12, md=5)}
    type_when = dbc.Row([
        dbc.Col([dbc.Label('유형', className='small'),
                 dbc.Select(id=f'{prefix}-type', value=default_type, options=_opts(store.ENTRY_TYPES))], **widths['type']),
        dbc.Col([dbc.Label('기록 일시', className='small'),
                 dbc.Input(id=f'{prefix}-when', type='datetime-local')], **widths['when']),
        dbc.Col([dbc.Label('텍스트 가져오기', className='small'),
                 dcc.Upload(dbc.Button([html.I(className='bi bi-file-earmark-text me-1'), '텍스트 파일'],
                            color='secondary', outline=True, size='sm'), id=f'{prefix}-file',
                            accept='.txt,.md,.csv,.log')], **widths['file']),
    ], className='g-2 mb-3')
    people = dcc.Dropdown(id=f'{prefix}-people', multi=True, options=people_options(), value=people_value or [],
                         placeholder='관련 임원·리더 (원문에 이름·별칭이 있으면 자동 연결)', className='mb-2')
    content = dbc.Textarea(id=f'{prefix}-content', rows=8 if body_first else 6, className='mb-2 record-content',
                          placeholder='회의 메모, 피드백, 받아 적은 내용을 그대로 붙여넣으세요.')
    tools = html.Div([
        dbc.Button([html.I(className='bi bi-layout-text-sidebar me-1'), '양식'], id=f'{prefix}-tpl',
                   color='link', size='sm', className='p-0 me-3', title='빈 칸일 때 선택한 유형의 기록 양식을 넣습니다'),
        dbc.Button([html.I(className='bi bi-lightbulb me-1'), '기록 요령'], id=f'{prefix}-tips-btn',
                   color='link', size='sm', className='p-0'),
        dbc.Popover(dbc.PopoverBody(html.Ul([html.Li(t) for t in TIPS], className='small mb-0 ps-3')),
                    target=f'{prefix}-tips-btn', trigger='legacy', placement='bottom'),
    ], className='mb-3')
    links = dbc.Textarea(id=f'{prefix}-links', rows=2, className='mb-2 small',
                         placeholder='관련 자료 링크 — 한 줄에 하나. 원문 속 링크는 자동으로 붙습니다.')
    attachments = html.Div([
        dcc.Upload(dbc.Button([html.I(className='bi bi-paperclip me-1'), '파일 첨부'], color='secondary',
                              outline=True, size='sm'), id=f'{prefix}-attach', multiple=True, max_size=50*1024*1024),
        html.Span(id=f'{prefix}-attach-names', className='small text-muted ms-2'),
    ], className='d-flex align-items-center mb-3')
    ai = dbc.Switch(id=f'{prefix}-ai', value=ai_on, disabled=not ai_on, className='me-3 mb-0',
                    label='AI 요약·키워드 생성' if ai_on else 'AI 요약·키워드 (서버 설정 필요)')
    note = html.Span('일시를 비우면 지금 시각', className='small text-muted me-auto')
    draft = drafts.widget(prefix, draft_context or prefix,
        hint='본문·선택 항목은 5초마다, 창을 닫을 때도 저장됩니다. 첨부파일은 다시 선택해 주세요.' if body_first else None)
    if body_first:
        return [
            dbc.Label('기록 내용', html_for=f'{prefix}-content', className='fw-semibold'), content, tools,
            html.Details([html.Summary('연결 대상 변경', className='composer-toggle'),
                          html.Div([*connections, dbc.Label('관련 임원·리더'), people], className='pt-3')],
                         id=f'{prefix}-connections', className='compose-options mb-2'),
            html.Details([html.Summary('추가 설정 · 유형, 일시, 링크, 첨부', className='composer-toggle'),
                          html.Div([type_when, dbc.Label('관련 자료 링크'), links, attachments,
                                    html.Div([ai, note], className='d-flex align-items-center flex-wrap gap-2')],
                                   className='pt-3')], id=f'{prefix}-options', className='compose-options'), draft,
        ]
    return [type_when, people, content, tools, links, attachments,
            html.Div([ai, note, dbc.Button('이력 추가', id=f'{prefix}-add', color='primary', size='sm')],
                     className='d-flex align-items-center flex-wrap'),
            dbc.Alert(id=f'{prefix}-error', color='danger', is_open=False, className='mt-2 mb-0 py-2'), draft]


def decode_text_upload(contents: str) -> str:
    raw = base64.b64decode(contents.split(',', 1)[1])
    for enc in ('utf-8-sig', 'cp949'):  # 윈도우 메모장 파일(cp949)도 받는다
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', errors='replace')


def parse_uploads(contents, names) -> list[tuple[str, bytes]]:
    """dcc.Upload(multiple=True) 값 → [(파일명, 바이트)]"""
    if not contents:
        return []
    if isinstance(contents, str):
        contents, names = [contents], [names]
    return [(n or 'file', base64.b64decode(c.split(',', 1)[1])) for c, n in zip(contents, names or [])]


def save_history(task_id: int | None, etype: str, content: str, when, use_ai: bool, links_text: str,
                 attach_contents, attach_names, author: str, person_ids: list[int] | None = None,
                 also_task_ids: list[int] | None = None, ref_ids: list[int] | None = None) -> dict:
    """이력 저장 + 임원 연결(선택 + 원문에서 자동 인식) + 관련 자료(입력한 링크·원문 속 링크·첨부 파일)
    연결 + AI 정리 요청. 업무 상세·홈 빠른 기록·임원 화면이 같이 쓴다. 실패하면 ValueError.
    also_task_ids: 이 기록이 함께 걸친 다른 업무들 (task_id 가 없으면 첫 업무가 이력의 업무).
    ref_ids: 이 기록이 다룬 참고자료 (참고자료 탭에서 쓸 때)."""
    files = parse_uploads(attach_contents, attach_names)
    links = store.parse_links(links_text or '')
    people = sorted(set(person_ids or []) | set(store.detect_people(content or '')))
    with db.transaction() as s:
        h = store.add_history(task_id, content, etype, author, when or None, person_ids=people,
                              also_task_ids=also_task_ids, ref_ids=ref_ids, session=s)
        task_id = h['task_id']
        known = {l['url'] for l in links}
        links += [{'title': u, 'url': u} for u in store.urls_in_text(content) if u not in known]
        store.attach_links(task_id, h['id'], links, author=author, session=s)
        for name, data in files:
            store.add_reference(task_id, 'file', title=name, file_name=name, file_bytes=data, author=author,
                                history_id=h['id'], session=s)
    confluence.read_new_references_later()  # 붙인 링크 중 컨플루언스 페이지는 내용을 읽어 둔다
    if use_ai:
        enrich.submit(h['id'])
    return store.get_history(h['id'])


def register_form_callbacks(prefix: str, template: bool = True):
    """양식 넣기·첨부 파일 이름 표시 콜백 (폼을 쓰는 화면마다 한 번 등록)."""
    if template:
        _register_template(prefix)

    @callback(Output(f'{prefix}-attach-names', 'children'), Input(f'{prefix}-attach', 'filename'))
    def _names(names):
        if not names:
            return ''
        names = [names] if isinstance(names, str) else names
        return '첨부: ' + ', '.join(names)


def _register_template(prefix: str):
    @callback(Output(f'{prefix}-content', 'value', allow_duplicate=True), Input(f'{prefix}-tpl', 'n_clicks'),
              State(f'{prefix}-type', 'value'), State(f'{prefix}-content', 'value'), prevent_initial_call=True)
    def _template(n, etype, content):
        if not n or (content or '').strip():  # 이미 쓴 내용(붙여넣은 원문)은 덮어쓰지 않는다
            return no_update
        return TEMPLATES.get(etype, '') or no_update
