import io
import json
from datetime import date

import openpyxl
import pytest
from sqlalchemy import select

from services import db, doc_summary, documents, embed, grounded_answers, llm, material_graph, material_recommendations, materials, retrieval, store
from services.db import InboundMail
from tests.test_embed import FakeResp, _vec


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DATA_DIR', str(tmp_path))
    monkeypatch.setattr(db, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    db.configure('sqlite:///' + str(tmp_path / 'library.db'))
    for key in ('EMBED_BASE_URL', 'LLM_API_URL', 'LLM2_API_URL', 'RERANK_API_URL', 'RERANK_API_KEY', 'OCR_API_URL'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(embed, '_matrix', {})
    monkeypatch.setattr(embed, '_queries', {})
    monkeypatch.setattr(embed, '_stale', {k: set() for k in embed.KINDS})
    monkeypatch.setattr(embed, '_started', True)
    monkeypatch.setenv('MORNING_DIGEST_WORKER', '0')
    monkeypatch.setenv('DOC_SUMMARY_IDLE_MINUTES', '0')


def _file(task, name='검토안.txt', text='충원 계획이 확정될 때까지 시행을 보류한다.'):
    ref = store.add_reference(task['id'], 'file', file_name=name, file_bytes=text.encode())
    doc_summary.read_ref_text(ref['id'])
    return ref


def _material(ref):
    return next(m for m in materials.inventory() if any(v['uid'] == f"r{ref['id']}" for v in m['versions']))


def _index(monkeypatch):
    monkeypatch.setenv('EMBED_BASE_URL', 'http://embed.local')
    monkeypatch.setattr(embed.requests, 'post', lambda url, json=None, **kwargs: FakeResp({'data': [
        {'index': i, 'embedding': _vec(t)} for i, t in enumerate(json['input'])]}))
    embed.scan()
    while embed.index_pending():
        pass


def test_collections_are_many_to_many_and_new_versions_keep_identity():
    task = store.create_task('조직 검토')
    first = _file(task, '검토안_v1.txt')
    item = _material(first)
    a, b = materials.save_collection('조직개편'), materials.save_collection('인력계획')
    materials.assign(a, [item['id']])
    materials.assign(b, [item['id']])
    second = _file(task, '검토안_v2.txt', '충원 확정 후 시행한다.')
    assert _material(second)['id'] == item['id']
    assert [m['id'] for m in materials.scope_rows(materials.inventory(), 'c:' + a)] == [item['id']]
    assert next(c for c in materials.collections() if c['id'] == b)['count'] == 1
    materials.save_collection('조직 자료', '설명 수정', a)
    materials.delete_collection(a)
    assert store.get_reference(second['id']) is not None
    assert next(c for c in materials.collections() if c['id'] == b)['count'] == 1


def test_merge_redirects_old_link_and_split_copies_collection_membership():
    task = store.create_task('검토')
    a, b = _file(task, '검토안.txt', '첫 번째 검토안'), _file(task, '검토 계획.txt', '두 번째 검토안')
    ma, mb = _material(a), _material(b)
    collection = materials.save_collection('검토 자료')
    materials.assign(collection, [ma['id'], mb['id']])
    documents.merge(ma['key'], mb['key'])
    assert materials.visible(ma['id'])['id'] == mb['id']
    assert next(c for c in materials.collections() if c['id'] == collection)['count'] == 1
    documents.split(mb['key'], [f"r{a['id']}"], '독립 검토')
    assert len(materials.scope_rows(materials.inventory(), 'c:' + collection)) == 2


def test_confirmed_and_rejected_memberships_cannot_be_overridden_by_ai():
    task = store.create_task('검토')
    item = _material(_file(task))
    cid = materials.save_collection('조직 검토')
    materials.assign(cid, [item['id']], 'accepted')
    materials.assign(cid, [item['id']], 'suggested', 'ai')
    assert materials.membership_map()[cid, item['id']]['state'] == 'accepted'
    materials.assign(cid, [item['id']], 'rejected')
    materials.assign(cid, [item['id']], 'suggested', 'ai')
    assert materials.membership_map()[cid, item['id']]['state'] == 'rejected'
    assert item['id'] in {m['id'] for m in materials.scope_rows(materials.inventory(), 'unclassified')}


def test_deleted_sources_are_hidden_from_collections_search_and_answers():
    task = store.create_task('검토')
    ref = _file(task)
    item = _material(ref)
    cid = materials.save_collection('검토')
    materials.assign(cid, [item['id']])
    store.delete_task(task['id'])
    assert materials.visible(item['id']) is None
    assert not retrieval.search('충원', scope='c:' + cid)['items']
    assert materials.collections()[0]['count'] == 0
    with pytest.raises(ValueError):
        materials.assign(cid, [item['id']])


def test_unified_search_returns_mail_document_link_and_history():
    task = store.create_task('검토')
    _file(task, text='예산 편성 검토 의견')
    store.add_reference(task['id'], 'note', title='예산 협의', note='예산 검토를 요청함')
    store.add_history(task['id'], '예산 협의 결과 공유', title='검토 회의')
    with db.SessionLocal() as s:
        s.add(InboundMail(uidl='budget', subject='예산 전달', body='예산 편성 자료', mail_date='2026-11-01'))
        s.commit()
    result = retrieval.search('예산', semantic=False)
    assert {h['material']['kind'] for h in result['items']} == {'doc', 'ref', 'inbox', 'history'}
    assert all(h['evidence'] for h in result['items'])


def test_as_of_and_period_search_use_matching_version_not_current_one():
    task = store.create_task('검토')
    old = _file(task, '검토안_20261101_v1.txt', '충원 계획을 확인한 뒤 시행한다.')
    _file(task, '검토안_20261201_v2.txt', '충원 계획이 확정되어 시행한다.')
    result = retrieval.search('충원', as_of='2026-11-20', semantic=False)
    doc = next(h for h in result['items'] if h['material']['kind'] == 'doc')
    assert {e['version_uid'] for e in doc['evidence']} == {f"r{old['id']}"}
    result = retrieval.search('충원', date_from='2026-11-01', date_to='2026-11-30', semantic=False)
    assert result['items'] and all(e['date'].startswith('2026-11') for h in result['items'] for e in h['evidence'])
    assert retrieval.plan('지난달 충원', today=date(2026, 12, 6))['date_to'] == '2026-11-30'


def test_semantic_search_returns_multiple_current_passages_and_ignores_stale_vectors(monkeypatch):
    task = store.create_task('운영')
    ref = _file(task, text='보직 변경\n' * 500 + '중간 내용\n' * 500 + '보직 변경 후 임명')
    _index(monkeypatch)
    found = retrieval.search('인사 발령')
    item = next(h for h in found['items'] if h['material']['id'] == _material(ref)['id'])
    assert len(item['evidence']) >= 2
    with db.SessionLocal() as s:
        row = s.get(db.Reference, ref['id'])
        row.text = '해외 출장 일정으로 바뀐 문서'
        s.commit()
    assert not retrieval.search('인사 발령')['items']


def test_reranker_reorders_and_failure_preserves_results(monkeypatch):
    task = store.create_task('검토')
    _file(task, '예산.txt', '예산 검토')
    _file(task, '예산 검토.txt', '예산 확인')
    monkeypatch.setenv('RERANK_API_URL', 'http://rerank.local')
    class Response(FakeResp):
        def raise_for_status(self):
            return None
    monkeypatch.setattr(retrieval.requests, 'post', lambda *a, **k: Response({'results': [
        {'index': 1, 'relevance_score': .99}, {'index': 0, 'relevance_score': .2}]}))
    original = retrieval.search('예산', semantic=False, rerank=False)['items']
    ranked = retrieval.search('예산', semantic=False)['items']
    assert ranked[0]['material']['id'] == original[1]['material']['id']
    monkeypatch.setattr(retrieval.requests, 'post', lambda *a, **k: Response({'results': [{'index': 999, 'score': .8}]}))
    fallback = retrieval.search('예산', semantic=False)
    assert fallback['items'][0]['material']['id'] == original[0]['material']['id'] and fallback['notices']


def _rerank_items(n=30):
    return [{'material': {'id': str(i), 'title': '검토안'},
             'evidence': [{'text': '예산 검토 ' * 1000}]} for i in range(n)]


def test_cpu_rerank_contract_limits_payload_and_preserves_tail(monkeypatch):
    from deploy.rerank.server import create_app
    original = _rerank_items()
    def score(query, documents):
        assert query == '예산' and len(documents) == 20
        assert all(len(d) <= 1800 for d in documents)
        return list(range(len(documents)))
    server = create_app(score).test_client()
    class Response:
        def __init__(self, response):
            self.response = response
        def raise_for_status(self):
            assert self.response.status_code == 200
        def json(self):
            return self.response.json
    monkeypatch.setenv('RERANK_API_URL', 'http://rerank-server:7150/rerank')
    monkeypatch.setenv('RERANK_CANDIDATES', '20')
    monkeypatch.setenv('RERANK_DOCUMENT_CHARS', '1800')
    monkeypatch.setattr(retrieval.requests, 'post', lambda url, json, headers, **kw:
                        Response(server.post('/rerank', json=json, headers=headers)))
    ranked, notice = retrieval._rerank('예산', original)
    assert not notice
    assert [h['material']['id'] for h in ranked[:20]] == [str(i) for i in reversed(range(20))]
    assert ranked[20:] == original[20:]


def test_rerank_rejects_indices_outside_sent_candidates(monkeypatch):
    original = _rerank_items()
    monkeypatch.setenv('RERANK_API_URL', 'http://rerank.local')
    monkeypatch.setenv('RERANK_CANDIDATES', '10')
    class Response(FakeResp):
        def raise_for_status(self):
            pass
    monkeypatch.setattr(retrieval.requests, 'post', lambda *a, **k:
                        Response({'results': [{'index': 12, 'relevance_score': 1}]}))
    result, notice = retrieval._rerank('예산', original)
    assert result == original and notice


@pytest.mark.parametrize('value,expected', [('invalid', 20), ('0', 1), ('999', 60)])
def test_rerank_candidate_configuration_is_bounded(monkeypatch, value, expected):
    monkeypatch.setenv('RERANK_CANDIDATES', value)
    assert retrieval._rerank_int('RERANK_CANDIDATES', 20, 1, 60) == expected


def test_cpu_rerank_timeout_preserves_all_candidates(monkeypatch):
    original = _rerank_items()
    monkeypatch.setenv('RERANK_API_URL', 'http://rerank.local')
    def timeout(*args, **kwargs):
        raise retrieval.requests.Timeout('CPU busy')
    monkeypatch.setattr(retrieval.requests, 'post', timeout)
    result, notice = retrieval._rerank('예산', original)
    assert result == original and notice


def test_grounded_answer_rejects_invented_citations_and_quotes(monkeypatch):
    task = store.create_task('검토')
    _file(task)
    monkeypatch.setattr(llm, 'is_configured', lambda: True)
    response = {'claims': [
        {'text': '충원 미확정으로 보류', 'citations': [{'source': 'S1', 'quote': '충원 계획이 확정될 때까지 시행을 보류한다.'}]},
        {'text': '없는 근거', 'citations': [{'source': 'S999', 'quote': '충원 계획이 확정될 때까지 시행을 보류한다.'}]},
        {'text': '가짜 인용', 'citations': [{'source': 'S1', 'quote': '원문에 없는 새로운 사실을 만들어냄'}]}]}
    monkeypatch.setattr(llm, 'chat', lambda *a, **k: json.dumps(response, ensure_ascii=False))
    answer = grounded_answers.answer('충원 보류 이유', semantic=False)
    assert answer['mode'] == 'answered' and len(answer['claims']) == 1
    assert answer['claims'][0]['text'] == '충원 미확정으로 보류'


def test_answer_summary_keeps_only_verified_source_numbers_and_ranks_sources(monkeypatch):
    task = store.create_task('검토')
    _file(task)
    monkeypatch.setattr(llm, 'is_configured', lambda: True)
    response = {'answer': '충원 계획이 확정되지 않아 보류됐습니다 [S1]. 다른 자료도 있습니다 [S7].',
                'claims': [{'text': '충원 미확정으로 보류', 'citations': [
                    {'source': 'S1', 'quote': '충원 계획이 확정될 때까지 시행을 보류한다.'}]}]}
    monkeypatch.setattr(llm, 'chat', lambda *a, **k: json.dumps(response, ensure_ascii=False))
    answer = grounded_answers.answer('충원 보류 이유', semantic=False)
    assert answer['answer'] == '충원 계획이 확정되지 않아 보류됐습니다 [S1]. 다른 자료도 있습니다 .'
    assert answer['cited'] == ['S1'] and answer['searched'] >= 1
    assert answer['sources'][0]['rank'] == 1 and answer['sources'][0]['relevance'] is None
    assert answer['reranked'] is False


def test_model_saying_not_found_tells_user_to_widen_search(monkeypatch):
    task = store.create_task('검토')
    _file(task)
    monkeypatch.setattr(llm, 'is_configured', lambda: True)
    monkeypatch.setattr(llm, 'chat', lambda *a, **k: json.dumps(
        {'answer': '모름', 'claims': [], 'not_found': True}, ensure_ascii=False))
    answer = grounded_answers.answer('충원 보류 이유', semantic=False)
    assert answer['mode'] == 'evidence_only' and answer['answer'] == '' and answer['sources']
    assert '답을 찾지 못했습니다' in answer['notice']


def test_library_answer_view_marks_used_and_unused_sources():
    import app  # noqa: F401
    from pages import library
    source = {'material_id': 'm1', 'title': '보고서', 'date': '2026-01-02', 'version': 1, 'location': '1쪽',
              'page_href': '/library?item=m1', 'text': '원문', 'rank': 1, 'relevance': 0.91}
    answer = {'mode': 'answered', 'query': '질문', 'answer': '답 [S1]', 'cited': ['S1'], 'searched': 5, 'reranked': True,
              'claims': [{'text': '사실', 'citations': [{'source': 'S1', 'quote': '원문 인용 구절입니다'}]}],
              'sources': [{**source, 'id': 'S1'}, {**source, 'id': 'S2', 'material_id': 'm2', 'rank': 2, 'relevance': 0.1}]}
    card, style = library.answer_view(answer)
    text = str(card)
    assert style == {} and 'AI 답변' in text and '답변 근거' in text and '답변에 안 씀' in text
    assert '관련도 0.91' in text and '검색 후보 5건' in text and 'RERANK' in text


def test_source_change_during_generation_invalidates_answer(monkeypatch):
    task = store.create_task('검토')
    ref = _file(task)
    monkeypatch.setattr(llm, 'is_configured', lambda: True)
    def reply(*args, **kwargs):
        with db.SessionLocal() as s:
            s.get(db.Reference, ref['id']).text = '시행 완료로 변경'
            s.commit()
        return json.dumps({'claims': [{'text': '보류됨', 'citations': [
            {'source': 'S1', 'quote': '충원 계획이 확정될 때까지 시행을 보류한다.'}]}]})
    monkeypatch.setattr(llm, 'chat', reply)
    result = grounded_answers.answer('충원 보류', semantic=False)
    assert result['mode'] == 'evidence_only' and not result['claims'] and not result['sources']


def test_answer_without_model_shows_evidence_and_empty_scope_does_not_expand():
    task = store.create_task('검토')
    _file(task)
    cid = materials.save_collection('빈 모음')
    assert grounded_answers.answer('충원 보류', semantic=False)['mode'] == 'evidence_only'
    assert grounded_answers.answer('충원 보류', scope='c:' + cid, semantic=False)['mode'] == 'not_found'


def test_explicit_spreadsheet_range_is_calculated_without_llm():
    task = store.create_task('예산')
    wb = openpyxl.Workbook()
    wb.active.title = '예산'
    for row in [['금액'], [10], [20], [None], [30]]:
        wb.active.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    store.add_reference(task['id'], 'file', file_name='예산.xlsx', file_bytes=buf.getvalue())
    result = grounded_answers.answer('예산!A2:A5 합계')
    assert result['mode'] == 'calculated' and result['calculation']['value'] == '60'
    assert len(result['calculation']['cells']) == 3
    assert grounded_answers.answer('전체 몇 명인가?')['mode'] == 'calculation_required'


def test_recommendations_preserve_manual_rejections_and_validate_model_ids(monkeypatch):
    task = store.create_task('검토')
    item = _material(_file(task))
    cid = materials.save_collection('조직 자료', '충원 계획과 조직 시행')
    monkeypatch.setattr(llm, 'is_configured', lambda: True)
    monkeypatch.setattr(llm, 'chat', lambda *a, **k: json.dumps({'suggestions': [
        {'material_id': item['id'], 'collection_id': cid, 'reason': '충원 계획 관련'},
        {'material_id': 'invented', 'collection_id': cid, 'reason': '없는 자료'}]}))
    assert material_recommendations.suggest([item['id']]) == 1
    materials.assign(cid, [item['id']], 'rejected')
    assert material_recommendations.suggest([item['id']]) == 0


def test_graph_distinguishes_direct_task_and_inferred_edges():
    task = store.create_task('검토')
    a, b = _material(_file(task, '검토 A.txt')), _material(_file(task, '검토 B.txt'))
    graph = material_graph.neighborhood(a['id'])
    assert any(n['type'] == 'task' for n in graph['nodes'])
    assert any(e['target'] == b['id'] and e['label'] == '같은 업무' for e in graph['edges'])
    assert not any(e['inferred'] for e in graph['edges'])


def test_evaluation_and_feedback_use_visible_source_ids():
    from scripts.evaluate_retrieval import evaluate
    task = store.create_task('검토')
    ref = _file(task)
    result = evaluate([{'query': '충원', 'expected': [f"r{ref['id']}"]}], semantic=False)
    assert result['recall_at_20'] == result['hit_at_5'] == 1
    item = _material(ref)
    grounded_answers.feedback('충원', 'all', [item['id']], True)
    with pytest.raises(ValueError):
        grounded_answers.feedback('충원', 'all', ['missing'], True)


def test_library_layout_renders_and_callback_views_do_not_call_llm(monkeypatch):
    import app  # noqa: F401
    from pages import library
    task = store.create_task('검토')
    ref = _file(task)
    item = _material(ref)
    layout = library.layout(item=item['id'], version=f"r{ref['id']}")
    assert layout is not None
    found, note = library.search('충원', 'all', None, None, None, None, False, None, False)
    assert found['items'] and '1건' in note
    table = library.render_list(found)
    views = library.render(found, item['id'], None, 'timeline', False)
    assert table is not None and len(views) == 7 and views[4] is not None


def test_location_preserves_page_sheet_and_slide_markers():
    text = '[12쪽]\n앞 내용\n[13쪽]\n다음 내용'
    assert materials.location(text, 0) == '12쪽'
    assert materials.location(text, text.index('다음')) == '13쪽'
    assert materials.location('[시트: 예산]\n값', 0) == '시트: 예산'


def test_duplicate_old_resend_does_not_replace_latest_logical_version():
    task = store.create_task('검토')
    a = _file(task, '검토안_20261101_v1.txt', '첫 검토안 원문')
    _file(task, '검토안_20261102_v2.txt', '두 번째 검토안 원문')
    _file(task, '검토안_20261103_v1.txt', '첫 검토안 원문')
    item = _material(a)
    assert item['latest']['version'] == 2 and '1102' in item['latest']['title']


def test_blank_and_malformed_citations_are_not_accepted(monkeypatch):
    task = store.create_task('검토')
    _file(task)
    monkeypatch.setattr(llm, 'is_configured', lambda: True)
    monkeypatch.setattr(llm, 'chat', lambda *a, **k: json.dumps({'claims': [
        {'text': '근거 없음', 'citations': [{'source': 'S1', 'quote': ' ' * 20}]},
        {'text': '잘못된 응답', 'citations': [{'source': {'invented': True}, 'quote': '충원 계획이 확정될 때까지'}]}]}))
    result = grounded_answers.answer('충원', semantic=False)
    assert not result['claims'] and result['mode'] == 'evidence_only'


def test_identical_mail_and_history_text_do_not_duplicate_rag_evidence():
    task = store.create_task('검토')
    text = '충원 계획이 확정될 때까지 시행을 보류한다.'
    _file(task, text=text)
    store.add_history(task['id'], text)
    with db.SessionLocal() as s:
        s.add(InboundMail(uidl='copied', subject='충원 계획', body=text, mail_date='2026-12-01'))
        s.commit()
    result = grounded_answers.answer('충원', semantic=False)
    assert len(result['sources']) == 1


def test_as_of_browse_uses_same_version_in_table_and_preview():
    import app  # noqa: F401
    from pages import library
    task = store.create_task('검토')
    old = _file(task, '검토안_20261101_v1.txt', '예전 계획 원문')
    _file(task, '검토안_20261201_v2.txt', '새로운 계획 원문')
    result, _ = library.search('', 'all', None, None, None, '2026-11-10', False, None, False)
    doc = next(h for h in result['items'] if h['id'] == _material(old)['id'])
    assert doc['version_uid'] == f"r{old['id']}"
    views = library.render(result, doc['id'], None, 'list', False)
    text = json.dumps(views[1], default=lambda o: o.to_plotly_json() if hasattr(o, 'to_plotly_json') else str(o), ensure_ascii=False)
    assert '과거 1판' in text


def test_evaluation_does_not_count_unretrieved_old_version_as_found():
    from scripts.evaluate_retrieval import evaluate
    task = store.create_task('검토')
    old = _file(task, '검토안_v1.txt', '충원 계획 초안')
    _file(task, '검토안_v2.txt', '충원 계획 확정')
    result = evaluate([{'query': '충원', 'expected': [f"r{old['id']}"]}], semantic=False)
    assert result['recall_at_20'] == 0


def test_ocr_is_opt_in_and_preserves_page_locations(monkeypatch):
    from services import doc_text
    assert not doc_text.supported('스캔.png')
    monkeypatch.setenv('OCR_API_URL', 'http://ocr.local/extract')
    calls = []
    class Response(FakeResp):
        def raise_for_status(self):
            return None
    def post(url, **kwargs):
        calls.append((url, kwargs['files']['file'][0]))
        return Response({'pages': [{'page': 12, 'text': '충원 계획이 확정될 때까지 시행을 보류한다.'}]})
    monkeypatch.setattr(doc_text.requests, 'post', post)
    text, note = doc_text.extract('스캔.png', b'image')
    assert text.startswith('[12쪽]') and '문자 인식' in note
    assert materials.location(text, 0) == '12쪽'
    assert calls == [('http://ocr.local/extract', '스캔.png')]


def test_identity_registration_is_safe_for_concurrent_readers():
    from concurrent.futures import ThreadPoolExecutor
    task = store.create_task('검토')
    _file(task)
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(lambda _: materials.inventory(), range(3)))
    assert all(result[0]['id'] == rows[0][0]['id'] for result in rows)


def test_selected_document_is_filtered_before_candidate_limit():
    task = store.create_task('검토')
    target = _file(task, '선택한검토안.txt', '충원 계획이 확정될 때까지 검토한다.')
    for i in range(65):
        store.add_reference(task['id'], 'note', title=f'충원 계획 {i}', note='충원 계획을 확인한다.')
    item = _material(target)
    result = grounded_answers.answer('충원', material_id=item['id'], semantic=False)
    assert result['sources'] and all(e['material_id'] == item['id'] for e in result['sources'])


def test_merge_keeps_confirmed_membership_from_either_document():
    task = store.create_task('검토')
    a, b = _material(_file(task, '문서A.txt', '첫 문서 내용')), _material(_file(task, '문서B.txt', '다른 문서 내용'))
    cid = materials.save_collection('검토 자료')
    materials.assign(cid, [a['id']], 'accepted')
    materials.assign(cid, [b['id']], 'rejected')
    documents.merge(a['key'], b['key'])
    assert materials.membership_map()[cid, b['id']]['state'] == 'accepted'


def test_middle_table_passage_keeps_its_sheet_header_context(monkeypatch):
    from services.db import EmbeddingPassage
    task = store.create_task('예산')
    text = '[시트: 예산]\n부서 | 금액 | 비고\n' + '연구부서 | 10 | 검토\n' * 600
    ref = _file(task, '집행표.txt', text)
    _index(monkeypatch)
    with db.SessionLocal() as s:
        parent = s.scalar(select(db.Embedding).where(db.Embedding.kind == 'ref', db.Embedding.item_id == ref['id']))
        parts = list(s.scalars(select(EmbeddingPassage).where(EmbeddingPassage.embedding_id == parent.id)))
        assert len(parts) > 2
        assert all('시트 첫행: 부서 | 금액 | 비고' in p.context for p in parts if p.start_offset)
        assert '부서 | 금액 | 비고' in parts[0].content


def test_forwarded_mail_evidence_marks_quoted_content():
    with db.SessionLocal() as s:
        s.add(InboundMail(uidl='quoted', subject='검토 회신', mail_date='2026-12-06',
                          body='지금은 검토를 완료했습니다.\n-----Original Message-----\n충원 계획 미확정으로 보류했습니다.'))
        s.commit()
    found = retrieval.search('충원 보류', semantic=False)
    assert found['items'][0]['evidence'][0]['quoted'] is True


def test_deleted_collection_and_missing_version_are_not_silently_expanded():
    import app  # noqa: F401
    from pages import library
    task = store.create_task('검토')
    item = _material(_file(task))
    cid = materials.save_collection('검토 모음')
    materials.assign(cid, [item['id']])
    results = {'scope': 'c:' + cid, 'items': [{'id': item['id'], 'version_uid': '', 'snippet': '', 'reasons': []}]}
    materials.delete_collection(cid)
    views = library.render(results, item['id'], None, 'list', False)
    assert views[0] == {'display': 'none'}
    text = json.dumps(library._detail(item, 'r999999'), default=lambda o: o.to_plotly_json() if hasattr(o, 'to_plotly_json') else str(o), ensure_ascii=False)
    assert '지정한 버전을 찾지 못했습니다' in text


def test_history_search_page_answers_from_records_mail_and_docs(monkeypatch):
    import app  # noqa: F401
    from pages import search
    task = store.create_task('검토')
    _file(task)
    monkeypatch.setattr(llm, 'is_configured', lambda: True)
    monkeypatch.setattr(llm, 'chat', lambda *a, **k: json.dumps({
        'answer': '충원 계획 확정 전까지 보류 [S1].', 'claims': [{'text': '보류', 'citations': [
            {'source': 'S1', 'quote': '충원 계획이 확정될 때까지 시행을 보류한다.'}]}]}, ensure_ascii=False))
    monkeypatch.setattr(search, 'ctx', type('C', (), {'triggered_id': 's-q'})())
    text = str(search.ask(None, '충원 보류 이유', None, '', '', False, True))
    assert 'AI 답변' in text and '충원 계획 확정 전까지 보류' in text and '답변 근거' in text
    assert search.ask(None, '충원 보류 이유', None, '', '', False, False) is None    # 자동 끄면 Enter 로는 안 함
    monkeypatch.setattr(search, 'ctx', type('C', (), {'triggered_id': 's-ask'})())
    assert 'AI 답변' in str(search.ask(1, '충원 보류 이유', None, '', '', False, False))  # 버튼은 항상
    assert '질문을 입력하세요' in str(search.ask(1, '', None, '', '', False, False))
