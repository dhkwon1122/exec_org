"""이력 검색 — 원문·AI 요약·키워드·업무명을 한 번에 찾는다. 메일 첨부 문서(파일 이름·요약·태그·본문)도 함께.
직접 일치·의미·연결 검색 결과는 찾은 이유를 붙여 하나의 기록 목록에서 보여 준다.

검색어를 공백으로 여러 개 넣으면 모두 포함된 이력만(AND), "따옴표"로 묶으면 한 덩어리로 찾는다.
키워드 칩(#키워드)을 누르면 /search?q=키워드 로 바로 검색된다.
"""
from urllib.parse import urlencode

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, callback, ctx, dcc, html

from components import ai_answer, doc_ui, search_index_status, ui
from components.history_form import people_options
from services import (
    doc_summary,
    embed,
    glossary,
    graph,
    grounded_answers,
    llm,
    mailbox,
    store,
)

dash.register_page(__name__, path='/search', name='이력 검색', title='업무 기록 · 이력 검색')


def layout(q: str = '', person: str = '', **_):
    return html.Div([
        ui.find_tabs('/search'),
        ui.page_head('이력 검색'),
        dbc.Row([
            dbc.Col([
                dbc.InputGroup([
                    dbc.InputGroupText(html.I(className='bi bi-search')),
                    dbc.Input(id='s-q', value=q or '', type='search', debounce=True, autoFocus=True,
                              placeholder='검색어 (여러 단어는 모두 포함, "따옴표"는 구절 검색) 또는 질문'),
                    dbc.Button('AI 답변', id='s-ask', color='primary'),
                ], className='mb-1'),
                dbc.Checkbox(id='s-ai-auto', value=True, className='small mb-2',
                             label='검색하면 찾은 기록·메일·문서로 AI 답변도 만들기',
                             style={} if llm.is_configured() else {'display': 'none'}),
                html.Details([html.Summary('상세 검색 조건', className='composer-toggle'), dbc.Row([
                    dbc.Col(dcc.Dropdown(id='s-types', multi=True, placeholder='기록 유형 (전체)',
                                         options=store.ENTRY_TYPES + store.AUTO_ENTRY_TYPES), md=2),
                    dbc.Col(dcc.Dropdown(id='s-person', placeholder='기록 대상 임원·리더', options=people_options(),
                                         value=int(person) if str(person).isdigit() else None), md=2),
                    dbc.Col(dcc.Dropdown(id='s-author', placeholder='기록 작성자', options=store.history_authors()), md=2),
                    dbc.Col(dbc.InputGroup([dbc.InputGroupText('부터'), dbc.Input(id='s-from', type='date')],
                                           size='sm'), md=2),
                    dbc.Col(dbc.InputGroup([dbc.InputGroupText('까지'), dbc.Input(id='s-to', type='date')],
                                           size='sm'), md=2),
                    dbc.Col([dbc.Checkbox(id='s-auto', label='자동 기록 포함', value=False, className='me-3'),
                             html.Span(dbc.Checkbox(id='s-graph-on', label='연결로 넓히기', value=True, className='me-3'),
                                       title='찾은 기록에 걸린 업무·사람·키워드를 따라가 관련 기록도 함께 찾기'),
                             html.Span(dbc.Checkbox(id='s-sem', label='의미 검색', value=True),
                                       title='글자가 같지 않아도 뜻이 가까운 이력·문서를 함께 찾기',
                                       style={} if embed.is_configured() else {'display': 'none'}),
                             ],
                            md=2, className='d-flex align-items-center flex-wrap'),
                ], className='g-2 mt-1 mb-3')], open=bool(person), className='mb-3'),
                dbc.Button('검색 조건 초기화', id='s-reset', color='link', size='sm', className='mb-2 p-0'),
                dcc.Loading(html.Div(id='s-answer'), delay_show=300),
                html.Div(id='s-count', className='small text-muted mb-2'),
                html.Div(id='s-results'),
                ui.pager('s-page'),
                html.Div(id='s-similar'),
                html.Div(id='s-graph'),
            ], lg=9),
            dbc.Col([
                search_index_status.layout('search'),
                html.Div(id='s-graph-side'),
                ui.detail_section('자주 나온 키워드', html.Div([
                    dcc.Link(f'#{k} {n}', href=ui.search_href(k),
                             className='badge rounded-pill text-bg-light border text-decoration-none me-1 mb-1')
                    for k, n in store.keyword_stats(40)
                ] or html.Div('아직 키워드가 없습니다.', className='small text-muted'))),
                ui.detail_section('문서 태그', html.Div([
                    dcc.Link(f'#{k} {n}', href=ui.search_href(k),
                             className='badge rounded-pill text-bg-light border text-decoration-none me-1 mb-1')
                    for k, n in doc_summary.known_tags(30)
                ] or html.Div('아직 요약한 첨부 문서가 없습니다.', className='small text-muted'))),
            ], lg=3, className='context-rail'),
        ]),
    ])


_FILTERS = [Input('s-q', 'value'), Input('s-types', 'value'), Input('s-person', 'value'), Input('s-author', 'value'),
            Input('s-from', 'value'), Input('s-to', 'value'), Input('s-auto', 'value'), Input('s-sem', 'value'),
            Input('s-graph-on', 'value')]


def _open_source(e):
    return html.A('원본 열기', href=e['href'], target='_blank', rel='noopener noreferrer',
                  className='small me-3') if e.get('href') else None


@callback(Output('s-answer', 'children'), Input('s-ask', 'n_clicks'), Input('s-q', 'value'),
          State('s-person', 'value'), State('s-from', 'value'), State('s-to', 'value'), State('s-sem', 'value'),
          State('s-ai-auto', 'value'), prevent_initial_call=True,
          running=[(Output('s-ask', 'disabled'), True, False)])
def ask(_click, q, person_id, date_from, date_to, semantic, auto):
    """검색어를 입력(Enter)하면 찾은 기록·메일·문서를 근거로 AI 가 답한다 (자료 탐색과 같은 근거 검증).
    자동을 끄면 'AI 답변' 버튼으로만."""
    automatic = ctx.triggered_id == 's-q' and auto and (q or '').strip() and llm.is_configured()
    if ctx.triggered_id != 's-ask' and not automatic:
        return None
    try:
        answer = grounded_answers.answer(q or '', 'all', date_from=date_from or '', date_to=date_to or '',
                                         person_id=person_id, semantic=semantic is not False)
    except (ValueError, llm.LLMError) as error:
        return dbc.Alert(str(error), color='light', className='small')
    return ai_answer.render(answer, _open_source)


@callback(Output('s-page', 'active_page'), *_FILTERS, prevent_initial_call=True)
def first_page(*_):
    """조건이 바뀌면 첫 쪽부터."""
    return 1


ui.scroll_to_top_on_page('s-page', 's-count')


@callback(Output('s-results', 'children'), Output('s-count', 'children'), Output('s-page', 'max_value'),
          Output('s-page', 'style'), Output('s-similar', 'children'), Output('s-graph', 'children'),
          Output('s-graph-side', 'children'),
          *[State(i.component_id, i.component_property) for i in _FILTERS], Input('s-page', 'active_page'),
          Input('history-changed', 'data'))
def search(q, types, person_id, author, date_from, date_to, include_auto, semantic=True, graph_on=True, page=1,
           _changed=None):
    """조건이 바뀌면 first_page 가 쪽을 1로 돌려 여기로 온다 (첫 화면은 쪽의 처음 값으로). 한 쪽에 30건."""
    terms = store.search_terms(q or '')
    groups = [glossary.expand(t) for t in terms]  # 용어집의 같은 말
    extra = [w for g in groups for w in g[1:]]
    filters = dict(entry_types=types or None, author=author or '', person_id=person_id,
                   date_from=date_from or '', date_to=date_to or '', include_auto=bool(include_auto))
    rows = store.search_history(q or '', **filters)
    docs = doc_summary.search(q or '', limit=20, date_from=date_from or '', date_to=date_to or '') if terms else []
    # 받은 메일 — 업무에 연결하지 않았거나 처리 완료한 메일도 (제목·보낸 사람·본문)
    mails = mailbox.list_mails(query=q or '', limit=MAIL_LIMIT + 1, date_from=date_from or '',
                               date_to=date_to or '') if terms else []
    similar, sim_docs, sim_refs, sem_note = [], [], [], None
    used_sem = bool(terms and semantic and embed.is_configured())
    if used_sem:
        try:
            sem_q = f"{q} ({', '.join(extra)})" if extra else q  # 같은 말도 함께 넣어 뜻을 찾는다
            similar, sim_docs, sim_refs = _semantic(sem_q, filters, {h['id'] for h in rows}, docs)
            # 뜻이 비슷한 받은 메일 — 글자로 찾은 메일 뒤에
            mails = mails + mailbox.similar_mails(
                sem_q, exclude={m['id'] for m in mails}, limit=5, date_from=date_from or '', date_to=date_to or '')
        except embed.EmbedError as e:
            sem_note = dbc.Alert(f'의미 검색을 하지 못했습니다 — {e}', color='warning', className='small py-1 px-2')
    if not rows and not docs and not similar and not sim_docs and not sim_refs:
        if mails:  # 기록은 없고 메일만 찾았을 때
            return ([sem_note, _mails_card(mails, terms + extra)], _mail_label(mails),
                    *ui.pager_state(0), None, None, None)
        return [sem_note, dbc.Alert('조건에 맞는 이력이 없습니다.', color='light')], '', *ui.pager_state(0), None, None, None
    terms = terms + extra
    g = None
    if graph_on and terms and (rows or similar):
        g = graph.expand(graph.seed_weights([h['id'] for h in rows], [(h['id'], h['score']) for h in similar]),
                         terms=terms, filters=filters)
    combined = merge_results(rows, similar, g['related'] if g else [])
    shown, page = ui.page_of(combined, page)
    direct_ids = {h['id'] for h in rows}
    semantic_added = sum(h['id'] not in direct_ids for h in similar)
    label = f"기록 {len(combined)}건 · 직접 일치 {len(rows)} · 의미 {semantic_added} · 연결 {len(g['related']) if g else 0}"
    if len(rows) >= 200:
        label += ' (직접 일치 최대 200건)'
    label += ui.page_note(len(combined), page)
    if docs or sim_docs or sim_refs:
        label += f' · 문서·자료 {len(docs) + len(sim_docs) + len(sim_refs)}건'
    if mails:
        label += ' · ' + _mail_label(mails)
    if extra:
        label += f" · 용어집의 같은 말: {', '.join(extra)}"
    cards = dbc.ListGroup([html.Div([
        html.Div([ui.score_badge(h['similarity']) if h.get('similarity') is not None else None]
                 + [dbc.Badge(reason, color='light', text_color='dark', className='border me-1')
                    for reason in h['match_reasons']], className='small mb-1'),
        ui.history_card(h, terms=terms, show_task=True, actions=False),
        _matched_passage(h),
    ], className='mb-2') for h in shown])
    return ([sem_note, _mails_card(mails, terms) if mails and page == 1 else None, _docs_card(docs) if docs else None,
             cards], label, *ui.pager_state(len(combined)),
            _similar_section([], sim_docs, sim_refs), None, _graph_side(g))


def merge_results(direct, semantic, related):
    """키워드·의미 순위를 RRF 로 결합. 연결 결과는 약하게 반영하고 근거를 함께 보존한다."""
    found = {}
    ranking = {}
    for rows, kind, weight in ((direct, '검색 조건 일치', 1), (semantic, '뜻이 비슷함', 1),
                                (related, '연결된 기록', 0.2)):
        for rank, row in enumerate(rows, 1):
            item = found.setdefault(row['id'], {**row, 'match_reasons': []})
            ranking[row['id']] = ranking.get(row['id'], 0) + weight / (20 + rank)
            reasons = [kind] + (row.get('why', [])[:3] if kind == '연결된 기록' else [])
            item['match_reasons'] += [reason for reason in reasons if reason not in item['match_reasons']]
            if kind == '뜻이 비슷함' and row.get('score') is not None:
                item['similarity'] = row['score']  # 의미 검색 유사도 — 직접 일치로 먼저 들어온 기록에도 표시
            if row.get('matched_passage'):
                item['matched_passage'] = row['matched_passage']
    return sorted(found.values(), key=lambda item: -ranking[item['id']])


def _graph_side(g: dict | None):
    """오른쪽 — 찾은 기록들이 많이 가리키는 업무·사람·키워드·자료 (누르면 그쪽으로)."""
    if not g or not (g['tasks'] or g['people'] or g['keywords'] or g['refs']):
        return None

    def block(title, items):
        return [html.Div(title, className='small fw-semibold text-muted mt-2 mb-1'), html.Div(items)] if items else []
    hits = lambda n: html.Span(f' {n}', className='text-muted', title=f'찾은 기록 {n}건에 걸림')  # noqa: E731
    tasks = [html.Div([ui.task_link({'id': t['id'], 'title': t['title']}), hits(t['hits']) if t['hits'] else None],
                      className='small text-truncate') for t in g['tasks']]
    people = [html.Div([dcc.Link(p['name'], href=f"/people/{p['id']}"),
                        html.Span(f" {p['assignment'] or p['position']}", className='text-muted'), hits(p['hits'])],
                       className='small') for p in g['people']]
    kws = [dcc.Link(f"#{k['keyword']}", href=ui.search_href(k['keyword']),
                    className='badge rounded-pill text-bg-light border text-decoration-none me-1 mb-1')
           for k in g['keywords']]
    refs = [html.Div([html.I(className=f"bi {ui.REF_ICON.get(r['kind'], 'bi-paperclip')} me-1"),
                      dcc.Link(r['title'] or '(제목 없음)', href=f"/task/{r['task_id']}") if r['task_id']
                      else html.Span(r['title'])], className='small text-truncate') for r in g['refs']]
    return dbc.Card(dbc.CardBody([
        html.Div([html.I(className='bi bi-diagram-3 me-1'), '연결로 본 검색 결과'], className='fw-semibold small'),
        html.Div('찾은 기록들이 많이 걸린 순', className='small text-muted'),
        *block('업무', tasks), *block('사람', people), *block('함께 나온 키워드', kws), *block('자료', refs),
    ]), className='mb-3')


def _semantic(q: str, filters: dict, shown: set[int], docs: list[dict]):
    """뜻이 가까운 기록·첨부·참고자료. 기록은 키워드 중복도 남겨 두 검색 순위를 결합한다."""
    hits = embed.search(q, kinds=('history', 'mail', 'ref'), limit=30, filters=filters, with_passages=True)
    score = {(h['kind'], h['id']): h['score'] for h in hits}
    hist_ids = [h['id'] for h in hits if h['kind'] == 'history']
    similar = store.search_history('', ids=hist_ids, **filters) if hist_ids else []
    matches = {(h['kind'], h['id']): h for h in hits}
    similar = sorted(({**h, 'score': score[('history', h['id'])],
                       'matched_passage': matches[('history', h['id'])].get('passage', '')}
                      for h in similar), key=lambda h: -h['score'])
    keys = {d['doc_key'] for d in docs}
    sim_docs = [{**d, 'score': score[('mail', d['id'])],
                 'matched_passage': matches[('mail', d['id'])].get('passage', '')}
                for d in doc_summary.attachments([h['id'] for h in hits if h['kind'] == 'mail'])
                if d['doc_key'] not in keys][:10]
    sim_refs = []
    for h in hits:
        if h['kind'] == 'ref' and len(sim_refs) < 10:
            r = store.get_reference(h['id'])
            if r:
                task = store.get_task(r['task_id']) if r['task_id'] else None
                sim_refs.append({**r, 'score': h['score'], 'matched_passage': h.get('passage', ''),
                                 'task': {'id': task['id'], 'title': task['title']}
                                 if task else None})
    return similar, sim_docs, sim_refs


def _similar_section(similar: list[dict], sim_docs: list[dict], sim_refs: list[dict]):
    if not similar and not sim_docs and not sim_refs:
        return None
    parts = [html.H6([html.I(className='bi bi-stars me-1'), '뜻이 비슷한 문서·자료',
                      html.Span(' — 검색어가 그대로 들어 있지는 않은 것', className='small text-muted fw-normal')],
                     className='mt-4 mb-2')]
    if similar:
        parts.append(dbc.ListGroup([html.Div([ui.score_badge(h['score']),
                                              ui.history_card(h, show_task=True, actions=False)], className='mb-1')
                                    for h in similar]))
    items = []
    for d in sim_docs:
        items.append(dbc.ListGroupItem([
            ui.score_badge(d['score']),
            html.A([html.I(className=f"bi {doc_ui._icon(d['filename'])} me-1"), d['filename']],
                   href=f"/mail-files/{d['id']}", className='text-break me-2'),
            dcc.Link(f"{d['mail_date']} · {d['mail_subject'][:50]}", href=f"/inbox?mail={d['mail_id']}",
                     className='text-muted'),
            html.Div(d['summary'][:200], className='text-muted mt-1') if d['summary'] else None,
            _matched_passage(d),
        ], className='small'))
    for r in sim_refs:
        items.append(dbc.ListGroupItem([
            html.Div([ui.score_badge(r['score']), html.Span(r['title'], className='fw-semibold me-2'),
                      html.Span(['업무: ', ui.task_link(r['task'])], className='text-muted') if r['task'] else None]),
            ui.ref_target(r),
            html.Div(r['summary'] or r['content_summary'], className='text-muted mt-1')
            if r['summary'] or r['content_summary'] else None,
            _matched_passage(r),
        ], className='small'))
    if items:
        parts += [html.Div('문서·자료', className='small fw-semibold text-muted mt-3 mb-1'), dbc.ListGroup(items)]
    return html.Div(parts)


MAIL_LIMIT = 10  # 이력 검색에 함께 보일 메일 수 — 더 많으면 받은 메일 화면의 검색으로


def _matched_passage(row):
    text = row.get('matched_passage')
    return html.Details([html.Summary('관련 본문 보기'), html.Div(text, className='text-break',
                         style={'whiteSpace': 'pre-wrap'})], className='small text-muted mt-1') if text else None


def _mail_label(mails: list[dict]) -> str:
    direct = [m for m in mails if 'score' not in m]
    sim = len(mails) - len(direct)
    return (f"메일 {min(len(direct), MAIL_LIMIT)}건" + ('+' if len(direct) > MAIL_LIMIT else '')
            + (f' (뜻이 비슷한 메일 {sim}건 포함)' if sim else ''))


def _mails_card(mails: list[dict], terms: list[str]):
    """검색어가 들어 있는 받은 메일 (최근 것부터) — 누르면 받은 메일 화면에서 그 메일을 연다."""
    direct = [m for m in mails if 'score' not in m]
    shown = direct[:MAIL_LIMIT] + [m for m in mails if 'score' in m]  # 글자로 찾은 것 + 뜻이 비슷한 것
    q = ' '.join(f'"{t}"' if ' ' in t else t for t in terms)
    return dbc.Card(dbc.CardBody([
        html.Div([html.I(className='bi bi-envelope me-1'), f'받은 메일 {len(shown)}건',
                  dcc.Link(' · 더 보기 (받은 메일에서 검색)', href='/inbox?' + urlencode({'q': q}), className='small ms-1')
                  if len(direct) > MAIL_LIMIT else None], className='fw-semibold mb-2'),
        dbc.ListGroup([dbc.ListGroupItem([
            html.Div([
                ui.score_badge(m['score']) if 'score' in m else None,
                dcc.Link(m['subject'], href=f"/inbox?mail={m['id']}", className='fw-semibold me-2 text-break'),
                html.Span(f"{m['mail_date']} · {mailbox.sender_name(m['sender'])}", className='text-muted'),
                dbc.Badge(mailbox.STATUS.get(m['status'], m['status']), color='light', text_color='dark',
                          className='border ms-2'),
                dbc.Badge(f"업무 {len(m['task_ids'])}", color='light', text_color='dark', className='border ms-1')
                if m['task_ids'] else None,
            ]),
            html.Div(mailbox.snippet(m.get('matched_passage') or m['body'], terms), className='text-muted mt-1'),
            _matched_passage(m),
        ], className='small') for m in shown], flush=True),
    ]), className='mb-3')


def _docs_card(docs: list[dict]):
    """검색어가 들어 있는 첨부 문서 (같은 문서는 가장 최근 판만)."""
    return dbc.Card(dbc.CardBody([
        html.Div([html.I(className='bi bi-paperclip me-1'), f'첨부 문서 {len(docs)}건'], className='fw-semibold mb-2'),
        dbc.ListGroup([dbc.ListGroupItem([
            html.Div([
                html.A([html.I(className=f"bi {doc_ui._icon(d['filename'])} me-1"), d['filename']],
                       href=f"/mail-files/{d['id']}", className='text-break me-2'),
                dcc.Link(f"{d['mail_date']} · {d['mail_subject'][:50]}", href=f"/inbox?mail={d['mail_id']}",
                         className='text-muted'),
            ]),
            doc_ui.insight_view(d) if d['analyzed'] else None,
            html.Div(d['snippet'], className='text-muted mt-1') if d['snippet'] and not d['analyzed'] else None,
        ], className='small') for d in docs], flush=True),
    ]), className='mb-3')

@callback(Output('s-q', 'value'), Output('s-types', 'value'), Output('s-person', 'value'),
          Output('s-author', 'value'), Output('s-from', 'value'), Output('s-to', 'value'), Output('s-auto', 'value'),
          Input('s-reset', 'n_clicks'), prevent_initial_call=True)
def reset(_):
    return '', [], None, None, None, None, False
