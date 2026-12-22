"""예약 메일: 실제 네트워크 없이 시간·범위·동시 실행·실패 이력을 검증한다."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import threading

import pytest
import requests

from services import db, morning_digest as digest, outbox, store
from services.db import HistoryEntry, Task


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    db.configure('sqlite:///' + str(tmp_path / 'digest.db'))
    monkeypatch.setenv('TZ', 'Asia/Seoul')
    monkeypatch.setenv('MORNING_DIGEST_WORKER', '0')
    for k, v in {
        'MAIL_API_URL': 'https://mail.example',
        'MAIL_TOKEN': 'fake',
        'MAIL_SYSTEM_ID': 'fake',
        'MAIL_FROM': 'from@example.com',
    }.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(
        requests, 'post', lambda *a, **kw: pytest.fail('실제 메일 API 호출 금지')
    )


def config(**values):
    return dict(
        recipients='a@example.com, b@example.com',
        enabled=True,
        send_time='07:00',
        timezone='Asia/Seoul',
        weekdays_only=False,
        app_url='https://work.example',
        **values,
    )


def utc(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def saved_before_send_time(monkeypatch):
    """기존 테스트의 설정 저장 시각을 첫 발송일(한국 11/16 월) 오전 6시로 고정한다."""
    original = digest.save
    monkeypatch.setattr(digest, 'save', lambda values, by='', now=None:
                        original(values, by, now or utc('2026-11-15T21:00:00')))


def test_defaults_and_validation(monkeypatch):
    assert not digest.settings()['enabled']
    assert digest.settings()['send_time'] == '07:00'
    for field, value in [
        ('recipients', 'bad-address'),
        ('send_time', '7:00'),
        ('send_time', '25:00'),
        ('timezone', 'unknown'),
        ('app_url', 'javascript:alert(1)'),
        ('app_url', 'https://u:p@example.com'),
        ('app_url', 'https://example.com?q=1'),
    ]:
        values = config()
        values[field] = value
        with pytest.raises(ValueError):
            digest.save(values)
    values = config()
    values['recipients'] = ''
    with pytest.raises(ValueError):
        digest.save(values)
    monkeypatch.delenv('MAIL_TOKEN')
    with pytest.raises(ValueError, match='메일 API'):
        digest.save(config())
    values = config()
    values['enabled'] = False
    assert not digest.save(values, '담당자')['enabled']
    assert digest.settings()['updated_by'] == '담당자'
    with pytest.raises(ValueError):
        digest.preview(config={**values, 'app_url': 'javascript:alert(1)'})


def test_yesterday_progress_today_work_all_owners_and_escape():
    t = store.create_task(
        '오늘 마감 <script>alert(1)</script>', owner='다른 담당', due_date='2026-11-16'
    )
    store.create_task(
        '오늘 시작 겸 지난 마감', start_date='2026-11-16', due_date='2026-11-14'
    )
    store.create_task('지난 마감 미완료', due_date='2026-11-13')
    store.create_task('다음 주 업무', due_date='2026-11-23')
    store.create_task('기간 밖 업무', due_date='2026-11-24')
    completed = store.create_task('전날 완료한 업무')
    deleted = store.create_task('휴지통 업무', due_date='2026-11-16')
    old = store.add_history(
        t['id'], '나중에 입력한 이전 회의', occurred_at='2026-11-01'
    )
    late = store.add_history(
        t['id'], '전날 입력이지만 미래 일자', occurred_at='2026-12-01'
    )
    yesterday = store.add_history(t['id'], '전날 회의 내용', occurred_at='2026-11-15')
    hidden = store.add_history(t['id'], '휴지통 기록', occurred_at='2026-11-15')
    with db.transaction() as s:
        for h in s.query(HistoryEntry).all():
            h.created_at = datetime(2026, 10, 1)
            h.updated_at = datetime(2026, 10, 1)
        s.get(HistoryEntry, old['id']).updated_at = datetime(2026, 11, 15, 23, 59)
        s.get(HistoryEntry, late['id']).created_at = datetime(2026, 11, 15)
        s.get(HistoryEntry, hidden['id']).deleted_at = datetime(2026, 11, 15)
        done = s.get(Task, completed['id'])
        done.status = '완료'
        done.done_at = datetime(2026, 11, 15, 23, 59)
        s.get(Task, deleted['id']).deleted_at = datetime(2026, 11, 15)
    message = digest.preview('2026-11-16', config())
    text, html = message['text'], message['table_html']
    for title in (
        '다른 담당',
        '오늘 시작 겸 지난 마감',
        '지난 마감 미완료',
        '다음 주 업무',
        '전날 완료한 업무',
        '나중에 입력한 이전 회의',
        '전날 입력이지만 미래 일자',
        '전날 회의 내용',
        '기록 일자 2026-11-01',
    ):
        assert title in text
    for title in ('휴지통 업무', '휴지통 기록', '기간 밖 업무'):
        assert title not in text
    lists = text[text.index('마감이 지난 미완료 업무\n'):]  # 브리핑 아래 목록에서는 한 번만
    assert lists.count('오늘 시작 겸 지난 마감') == 1
    assert '<script>' not in html and '&lt;script&gt;' in html
    assert f'https://work.example/history/{yesterday["id"]}' in html
    assert f'https://work.example/task/{t["id"]}' in html


def test_truncation_is_explicit(monkeypatch):
    monkeypatch.setattr(digest, 'LIMIT', 2)
    for i in range(3):
        store.create_task(f'오늘{i}', due_date='2026-11-16')
    text = digest.preview('2026-11-16', config())['text']
    lists = text[text.index('마감이 지난 미완료 업무\n'):]
    assert '표시 한도 2건' in lists and '오늘2' not in lists


def test_timezone_window_handles_dst(monkeypatch):
    monkeypatch.setenv('TZ', 'UTC')
    begin, end = digest._wall_window(date(2026, 11, 1), 'America/New_York')
    assert (end - begin).total_seconds() == 25 * 3600
    assert begin == datetime(2026, 11, 1, 4)


def test_due_boundary_restart_catchup_weekends_and_next_day(monkeypatch):
    digest.save(config())
    sent = []
    monkeypatch.setattr(
        outbox, 'send', lambda *a, **kw: sent.append((a, kw)) or {'id': len(sent)}
    )
    assert not digest.dispatch_due(utc('2026-11-15T21:59:59'))  # 한국 월요일 06:59
    assert digest.dispatch_due(utc('2026-11-15T22:00:00'))
    assert not digest.dispatch_due(utc('2026-11-16T09:00:00'))  # 재시작해도 당일 1회
    assert digest.dispatch_due(utc('2026-11-17T03:00:00'))  # 당일 12시 복구 시 당일분
    assert len(sent) == 2 and sent[0][0][0] == 'a@example.com, b@example.com'
    assert sent[0][1]['related_kind'] == 'morning_digest'
    values = config()
    values['weekdays_only'] = True
    digest.save(values)
    assert not digest.dispatch_due(utc('2026-11-21T00:00:00'))  # 토요일
    assert digest.deliveries()[0]['status'] == 'sent'
    with pytest.raises(ValueError):
        digest.dispatch_due(datetime(2026, 11, 18, 7))


def test_multiple_workers_claim_only_one_attempt(monkeypatch):
    digest.save(config())
    barrier = threading.Barrier(2)
    original = digest.settings
    local = threading.local()

    def synchronized_settings():
        values = original()
        if not getattr(local, 'loaded', False):
            local.loaded = True
            barrier.wait(timeout=5)
        return values

    monkeypatch.setattr(digest, 'settings', synchronized_settings)
    sent = []
    monkeypatch.setattr(outbox, 'send', lambda *a, **kw: sent.append(a) or {'id': 1})
    with ThreadPoolExecutor(2) as executor:
        results = list(
            executor.map(digest.dispatch_due, [utc('2026-11-15T22:00:00')] * 2)
        )
    assert sorted(results) == [False, True] and len(sent) == 1


def test_failure_records_outbox_and_does_not_retry(monkeypatch):
    digest.save(config())
    calls = []

    def fail(*a, **kw):
        calls.append(1)
        raise requests.exceptions.Timeout('response timeout')

    monkeypatch.setattr(requests, 'post', fail)
    assert digest.dispatch_due(utc('2026-11-15T22:00:00'))
    assert not digest.dispatch_due(utc('2026-11-16T03:00:00'))
    assert len(calls) == 1
    row = digest.deliveries()[0]
    assert row['status'] == 'failed' and row['outbound_id']
    assert outbox.list_sent()[0]['status'] == 'failed'


def test_settings_changed_during_generation_prevents_send(monkeypatch):
    digest.save(config())
    original = digest.preview

    def change(day, values):
        values = {**values, 'enabled': False}
        digest.save(values)
        return original(day, values)

    monkeypatch.setattr(digest, 'preview', change)
    monkeypatch.setattr(
        outbox, 'send', lambda *a, **kw: pytest.fail('설정 변경 후 발송 금지')
    )
    assert digest.dispatch_due(utc('2026-11-15T22:00:00'))
    assert digest.deliveries()[0]['status'] == 'failed'


def test_enable_after_send_time_starts_next_day(monkeypatch):
    sent = []
    monkeypatch.setattr(outbox, 'send', lambda *a, **kw: sent.append(a) or {'id': 1})
    saved = digest.save(config(), now=utc('2026-11-16T06:00:00'))  # 한국 15:00 에 켬
    assert saved['active_from'] == '2026-11-17'
    assert not digest.dispatch_due(utc('2026-11-16T06:00:30')) and not sent
    assert digest.dispatch_due(utc('2026-11-16T22:00:00')) and len(sent) == 1  # 다음 날 07:00
    # 켜진 채로 수신자만 바꾸면 시작일은 그대로, 발송 시각을 지난 시각으로 바꾸면 다음 날부터
    values = config()
    values['recipients'] = 'c@example.com'
    assert digest.save(values, now=utc('2026-11-17T06:00:00'))['active_from'] == '2026-11-17'
    values['send_time'] = '09:00'
    assert digest.save(values, now=utc('2026-11-17T06:00:00'))['active_from'] == '2026-11-18'


def test_enable_before_send_time_starts_same_day():
    assert digest.save(config(), now=utc('2026-11-15T20:00:00'))['active_from'] == '2026-11-16'


def test_bookkeeping_change_during_generation_still_sends(monkeypatch):
    digest.save(config())
    original = digest.preview

    def touch(day, values):
        digest.save(values, '다른 담당자')  # 같은 설정을 다른 사람이 다시 저장
        return original(day, values)

    monkeypatch.setattr(digest, 'preview', touch)
    sent = []
    monkeypatch.setattr(outbox, 'send', lambda *a, **kw: sent.append(a) or {'id': 1})
    assert digest.dispatch_due(utc('2026-11-15T22:00:00'))
    assert digest.deliveries()[0]['status'] == 'sent' and len(sent) == 1


def test_worker_starts_without_mail_settings(monkeypatch):
    started = []
    monkeypatch.setenv('MORNING_DIGEST_WORKER', '1')
    monkeypatch.delenv('MAIL_TOKEN')
    monkeypatch.setattr(digest, '_started', False)
    monkeypatch.setattr(digest.threading, 'Thread',
                        lambda **kw: type('T', (), {'start': lambda self: started.append(kw['name'])})())
    assert digest.start() and started == ['morning-digest']
    assert not digest.dispatch_due(utc('2026-11-15T22:00:00'))  # 메일 설정 전에는 보내지 않음


def test_delivery_times_use_local_wall_clock(monkeypatch):
    digest.save(config())
    monkeypatch.setattr(outbox, 'send', lambda *a, **kw: {'id': 1})
    before = db._now()  # 다른 표와 같은 로컬 벽시계
    digest.dispatch_due(utc('2026-11-15T22:00:00'))
    with db.SessionLocal() as s:
        row = s.get(db.MorningDigestDelivery, '2026-11-16')
    assert abs((row.started_at - before).total_seconds()) < 60
    assert abs((row.finished_at - before).total_seconds()) < 60


def _one_task(**kw):
    with db.transaction() as s:
        s.add(Task(id=1, title='예산안 회신', status='진행', due_date='2026-11-16', owner='김담당', **kw))


def test_briefing_covers_overdue_soon_important_in_urgency_order(monkeypatch):
    from services import llm
    monkeypatch.setattr(llm, 'is_configured', lambda: False)
    late = store.create_task('지난 마감 보고', due_date='2026-11-10', owner='이담당')
    soon = store.create_task('다음 주 행사', due_date='2026-11-20')
    imp = store.create_task('장기 과제', due_date='2026-12-30')
    store.update_task(imp['id'], important=True)
    store.create_task('먼 업무', due_date='2026-12-30')
    store.add_history(late['id'], '초안 작성 완료', occurred_at='2026-11-14')
    msg = digest.preview(date(2026, 11, 16), config())
    b = msg['briefing']
    assert msg['focus_ids'] == [late['id'], imp['id'], soon['id']]
    assert f"#{late['id']} 지난 마감 보고 [마감 6일 지남]" in b and '초안 작성 완료' in b
    assert '[중요]' in b and '[마감 D-4]' in b and '먼 업무' not in b
    assert '진행 기록 없음' in b  # 기록 없는 업무는 확인 필요
    assert msg['subject'].startswith('[업무 브리핑] 2026-11-16 · 마감 지남 1 · 7일 내 마감 1 · 중요 1')
    h = msg['table_html']
    assert h.index('업무별 진행 브리핑') < h.index('마감이 지난 미완료 업무') < h.index('전날 진행·입력·수정한 기록')
    assert f'<a href="https://work.example/task/{late["id"]}">#{late["id"]}' in h
    assert '★ 장기 과제' in msg['text']


def test_ai_briefing_gets_task_facts_and_sent_on_top(monkeypatch):
    from services import llm
    _one_task(important=True)
    store.add_history(1, '실무 협의', occurred_at='2026-11-13')
    seen = {}
    monkeypatch.setattr(llm, 'is_configured', lambda: True)
    monkeypatch.setattr(llm, 'chat', lambda system, user: seen.setdefault('user', user) and
                        '## 한눈에\n- 예산안 회신 오늘 마감\n## #1 예산안 회신 [오늘 마감 · 중요]\n- 진행: 협의 <완료>')
    msg = digest.preview(date(2026, 11, 16), config())
    assert '## #1 예산안 회신 [오늘 마감 · 중요]' in seen['user'] and '실무 협의' in seen['user']
    assert '마지막 기록 3일 전' in seen['user']
    h = msg['table_html']
    assert '업무별 진행 브리핑 (AI)' in h and '<li>진행: 협의 &lt;완료&gt;</li>' in h
    assert '<a href="https://work.example/task/1">#1 예산안 회신' in h
    plain = digest.preview(date(2026, 11, 16), config(ai_summary=False))
    assert plain['ai_summary'] == '' and '- 진행: ' in plain['briefing']


def test_ai_failure_falls_back_to_plain_briefing_with_reason(monkeypatch):
    from services import llm
    _one_task()
    monkeypatch.setattr(llm, 'is_configured', lambda: True)

    def boom(system, user):
        raise llm.LLMError('LLM 응답이 비어 있습니다 — 답이 길이 한도에서 잘렸습니다 (현재 설정 LLM_MAX_TOKENS=512).')
    monkeypatch.setattr(llm, 'chat', boom)
    msg = digest.preview(date(2026, 11, 16), config())
    assert msg['ai_summary'] == '' and 'LLM_MAX_TOKENS=512' in msg['ai_error']
    assert 'AI 브리핑을 만들지 못해' in msg['table_html'] and '#1 예산안 회신 [오늘 마감]' in msg['briefing']


def test_important_flag_toggles_and_is_logged():
    t = store.create_task('보고서')
    assert store.get_task(t['id'])['important'] is False
    store.update_task(t['id'], author='나', important=True)
    assert store.get_task(t['id'])['important'] is True
    store.update_task(t['id'], author='나', important=False)
    with db.SessionLocal() as s:
        logs = [h.content for h in s.query(HistoryEntry).filter_by(task_id=t['id'])]
    assert any('중요 업무로 표시' in c for c in logs) and any('중요 표시 해제' in c for c in logs)


def test_ai_summary_setting_saved_and_defaults_on():
    assert digest.settings()['ai_summary'] is True
    assert digest.save(config(ai_summary=False))['ai_summary'] is False
    assert digest.save(config(ai_summary=True))['ai_summary'] is True
