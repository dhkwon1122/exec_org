"""별도 명령 없이 기존 파일을 읽고 색인하며, 실패와 재시도 상태를 웹 워커 사이에 공유한다."""
import json
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from services import db, embed, search_index, store
from services.db import InboundMail, MailAttachment, Reference, SearchIndexIssue
from tests.test_embed import FakeResp, _vec


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DATA_DIR', str(tmp_path))
    monkeypatch.setattr(db, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    db.configure('sqlite:///' + str(tmp_path / 'index.db'))
    monkeypatch.setenv('EMBED_BASE_URL', 'http://embed.local')
    monkeypatch.delenv('EMBED_MODEL', raising=False)
    monkeypatch.delenv('EMBED_MIN_SCORE', raising=False)
    monkeypatch.setattr(embed, '_stale', {kind: set() for kind in embed.KINDS})
    monkeypatch.setattr(embed, '_last_scan', 0)
    monkeypatch.setattr(embed, '_matrix', {})
    monkeypatch.setattr(embed, '_queries', {})
    monkeypatch.setattr(embed, '_started', True)
    monkeypatch.setenv('MORNING_DIGEST_WORKER', '0')
    monkeypatch.setenv('DOC_SUMMARY_IDLE_MINUTES', '0')
    monkeypatch.delenv('LLM_API_URL', raising=False)
    monkeypatch.delenv('LLM2_API_URL', raising=False)
    monkeypatch.setattr(embed.requests, 'post', lambda url, json=None, **k: FakeResp({'data': [
        {'index': i, 'embedding': _vec(text)} for i, text in enumerate(json['input'])]}))
    return tmp_path


def _attachment(tmp_path, name='보직.txt', content='보직 변경', missing=False):
    path = tmp_path / 'uploads' / name
    path.parent.mkdir(exist_ok=True)
    if not missing:
        path.write_text(content)
    with db.SessionLocal() as s:
        m = InboundMail(uidl=name, subject=name, body='자료 전달', mail_date='2026-11-01')
        s.add(m)
        s.flush()
        a = MailAttachment(mail_id=m.id, filename=name, file_path=name, doc_key=name)
        s.add(a)
        s.commit()
        return a.id


def _reference(name, content):
    task = store.create_task('운영')
    return store.add_reference(task['id'], 'file', file_name=name, file_bytes=content.encode())['id']


def test_background_step_prepares_existing_mail_and_reference_files(fresh_db):
    attachment_id = _attachment(fresh_db, content='일반 내용\n' * 900 + '보직 변경')
    reference_id = _reference('검토.txt', '일반 내용\n' * 900 + '해외 방문')
    assert embed.step()
    with db.SessionLocal() as s:
        assert s.get(MailAttachment, attachment_id).text.endswith('보직 변경')
        assert s.get(Reference, reference_id).text.endswith('해외 방문')
    assert embed.search('인사 발령', kinds=('mail',))[0]['id'] == attachment_id
    assert embed.search('출장', kinds=('ref',))[0]['id'] == reference_id
    state = search_index.overview()
    assert state['files_ready'] == state['files_total'] == 2
    assert state['failed'] == state['pending_files'] == 0
    assert not embed.step()  # 완료된 원본은 다시 처리하지 않는다


def test_one_bad_file_does_not_stop_other_files_and_failure_survives_restart(fresh_db):
    _attachment(fresh_db, name='읽을수없는.png')
    ref_id = _reference('검토.txt', '해외 방문')
    assert embed.step()
    assert embed.search('출장', kinds=('ref',))[0]['id'] == ref_id
    state = search_index.overview()
    assert state['failed'] == 1 and state['issues'][0]['title'] == '읽을수없는.png'
    assert state['issues'][0]['retry_at'] == ''
    db.configure('sqlite:///' + str(fresh_db / 'index.db'))
    assert search_index.overview()['failed'] == 1
    assert search_index.prepare_texts()['read'] == 0


def test_missing_file_retries_automatically_and_clears_error_on_recovery(fresh_db):
    aid = _attachment(fresh_db, name='지연도착.txt', missing=True)
    now = datetime.now()
    assert search_index.prepare_texts(now=now) == {'read': 1, 'without_text': 1}
    assert search_index.prepare_texts(now=now + timedelta(seconds=59))['read'] == 0
    (fresh_db / 'uploads' / '지연도착.txt').write_text('보직 변경')
    assert search_index.prepare_texts(now=now + timedelta(seconds=61))['read'] == 1
    assert search_index.overview()['failed'] == 0
    with db.SessionLocal() as s:
        assert s.get(MailAttachment, aid).text == '보직 변경'


def test_screen_retry_persists_queue_without_calling_api_or_reading_file(fresh_db, monkeypatch):
    _attachment(fresh_db, name='지연도착.txt', missing=True)
    search_index.prepare_texts()
    token = search_index.retry_token()

    def forbidden(*args, **kwargs):
        raise AssertionError('화면 요청에서 본문 읽기·임베딩을 실행하면 안 된다')

    with monkeypatch.context() as patch:
        patch.setattr(search_index.doc_summary, 'read_text', forbidden)
        patch.setattr(embed.requests, 'post', forbidden)
        assert search_index.request_retry()
    assert search_index.retry_token() != token
    db.configure('sqlite:///' + str(fresh_db / 'index.db'))
    with db.SessionLocal() as s:
        issue = s.scalar(select(SearchIndexIssue))
        assert issue.attempts == 0 and issue.retry_at <= datetime.now()
    (fresh_db / 'uploads' / '지연도착.txt').write_text('보직 변경')
    assert embed.step()
    assert search_index.overview()['failed'] == 0


def test_server_failure_is_visible_and_retry_keeps_existing_vectors(fresh_db, monkeypatch):
    ref_id = _reference('검토.txt', '보직 변경')
    original_post = embed.requests.post
    monkeypatch.setattr(embed.requests, 'post', lambda *a, **k: FakeResp({}, status=503))
    with pytest.raises(embed.EmbedError):
        embed.step()
    state = search_index.overview()
    assert state['failed'] == 1 and state['issues'][0]['kind'] == 'server'
    assert state['files_ready'] == 1
    assert search_index.request_retry()
    monkeypatch.setattr(embed.requests, 'post', original_post)
    assert embed.step()
    assert search_index.overview()['failed'] == 0
    assert embed.search('인사 발령', kinds=('ref',))[0]['id'] == ref_id


def test_not_configured_does_not_prepare_or_claim_indexing(fresh_db, monkeypatch):
    _attachment(fresh_db)
    monkeypatch.delenv('EMBED_BASE_URL')
    assert not embed.step()
    assert not search_index.request_retry()
    state = search_index.overview()
    assert not state['configured'] and state['pending_files'] == 1
    assert state['files_ready'] == 0


def test_legacy_failed_file_gets_one_automatic_attempt_then_bounded_retries(fresh_db):
    aid = _attachment(fresh_db, name='누락.txt', missing=True)
    with db.SessionLocal() as s:
        s.get(MailAttachment, aid).text_at = datetime(2020, 1, 1)
        s.commit()
    now = datetime.now()
    for attempt in range(4):
        assert search_index.prepare_texts(now=now + timedelta(days=attempt))['read'] == 1
    assert search_index.prepare_texts(now=now + timedelta(days=10))['read'] == 0
    assert search_index.overview()['issues'][0]['attempts'] == 4


def test_failed_identical_copy_does_not_prevent_forced_reread(fresh_db):
    first = _attachment(fresh_db, name='첫파일.txt', missing=True)
    second = _attachment(fresh_db, name='두번째.txt', content='보직 변경')
    with db.SessionLocal() as s:
        for aid in (first, second):
            s.get(MailAttachment, aid).sha256 = 'same-hash'
        s.commit()
    result = search_index.prepare_texts(limit=8)
    assert result['read'] == 2 and result['without_text'] == 1
    with db.SessionLocal() as s:
        assert s.get(MailAttachment, second).text == '보직 변경'


def test_deleted_reference_error_is_hidden_then_pruned(fresh_db):
    rid = _reference('읽을수없는.png', '파일')
    search_index.prepare_texts()
    assert search_index.overview()['failed'] == 1
    with db.SessionLocal() as s:
        r = s.get(Reference, rid)
        tid = r.task_id
    store.delete_task(tid)
    assert search_index.overview()['failed'] == 0
    search_index.prepare_texts()
    with db.SessionLocal() as s:
        assert s.query(SearchIndexIssue).count() == 0


def test_retry_wakes_long_backoff_from_another_worker(fresh_db):
    token = search_index.retry_token()
    search_index.request_retry()
    start = time.monotonic()
    search_index.wait_for_retry(1800, token)
    assert time.monotonic() - start < 1


def test_status_widget_shows_progress_and_queues_retry(fresh_db, monkeypatch):
    import app  # noqa: F401 — 페이지·콜백 등록
    from components import search_index_status as widget
    _attachment(fresh_db, name='읽기불가.png')
    embed.step()
    monkeypatch.setattr(widget, 'ctx', SimpleNamespace(triggered_id={'type': 'index-retry', 'scope': 'search'}))
    body, disabled, notice, failure_title, failures, _ = widget.refresh(0, 1)
    text = json.dumps([body, failure_title, failures],
                      default=lambda x: x.to_plotly_json() if hasattr(x, 'to_plotly_json') else str(x), ensure_ascii=False)
    assert '실패 내역 1건' in text and '검색 색인' in text
    assert not disabled and '요청했습니다' in notice
