"""근거 기반 AI 답변 카드 — 자료 탐색(/library)과 이력 검색(/search)이 함께 쓴다.

answer 는 services/grounded_answers.answer() 의 결과. open_source(e) 는 근거 자료마다 붙일
'열기' 요소(버튼·링크)를 돌려준다. 없으면 원문 위치 링크만 보인다.
"""
import re

import dash_bootstrap_components as dbc
from dash import dcc, html

BADGE = 'badge text-bg-light border ms-1 text-decoration-none'


def cite_text(text):
    """'…했다 [S1]' 의 근거 번호를 눈에 띄는 배지로 바꾼다."""
    parts = []
    for i, piece in enumerate(re.split(r'\[(S\d+)\]', text or '')):
        if i % 2:
            parts.append(html.Span(piece, className=BADGE))
        elif piece:
            parts.append(piece)
    return parts


def source_card(e, cited, open_source=None):
    used = e['id'] in cited
    meta = [f"검색 {e['rank']}위" if e.get('rank') else None,
            f"관련도 {e['relevance']:.2f}" if isinstance(e.get('relevance'), (int, float)) else None,
            f"{e['date']} · {e['version']}판"]
    return html.Details([
        html.Summary([dbc.Badge(e['id'], color='primary' if used else 'secondary', className='me-2'),
                      html.Span(e['title'], className='fw-semibold' if used else ''),
                      html.Span(' · '.join(m for m in meta if m), className='small text-muted ms-2'),
                      dbc.Badge('답변 근거' if used else '답변에 안 씀', color='success' if used else 'light',
                                text_color=None if used else 'secondary', className='ms-2')]),
        open_source(e) if open_source else None,
        dcc.Link(e['location'], href=e['page_href'], className='small'),
        html.Div('인용·전달된 메일을 포함할 수 있습니다. 본문의 실제 시점을 확인하세요.', className='small text-muted')
        if e.get('quoted') else None,
        html.Pre(e['text'], className='library-source small')], className='mt-2')


def render(answer, open_source=None):
    """답변 카드. answer 가 비면 None."""
    if not answer:
        return None
    sources = answer.get('sources', [])
    cited = set(answer.get('cited') or [c['source'] for claim in answer.get('claims', []) for c in claim['citations']])
    claims = [html.Li([html.Div([claim['text'], *[html.Span(c['source'], className=BADGE) for c in claim['citations']]]),
                       *[html.Div(['“', cite['quote'], '”', html.Span(f" — {cite['source']}", className='fw-semibold')],
                                  className='small text-muted') for cite in claim['citations']]],
                      className='mb-2') for claim in answer.get('claims', [])]
    used, unused = [e for e in sources if e['id'] in cited], [e for e in sources if e['id'] not in cited]
    found = (f"검색 후보 {answer['searched']}건 중 상위 자료 {len({e['material_id'] for e in sources})}건을 AI가 읽고"
             f" {len({e['material_id'] for e in used})}건을 근거로 답했습니다."
             + (' 관련도는 재순위(RERANK) 점수입니다.' if answer.get('reranked') else '')) if 'searched' in answer else ''
    mode = answer.get('mode')
    title = '원본 표 계산 결과' if mode == 'calculated' else 'AI 답변' if mode == 'answered' else '찾은 근거'
    return dbc.Card(dbc.CardBody([
        html.H6(title, className='mb-1'),
        html.Div(answer.get('query', ''), className='small text-muted mb-2'),
        dbc.Alert(answer['notice'], color='warning' if mode == 'evidence_only' else 'light',
                  className='small') if answer.get('notice') else None,
        html.P(cite_text(answer['answer']), className='mb-2 fs-6') if answer.get('answer') else None,
        html.Details([html.Summary(f"확인한 사실 {len(claims)}개 · 원문 인용", className='composer-toggle'),
                      html.Ul(claims, className='ps-3 mt-2')], open=not answer.get('answer')) if claims else None,
        html.Div(answer.get('limitations', ''), className='small text-muted mt-2') if answer.get('limitations') else None,
        html.Hr(className='my-2') if sources else None,
        html.Div(found, className='small text-muted') if found else None,
        *[source_card(e, cited, open_source) for e in used + unused],
    ]), className='mb-3 border-primary')
