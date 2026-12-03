"""의미 검색 — 글자가 달라도 뜻이 가까운 이력·문서·자료를 찾는다 (임베딩 서버는 가짜)."""
import json

import pytest
from sqlalchemy import select

from services import db, embed, store
from services.db import Embedding

# 가짜 임베딩: 낱말 → 뜻 축. 같은 축 낱말이 있으면 가깝다.
CONCEPTS = {'인사': 0, '발령': 0, '보직': 0, '전보': 0, '임명': 0,
            '출장': 1, '방문': 1, '해외': 1,
            '예산': 2, '집행': 2, '비용': 2}


def _vec(text: str) -> list[float]:
    v = [0.0] * 4
    for word, axis in CONCEPTS.items():
        if word in text:
            v[axis] += 1.0
    v[3] = 0.3  # 아무 뜻 없는 글도 0 벡터가 아니게
    return v


class FakeResp:
    def __init__(self, body, status=200):
        self.status_code, self._body, self.text = status, body, json.dumps(body, ensure_ascii=False)

    def json(self):
        return self._body


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    monkeypatch.setattr(db, 'DATA_DIR', str(tmp_path))
    db.configure('sqlite:///' + str(tmp_path / 'test.db'))
    for k in ('LLM_API_URL', 'LLM2_API_URL', 'EMBED_MIN_SCORE', 'EMBED_MODEL'):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv('EMBED_BASE_URL', 'http://embed.local')
    monkeypatch.setenv('EMBED_API_KEY', 'k')
    monkeypatch.setattr(embed, '_stale', {k: set() for k in embed.KINDS})
    monkeypatch.setattr(embed, '_matrix', {})
    monkeypatch.setattr(embed, '_queries', {})
    calls = []

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append({'url': url, 'input': json['input'], 'auth': headers.get('Authorization')})
        data = [{'index': i, 'embedding': _vec(t)} for i, t in enumerate(json['input'])]
        return FakeResp({'data': list(reversed(data))})  # 순서가 섞여 와도 index 로 맞춘다

    monkeypatch.setattr(embed.requests, 'post', fake_post)
    yield calls


def _index_all():
    n = 0
    while True:
        k = embed.index_pending()
        if not k:
            return n
        n += k


def test_finds_meaning_not_just_letters(fresh_db):
    t = store.create_task('조직 운영')
    a = store.add_history(t['id'], '김 상무 보직 변경 통보를 받음', title='보직 변경')
    b = store.add_history(t['id'], '다음 주 해외 방문 일정 조율')
    store.add_history(t['id'], '상태를 바꿈', entry_type='상태변경')  # 자동 기록은 색인하지 않음
    assert _index_all() == 2
    assert fresh_db[0]['url'] == 'http://embed.local/api/embed' and fresh_db[0]['auth'] == 'Bearer k'
    assert embed.status() == {'indexed': 2, 'total': 2}

    hits = embed.search('인사 발령')
    assert [(h['kind'], h['id']) for h in hits] == [('history', a['id'])]
    assert hits[0]['score'] > 0.9
    assert store.search_history('인사 발령') == []  # 키워드로는 못 찾는다
    assert [h['id'] for h in embed.search('출장')] == [b['id']]
    assert embed.search('점심 메뉴') == []  # 뜻이 먼 것은 기준 아래
    n = len(fresh_db)
    embed.search('인사 발령')
    assert len(fresh_db) == n  # 같은 검색어는 다시 묻지 않는다


def test_changed_text_is_reembedded_and_deleted_items_dropped(fresh_db):
    t = store.create_task('업무')
    h = store.add_history(t['id'], '회의 메모')
    _index_all()
    assert embed.search('예산') == []
    store.update_history(h['id'], content='내년 예산 집행 계획 회의')
    assert embed.scan() == 1 and _index_all() == 1
    assert [x['id'] for x in embed.search('비용')] == [h['id']]
    store.delete_history(h['id'])
    embed.scan()
    with db.SessionLocal() as s:
        assert s.query(Embedding).count() == 0
    assert embed.search('비용') == []


def test_documents_and_references_and_model_change(fresh_db, monkeypatch):
    from services import doc_versions  # noqa: F401 — 첨부 표 준비
    t = store.create_task('운영')
    r = store.add_reference(t['id'], 'note', title='비용 정리 메모', note='항목별 집행 현황')
    store.add_reference(t['id'], 'link', title='사내 포털', url='https://portal.example')
    assert _index_all() == 2
    hits = embed.search('예산')
    assert hits[0] == {'kind': 'ref', 'id': r['id'], 'score': hits[0]['score']}
    assert [h['kind'] for h in embed.search('예산', kinds=('history',))] == []

    monkeypatch.setenv('EMBED_MODEL', 'other-model')  # 모델을 바꾸면 모두 다시
    assert embed.status()['indexed'] == 0
    assert embed.search('예산') == []
    assert _index_all() == 2 and embed.search('예산')[0]['id'] == r['id']


def test_server_errors_and_off_switch(fresh_db, monkeypatch):
    store.add_history(store.create_task('x')['id'], '인사 발령')
    monkeypatch.setattr(embed.requests, 'post', lambda *a, **k: FakeResp({'detail': 'unauthorized'}, 401))
    with pytest.raises(embed.EmbedError, match='HTTP 401'):
        embed.index_pending()
    monkeypatch.delenv('EMBED_BASE_URL')
    assert embed.is_configured() is False and embed.search('인사') == [] and embed.start() is False


def test_requests_are_split_by_count_and_size():
    texts = ['가' * 2000] * 40
    chunks = embed._chunks(texts)
    assert all(len(c) <= embed.MAX_ITEMS and sum(map(len, c)) <= embed.MAX_TOTAL_CHARS for c in chunks)
    assert sum(len(c) for c in chunks) == 40


def test_search_page_adds_similar_records(fresh_db, monkeypatch):
    monkeypatch.setattr(embed, '_started', True)  # 앱을 불러와도 색인 스레드는 띄우지 않게
    import app  # noqa: F401 — 페이지 등록
    from pages import search as page
    t = store.create_task('조직 운영')
    store.add_history(t['id'], '보직 변경 통보', title='보직 변경')
    store.add_history(t['id'], '인사 발령 회의 메모')
    _index_all()
    out, label, _more, _style, similar, *_ = page.search('인사 발령', None, None, None, None, None, False, True)
    assert label == '기록 2건 · 직접 일치 1 · 의미 1 · 연결 0'
    assert similar is None  # 이력은 한 목록으로 합쳐 보여 준다
    text = json.dumps([out, similar], default=lambda o: o.to_plurality_json() if hasattr(o, 'to_plurality_json') else str(o),
                      ensure_ascii=False)
    assert '보직 변경' in text and '뜻이 비슷함' in text
    out, label, *_ = page.search('인사 발령', None, None, None, None, None, False, False)
    assert label == '기록 2건 · 직접 일치 1 · 의미 0 · 연결 1'  # 의미 검색을 꺼도 같은 업무의 기록은 연결로 찾는다
    out, label, *_ = page.search('인사 발령', None, None, None, None, None, False, False, False)
    assert label == '기록 1건 · 직접 일치 1 · 의미 0 · 연결 0'  # 연결로 넓히기도 끄면 키워드 검색만


def test_summary_shows_whether_semantic_search_is_on(fresh_db, monkeypatch, tmp_path):
    store.add_history(store.create_task('x')['id'], '인사 발령')
    st = embed.summary()
    assert st['configured'] and st['indexed'] == 0 and st['total'] == 1 and st['ok'] is None
    _index_all()
    embed._save_state(True)
    st = embed.summary()
    assert st['indexed'] == st['total'] == 1 and st['ok'] is True and st['model'] == 'bge-m3'
    embed._save_state(False, '임베딩 서버에 연결할 수 없습니다')
    assert embed.summary()['ok'] is False and '연결' in embed.summary()['error']
    monkeypatch.delenv('EMBED_BASE_URL')
    assert embed.summary() == {'configured': False}


def _page_text(out) -> str:
    return json.dumps(out, default=lambda o: o.to_plurality_json() if hasattr(o, 'to_plurality_json') else str(o),
                      ensure_ascii=False)


def test_references_similar_documents_and_notes(fresh_db):
    from services import documents
    t = store.create_task('조직 운영')
    store.add_reference(t['id'], 'file', file_name='해외 방문 일정.docx', file_bytes=b'a')
    note = store.add_reference(t['id'], 'note', title='비용 정리 메모', note='항목별 현황')
    kw = store.add_reference(t['id'], 'note', title='출장 준비물', note='여권')
    _index_all()
    documents.refresh_cache(full=True)

    docs, refs = documents.similar('출장')  # 글자는 달라도 뜻이 가까운 문서와, 키워드로도 걸리는 메모
    assert [d['base'] for d in docs] == ['해외 방문 일정'] and docs[0]['score'] > 0.9
    assert [r['id'] for r in refs] == [kw['id']]
    docs, refs = documents.similar('출장', skip_keys={docs[0]['key']}, skip_refs={kw['id']})
    assert docs == [] and refs == []  # 키워드로 이미 보여 준 것은 빼기
    docs, refs = documents.similar('예산')
    assert docs == [] and [(r['id'], r['task_title']) for r in refs] == [(note['id'], '조직 운영')]
    assert documents.similar('예산', kind='file') == ([], [])  # 유형 고르기를 따른다
    assert documents.similar('출장', kind='link') == ([], [])
    assert documents.similar('출장', kind='mail') == ([], [])  # 메일로 받은 문서만 — 올린 파일은 빠짐


def test_references_page_adds_similar_section(fresh_db, monkeypatch):
    monkeypatch.setattr(embed, '_started', True)
    import app  # noqa: F401 — 페이지 등록
    from types import SimpleNamespace
    from pages import references as page
    monkeypatch.setattr(page, 'ctx', SimpleNamespace(triggered_id='rq'))  # 검색창에서 부른 것처럼
    t = store.create_task('조직 운영')
    store.add_reference(t['id'], 'file', file_name='해외 방문 일정.docx', file_bytes=b'a')
    store.add_reference(t['id'], 'note', title='비용 정리 메모', note='항목별 현황')
    _index_all()
    out = page.search('예산', '')
    assert out[0] is None and '뜻이 비슷한 자료' in _page_text(out[5]) and '비용 정리 메모' in _page_text(out[5])
    out = page.search('출장', '')
    assert '해외 방문 일정' in _page_text(out[5]) and '비슷함' in _page_text(out[5])
    assert page.search('', '')[5] is None  # 검색어가 없으면 의미 검색 안 함
    out = page.search('점심', '')
    assert out[5] is None and '참고자료가 없습니다' in _page_text(out[0])

    monkeypatch.setattr(embed.requests, 'post', lambda *a, **k: FakeResp({'detail': 'down'}, 500))
    monkeypatch.setattr(embed, '_queries', {})
    out = page.search('인사', '')
    assert '의미 검색을 하지 못했습니다' in _page_text(out[5]) and '참고자료가 없습니다' in _page_text(out[0])
    monkeypatch.delenv('EMBED_BASE_URL')
    assert page.search('예산', '')[5] is None


def _inbound(subject, body, status='review', mail_date='2026-11-10'):
    from services.db import InboundMail
    with db.SessionLocal() as s:
        m = InboundMail(uidl=subject, subject=subject, sender='a@x.com', body=body, status=status,
                        mail_date=mail_date, suggestion='{}')
        s.add(m)
        s.commit()
        return m.id


def test_mail_bodies_are_indexed_and_found_by_meaning(fresh_db):
    from services import mailbox
    a = _inbound('인사 안내', '김 상무 보직 변경을 알려 드립니다', status='done')
    b = _inbound('출장 계획', '다음 주 해외 방문 일정입니다')
    _inbound('예전 메일', '', status='skipped')  # 본문 없이 건너뛴 메일은 색인하지 않음
    assert _index_all() == 2
    assert embed.status()['total'] == 2
    found = mailbox.similar_mails('인사 발령')  # 글자는 '발령' 이 없지만 뜻이 가까움
    assert [m['id'] for m in found] == [a] and 0 < found[0]['score'] <= 1
    assert mailbox.similar_mails('인사 발령', exclude={a}) == []
    assert [m['id'] for m in mailbox.similar_mails('해외 출장', date_from='2026-11-01')] == [b]
    assert mailbox.similar_mails('해외 출장', date_from='2026-11-11') == []


def test_inbox_and_history_search_show_similar_mails(fresh_db, monkeypatch):
    monkeypatch.setattr(embed, '_started', True)
    import app  # noqa: F401
    from unittest import mock
    from pages import inbox, search as page
    a = _inbound('인사 안내', '김 상무 보직 변경을 알려 드립니다')
    _inbound('발령 공지', '인사 발령 공지')  # 글자로 찾히는 메일
    _index_all()
    with mock.patch.object(inbox, 'ctx', mock.Mock(triggered_id=None)):
        out = inbox.render_list('review', 0, 'all', False, 50, '발령', None, [])
    text = json.dumps(out[0], default=lambda o: o.to_plurality_json() if hasattr(o, 'to_plurality_json') else str(o),
                      ensure_ascii=False)
    assert '발령 공지' in text and '뜻이 비슷한 메일 1통' in text and '인사 안내' in text
    out, label, *_ = page.search('발령', None, None, None, None, None, False, True, False)
    text = json.dumps(out, default=lambda o: o.to_plurality_json() if hasattr(o, 'to_plurality_json') else str(o),
                      ensure_ascii=False)
    assert '뜻이 비슷한 메일 1건 포함' in label and f'/inbox?mail={a}' in text


@pytest.mark.parametrize('kind', ['inbox', 'mail', 'ref'])
def test_long_sources_find_evidence_past_first_3000_characters(fresh_db, kind):
    from services.db import InboundMail, MailAttachment
    text = '일반 검토 사항입니다.\n' * 700 + '김 상무 보직 변경을 결정했습니다.'
    mail_id = _inbound('공유 자료', text if kind == 'inbox' else '자료 전달')
    if kind == 'inbox':
        item_id = mail_id
    elif kind == 'mail':
        with db.SessionLocal() as s:
            a = MailAttachment(mail_id=mail_id, filename='검토안.txt', doc_key='검토안', text=text)
            s.add(a)
            s.commit()
            item_id = a.id
    else:
        t = store.create_task('검토')
        item_id = store.add_reference(t['id'], 'note', title='검토안', note=text)['id']
    _index_all()
    hits = embed.search('인사 발령', kinds=(kind,), with_passages=True)
    assert len(hits) == 1 and hits[0]['id'] == item_id
    assert hits[0]['passage_offset'] > 3000
    assert '보직 변경' in hits[0]['passage']


def test_tail_only_edit_invalidates_index_and_keeps_all_original_text(fresh_db):
    from services.db import InboundMail, EmbeddingPassage
    prefix = '일반 검토 내용\n' * 900
    mid = _inbound('검토안', prefix + '보직 변경')
    _index_all()
    assert embed.search('인사 발령', kinds=('inbox',))
    with db.SessionLocal() as s:
        s.get(InboundMail, mid).body = prefix + '해외 방문'
        s.commit()
    assert embed.scan() == 1
    assert embed.coverage()['inbox']['pending'] == 1
    _index_all()
    assert embed.search('인사 발령', kinds=('inbox',)) == []
    assert embed.search('출장', kinds=('inbox',))[0]['id'] == mid
    with db.SessionLocal() as s:
        parts = list(s.scalars(select(EmbeddingPassage).order_by(EmbeddingPassage.position)))
        assert parts[0].start_offset == 0
        assert parts[-1].content.endswith('해외 방문')
        for left, right in zip(parts, parts[1:]):
            assert left.start_offset + len(left.content) >= right.start_offset


def test_semantic_date_and_exclusion_are_applied_before_top_k(fresh_db):
    from services import mailbox
    for i in range(35):
        _inbound(f'예전 안내 {i}', '보직 변경', mail_date='2020-01-01')
    current = _inbound('이번 안내', '보직 변경', mail_date='2026-11-01')
    _index_all()
    found = mailbox.similar_mails('인사 발령', limit=1, date_from='2026-01-01')
    assert [m['id'] for m in found] == [current]
    assert '보직 변경' in found[0]['matched_passage']
    old = mailbox.similar_mails('인사 발령', limit=1, exclude={current}, date_to='2020-12-31')
    assert len(old) == 1 and old[0]['id'] != current


def test_long_document_passages_do_not_crowd_out_other_sources(fresh_db):
    first = _inbound('출장 계획', '해외 방문\n' * 3000)
    second = _inbound('출장 안내', '해외 방문')
    _index_all()
    assert {h['id'] for h in embed.search('출장', kinds=('inbox',), limit=2)} == {first, second}


def test_failed_refresh_preserves_previous_index_and_retries(fresh_db, monkeypatch):
    from services.db import EmbeddingPassage
    t = store.create_task('검토')
    h = store.add_history(t['id'], '해외 방문')
    _index_all()
    with db.SessionLocal() as s:
        before = s.scalar(select(Embedding)).text_hash
        passages_before = [(p.id, p.content, p.vector) for p in s.scalars(select(EmbeddingPassage))]
    store.update_history(h['id'], content='보직 변경')
    embed.scan()
    original_post = embed.requests.post
    monkeypatch.setattr(embed.requests, 'post', lambda *a, **k: FakeResp({'detail': 'down'}, 503))
    with pytest.raises(embed.EmbedError):
        embed.index_pending()
    with db.SessionLocal() as s:
        assert s.scalar(select(Embedding)).text_hash == before
        assert [(p.id, p.content, p.vector) for p in s.scalars(select(EmbeddingPassage))] == passages_before
    assert h['id'] in embed._stale['history']
    monkeypatch.setattr(embed.requests, 'post', original_post)
    assert embed.index_pending() == 1
    assert embed.search('인사 발령')[0]['id'] == h['id']


def test_legacy_vectors_remain_searchable_then_upgrade(fresh_db):
    import numpy as np
    from services.db import EmbeddingPassage
    mid = _inbound('기존 자료', '보직 변경')
    vector = np.array(_vec('보직 변경'), dtype=np.float32)
    vector /= np.linalg.norm(vector)
    with db.SessionLocal() as s:
        s.add(Embedding(kind='inbox', item_id=mid, model=embed.model_name(), text_hash='legacy',
                        dim=4, vector=vector.tobytes()))
        s.commit()
    assert embed.search('인사 발령', kinds=('inbox',))[0]['id'] == mid
    assert embed.coverage()['inbox']['pending'] == 1
    assert embed.index_pending() == 1
    with db.SessionLocal() as s:
        assert s.query(Embedding).count() == 1 and s.query(EmbeddingPassage).count() == 1
    assert embed.coverage()['inbox']['pending'] == 0


def test_deleted_source_is_hidden_before_scan_and_passages_are_removed(fresh_db):
    from services.db import EmbeddingPassage
    t = store.create_task('검토')
    h = store.add_history(t['id'], '보직 변경')
    _index_all()
    assert embed.search('인사 발령')
    store.delete_history(h['id'])
    assert embed.search('인사 발령') == []
    embed.scan()
    with db.SessionLocal() as s:
        assert s.query(Embedding).count() == s.query(EmbeddingPassage).count() == 0


def test_bulk_builder_reads_existing_files_and_is_resumable(fresh_db, capsys):
    from scripts import build_embeddings
    t = store.create_task('검토')
    ref = store.add_reference(t['id'], 'file', file_name='검토안.txt', file_bytes=('가' * 8000 + '보직 변경').encode())
    assert build_embeddings.main(['--kinds', 'ref', '--batch-size', '1']) == 0
    assert embed.search('인사 발령', kinds=('ref',))[0]['id'] == ref['id']
    count = len(fresh_db)
    assert build_embeddings.main(['--kinds', 'ref']) == 0
    assert len(fresh_db) == count  # 같은 원본을 다시 API 로 보내지 않는다
    capsys.readouterr()
    assert build_embeddings.main(['--status', '--json']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['ref']['indexed'] == 1 and report['ref']['passages'] > 1


def test_history_filters_are_applied_before_vector_candidate_limit(fresh_db):
    t = store.create_task('검토')
    for i in range(35):
        store.add_history(t['id'], '보직 변경', author='이전 담당자', occurred_at='2020-01-01')
    h = store.add_history(t['id'], '보직 변경', author='현재 담당자', entry_type='결정', occurred_at='2026-11-01')
    _index_all()
    found = embed.search('인사 발령', kinds=('history',), limit=1,
                         filters={'date_from': '2026-01-01', 'author': '현재 담당자', 'entry_types': ['결정']})
    assert [row['id'] for row in found] == [h['id']]


def test_exact_body_match_survives_latest_200_cap(fresh_db):
    t = store.create_task('조직개편')
    h = store.add_history(t['id'], '조직개편 최종 승인 근거', title='조직개편 최종 승인', occurred_at='2020-01-01')
    for i in range(205):
        store.add_history(t['id'], f'일반 진행 메모 {i}', occurred_at='2026-11-01')
    rows = store.search_history('조직개편')
    assert len(rows) == 200 and rows[0]['id'] == h['id']


def test_hybrid_ranking_surfaces_semantic_match_among_many_direct_hits(fresh_db, monkeypatch):
    monkeypatch.setattr(embed, '_started', True)
    import app  # noqa: F401
    from pages.search import merge_results
    rows = merge_results([{'id': i} for i in range(200)], [{'id': 999, 'score': 0.95}], [])
    assert next(i for i, row in enumerate(rows) if row['id'] == 999) < 5


def test_mail_glossary_and_literal_wildcards(fresh_db):
    from services import glossary, mailbox
    glossary.save_all([{'term': 'SAIT', 'synonyms': ['종기원']}])
    mid = _inbound('SAIT 검토', '검토 보고')
    literal = _inbound('v_2 검토', '진행률 50%')
    assert [m['id'] for m in mailbox.list_mails(query='종기원')] == [mid]
    assert [m['id'] for m in mailbox.list_mails(query='_')] == [literal]
    t = store.create_task('검토')
    h = store.add_history(t['id'], 'SAIT_v2 진행률 50%')
    store.add_history(t['id'], 'SAIT 검토')
    assert [row['id'] for row in store.search_history('_')] == [h['id']]
    assert [row['id'] for row in store.search_history('sait_v2')] == [h['id']]


def test_document_dates_apply_to_keyword_and_semantic_search(fresh_db):
    from datetime import datetime
    from services import doc_summary
    from services.db import MailAttachment, Reference
    old = _inbound('이전 자료', '자료 전달', mail_date='2020-01-01')
    current = _inbound('최근 자료', '자료 전달', mail_date='2026-11-01')
    with db.SessionLocal() as s:
        s.add_all([MailAttachment(mail_id=mid, filename=f'예산{mid}.txt', doc_key=str(mid), text='예산 검토')
                   for mid in (old, current)])
        s.add_all([Reference(kind='note', title='예산', note='비용 검토', created_at=datetime(year, 1, 1))
                   for year in (2020, 2026)])
        s.commit()
    _index_all()
    docs = doc_summary.search('예산', date_from='2026-01-01')
    assert len(docs) == 1 and docs[0]['mail_id'] == current
    hits = embed.search('집행', kinds=('mail', 'ref'), filters={'date_from': '2026-01-01'})
    assert len(hits) == 2 and {h['kind'] for h in hits} == {'mail', 'ref'}


def test_change_during_api_call_is_not_published_as_current_index(fresh_db, monkeypatch):
    from services.db import InboundMail
    mid = _inbound('검토', '보직 변경')
    post = embed.requests.post

    def change_then_reply(*args, **kwargs):
        with db.SessionLocal() as s:
            s.get(InboundMail, mid).body = '해외 방문'
            s.commit()
        return post(*args, **kwargs)

    monkeypatch.setattr(embed.requests, 'post', change_then_reply)
    assert embed.index_pending() == 0
    assert embed.coverage()['inbox']['pending'] == 1
    monkeypatch.setattr(embed.requests, 'post', post)
    assert embed.index_pending() == 1
    assert embed.search('출장', kinds=('inbox',))[0]['id'] == mid


def test_invalid_vector_does_not_replace_previous_index(fresh_db, monkeypatch):
    _inbound('검토', '보직 변경')
    monkeypatch.setattr(embed.requests, 'post', lambda *a, **k: FakeResp({'data': [{'index': 0, 'embedding': [0, 0, 0]}]}))
    with pytest.raises(embed.EmbedError, match='유효하지 않은'):
        embed.index_pending()
    assert embed.status()['indexed'] == 0
