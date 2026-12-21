import json
from datetime import datetime
from email.message import EmailMessage

import pytest

from services import absences, db, llm, mailbox, schedules, store


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    monkeypatch.setattr(db, 'DATA_DIR', str(tmp_path))
    monkeypatch.setattr(mailbox, '_STATUS_FILE', str(tmp_path / 'st.json'))
    db.configure('sqlite:///' + str(tmp_path / 'test.db'))
    monkeypatch.setattr(llm, 'is_configured', lambda: False)
    for k, v in {'MAIL_POP3_HOST': 'pop.example', 'MAIL_POP3_USER': 'me', 'MAIL_SINCE_DAYS': '0',
                 'MAIL_MAX_PER_RUN': '50'}.items():
        monkeypatch.setenv(k, v)
    yield


SCHEDULE_HTML = """<p>원장님 일정입니다.</p><table><tr><th>일자</th><th>시간</th><th>일정</th><th>장소</th></tr>
<tr><td>10/27(화)</td><td>09:00~10:00</td><td>주간 임원회의</td><td>본관</td></tr>
<tr><td>10/28(수)</td><td>14:00</td><td>AI센터 보고</td><td>원장실</td></tr></table>"""


def _mail(subject, sender, html=None, text=None, date='Fri, 23 Oct 2026 17:10:00 +0900', mid='<1@x>') -> bytes:
    m = EmailMessage()
    m['Subject'], m['From'], m['Date'], m['Message-ID'] = subject, sender, date, mid
    m.set_content(text or 'plain')
    if html:
        m.add_alternative(html, subtype='html')
    return m.as_bytes()


class FakePOP:
    def __init__(self, mails):
        self.mails, self.deleted, self.quit_called = mails, [], False

    def uidl(self):
        return b'+OK', [f'{i + 1} uid-{i + 1}'.encode() for i in range(len(self.mails))], 0

    def retr(self, n):
        return b'+OK', self.mails[n - 1].split(b'\n'), 0

    def dele(self, n):
        self.deleted.append(n)

    def quit(self):
        self.quit_called = True


def test_rules_auto_apply_schedule_and_task_and_ignore():
    parent = store.create_task('비서실 요청 처리')
    mailbox.save_rule({'field': 'sender', 'pattern': 'secretary@', 'action': 'schedule', 'auto': True})
    mailbox.save_rule({'field': 'subject', 'pattern': '[자료요청]', 'action': 'task', 'auto': True,
                       'parent_task_id': parent['id']})
    mailbox.save_rule({'field': 'subject', 'pattern': '뉴스레터', 'action': 'ignore'})
    pop = FakePOP([
        _mail('원장님 주간 일정', '비서실 <secretary@x.com>', SCHEDULE_HTML, mid='<a@x>'),
        _mail('[자료요청] 3분기 실적 자료 제출', '기획팀 <plan@x.com>', text='금요일까지 실적 자료 부탁드립니다', mid='<b@x>'),
        _mail('주간 뉴스레터', 'news@x.com', text='소식', mid='<c@x>'),
    ])
    r = mailbox.fetch_new(connect=lambda cfg: pop)
    assert r == {'new': 3, 'skipped': 0, 'processed': 3} and pop.quit_called and pop.deleted == []
    by_subject = {m['subject']: m for m in mailbox.list_mails()}
    sch = by_subject['원장님 주간 일정']
    assert (sch['status'], sch['kind']) == ('auto', 'schedule') and '새 일정 2건' in sch['reason']
    assert [e['title'] for e in schedules.list_range('2026-10-27', '2026-10-28')] == ['주간 임원회의', 'AI센터 보고']
    task = by_subject['[자료요청] 3분기 실적 자료 제출']
    assert task['status'] == 'auto' and len(task['task_ids']) == 1
    made = store.get_task(task['task_ids'][0])
    assert made['parent_id'] == parent['id'] and made['title'] == '[자료요청] 3분기 실적 자료 제출'
    hist = store.list_history(made['id'])
    assert any(h['entry_type'] == '요청' and '금요일까지 실적 자료' in h['content'] for h in hist)
    assert by_subject['주간 뉴스레터']['status'] == 'ignored'
    # 다시 가져와도 같은 메일은 또 처리하지 않는다
    assert mailbox.fetch_new(connect=lambda cfg: pop)['new'] == 0


def test_unmatched_mail_gets_ai_recommendation_then_review(monkeypatch):
    def fake_chat(system, user, temperature=0.2):
        if '임원조직 담당자의 메일' in system:
            return json.dumps({'kind': 'both', 'reason': '일정 안내와 자료 요청이 함께 있음',
                               'tasks': [{'title': '보고 자료 준비하기', 'due': '2026-10-27', 'assignee': ''},
                                         {'title': 'bad', 'due': 'x'}]})
        return json.dumps({'events': [{'date': '2026-10-28', 'start_time': '14:00', 'title': 'AI센터 보고'}]})
    monkeypatch.setattr(llm, 'is_configured', lambda: True)
    monkeypatch.setattr(llm, 'chat', fake_chat)
    pop = FakePOP([_mail('보고 일정 및 자료 요청', '김팀장 <kim@x.com>',
                         text='10/28 14:00 원장님께 AI센터 보고가 있습니다. 월요일까지 자료 준비 부탁드립니다.')])
    mailbox.fetch_new(connect=lambda cfg: pop)
    m = mailbox.list_mails(['review'])[0]
    assert m['kind'] == 'both' and m['schedule_import_id'] and m['suggestion']['tasks'][1]['due'] == ''
    assert schedules.list_range('2026-10-01', '2026-10-31') == []  # 추천만 — 아직 반영 안 함
    imp = schedules.get_import(m['schedule_import_id'])
    r = mailbox.apply_review(m['id'], m['suggestion']['tasks'][:1], None, imp['events'], by='권동혁')
    assert r['tasks'] == 1 and r['added'] == 1
    m = mailbox.get_mail(m['id'])
    assert m['status'] == 'done' and m['handled_by'] == '권동혁'
    t = store.get_task(m['task_ids'][0])
    assert t['due_date'] == '2026-10-27' and t['source_mail_id'] == m['id']
    src = store.task_sources(t['id'])  # 업무 → 출처 메일
    assert src['mail']['id'] == m['id'] and '자료 준비' in src['mail']['body'] and src['history'] is None
    mailbox.reopen(m['id'])
    assert mailbox.get_mail(m['id'])['status'] == 'review'


def test_without_llm_guess_and_old_mail_skipped(monkeypatch):
    monkeypatch.setenv('MAIL_SINCE_DAYS', '30')
    monkeypatch.setenv('MAIL_MAX_PER_RUN', '2')
    pop = FakePOP([
        _mail('아주 옛 메일', 'a@x', text='x', date='Mon, 01 Jan 2024 09:00:00 +0900', mid='<0@x>'),
        _mail('옛 메일', 'a@x', text='x', date='Mon, 01 Jan 2024 09:00:00 +0900', mid='<1@x>'),
        _mail('원장님 일정', 'b@x', SCHEDULE_HTML, date=None or 'Fri, 23 Oct 2026 17:10:00 +0900', mid='<2@x>'),
    ])
    monkeypatch.setattr(mailbox, 'date', type('D', (), {'today': staticmethod(lambda: __import__('datetime').date(2026, 10, 25)),
                                                      'fromisoformat': staticmethod(__import__('datetime').date.fromisoformat)}))
    r = mailbox.fetch_new(connect=lambda cfg: pop)
    assert r == {'new': 1, 'skipped': 1, 'processed': 1}
    assert mailbox.fetch_new(connect=lambda cfg: pop) == {'new': 0, 'skipped': 1, 'processed': 0}
    m = mailbox.list_mails()[0]
    assert (m['subject'], m['kind'], m['status']) == ('원장님 일정', 'schedule', 'review')  # 일정표 → 일정 추천
    assert len(mailbox.list_mails()) == 1  # 건너뛴 메일은 목록에 안 보임


def test_fetch_limit_defers_fresh_mail_until_next_run(monkeypatch):
    monkeypatch.setenv('MAIL_MAX_PER_RUN', '2')
    pop = FakePOP([_mail(f'새 메일 {i}', 'a@x', text=f'원문 {i}', mid=f'<{i}@x>') for i in range(5)])
    runs = [mailbox.fetch_new(connect=lambda cfg: pop) for _ in range(4)]
    assert [r['new'] for r in runs] == [2, 2, 1, 0]
    assert sum(r['skipped'] for r in runs) == 0
    assert {m['body'].strip() for m in mailbox.list_mails()} == {f'원문 {i}' for i in range(5)}


def test_fetch_recovers_legacy_empty_skipped_mail_and_preserves_id():
    from services.db import InboundMail
    with db.SessionLocal() as s:
        stub = InboundMail(uidl='uid-1', status='skipped')
        s.add(stub)
        s.commit()
        original_id = stub.id
    pop = FakePOP([_mail('누락됐던 메일', 'a@x', text='보존할 원문')])
    assert mailbox.fetch_new(connect=lambda cfg: pop)['new'] == 1
    recovered = mailbox.get_mail(original_id)
    assert recovered['subject'] == '누락됐던 메일' and recovered['body'].strip() == '보존할 원문'
    assert recovered['status'] == 'review'
    assert mailbox.fetch_new(connect=lambda cfg: pop)['new'] == 0


def test_fetch_does_not_retry_mails_skipped_after_reading():
    from services.db import InboundMail
    with db.SessionLocal() as s:
        s.add(InboundMail(uidl='uid-1', status='skipped', subject='오래된 메일', mail_date='2020-01-01'))
        s.commit()

    class NoRead(FakePOP):
        def retr(self, n):
            pytest.fail('날짜를 확인하고 제외했던 메일은 다시 받지 않음')

    assert mailbox.fetch_new(connect=lambda cfg: NoRead([b'mail']))['new'] == 0


def _review_mail():
    mailbox.fetch_new(connect=lambda cfg: FakePOP([_mail('보고 자료 요청', 'a@x', text='보고서 준비')]))
    return mailbox.list_mails(['review'])[0]


def test_review_double_click_and_reopen_do_not_duplicate_tasks():
    m = _review_mail()
    tasks = [{'title': '보고서 준비', 'due': '2026-10-27', 'assignee': ''}]
    assert mailbox.apply_review(m['id'], tasks, None, None, '담당자')['tasks'] == 1
    ids = mailbox.get_mail(m['id'])['task_ids']
    assert mailbox.apply_review(m['id'], tasks, None, None, '담당자')['tasks'] == 0
    store.update_task(ids[0], title='담당자가 고친 제목')
    mailbox.reopen(m['id'])
    result = mailbox.apply_review(m['id'], tasks + [{'title': '검토 요청'}], None, None, '담당자')
    assert result['tasks'] == 1 and result['existing_tasks'] == 1
    assert mailbox.get_mail(m['id'])['task_ids'][:1] == ids
    assert len(store.list_tasks()) == 2
    assert store.get_task(ids[0])['title'] == '담당자가 고친 제목'
    assert len(store.search_history(entry_types=['요청'])) == 2


def test_concurrent_review_creates_tasks_once():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    m = _review_mail()
    gate = Barrier(3)

    def apply(_):
        gate.wait(timeout=5)
        return mailbox.apply_review(m['id'], [{'title': '보고서 준비'}], None, None, '담당자')

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(apply, range(3)))
    assert sum(r['tasks'] for r in results) == 1
    assert len(store.list_tasks()) == 1
    assert len(mailbox.get_mail(m['id'])['task_ids']) == 1


def test_create_tasks_deduplicates_auto_processing_and_legacy_links():
    m = _review_mail()
    old = store.create_task('기존 업무')
    mailbox._update(m['id'], task_ids=str(old['id']))  # source_mail_id 가 없던 예전 데이터
    tasks = [{'title': '기존 업무'}, {'title': 'New  Task'}, {'title': ' new task '}]
    assert len(mailbox.create_tasks(m, tasks, None, '자동')) == 1
    assert mailbox.create_tasks(m, tasks, None, '자동') == []
    assert len(mailbox.get_mail(m['id'])['task_ids']) == 2


def test_manual_task_double_click_and_review_reuse_the_same_task():
    m = _review_mail()
    tid = mailbox.create_task_from_mail(m['id'], '보고서 준비', None, '담당자')
    store.update_task(tid, title='직접 고친 업무 이름')
    assert mailbox.create_task_from_mail(m['id'], '보고서 준비', None, '담당자') == tid
    result = mailbox.apply_review(m['id'], [{'title': '보고서 준비'}], None, None, '담당자')
    assert result['tasks'] == 0 and result['existing_tasks'] == 1
    assert mailbox.get_mail(m['id'])['task_ids'] == [tid]
    assert len(store.search_history(entry_types=['요청'])) == 1


def test_review_rolls_back_absences_and_tasks_together(monkeypatch):
    m = _review_mail()
    store.create_person('김영수')
    apply = absences.apply_rows

    def fail_after_absence(*args, **kwargs):
        apply(*args, **kwargs)
        raise ValueError('부재 반영 실패')

    monkeypatch.setattr(absences, 'apply_rows', fail_after_absence)
    with pytest.raises(ValueError, match='부재 반영 실패'):
        mailbox.apply_review(m['id'], [{'title': '보고서 준비'}], None, None, '담당자',
                             absence_rows=[{'person': '김영수', 'kind': '휴가', 'start_date': '2026-10-27'}])
    assert absences.list_range('2026-10-01', '2026-10-31') == []
    assert store.list_tasks() == [] and mailbox.get_mail(m['id'])['task_ids'] == []
    assert mailbox.get_mail(m['id'])['status'] == 'review'


def test_review_rolls_back_tasks_and_schedule_on_failure(monkeypatch):
    m = _review_mail()
    apply = schedules.apply_events

    def fail_after_schedule(*args, **kwargs):
        apply(*args, **kwargs)
        raise ValueError('일정 반영 실패')

    monkeypatch.setattr(schedules, 'apply_events', fail_after_schedule)
    tasks = [{'title': '보고서 준비'}]
    events = [{'date': '2026-10-27', 'title': '보고 회의'}]
    with pytest.raises(ValueError, match='일정 반영 실패'):
        mailbox.apply_review(m['id'], tasks, None, events, '담당자')
    assert store.list_tasks() == [] and store.search_history() == []
    assert schedules.list_range('2026-10-01', '2026-10-31') == []
    assert mailbox.get_mail(m['id'])['status'] == 'review'
    assert mailbox.get_mail(m['id'])['task_ids'] == []
    monkeypatch.setattr(schedules, 'apply_events', apply)
    assert mailbox.apply_review(m['id'], tasks, None, events, '담당자')['tasks'] == 1


def test_rule_crud_and_matching():
    r = mailbox.save_rule({'field': 'sender', 'pattern': 'Secretary', 'action': 'schedule', 'auto': False})
    assert r['name'] == "보낸 사람에 'Secretary'" and not r['auto']
    assert mailbox.match_rule('x', '비서 <secretary@x.com>', '')['id'] == r['id']  # 대소문자 무시
    ign = mailbox.save_rule({'field': 'body', 'pattern': '수신거부', 'action': 'ignore', 'auto': False})
    assert ign['auto']  # 무시는 늘 바로
    with pytest.raises(ValueError):
        mailbox.save_rule({'field': 'sender', 'pattern': ' ', 'action': 'task'})
    mailbox.delete_rule(r['id'])
    assert mailbox.match_rule('x', 'secretary@x.com', '') is None


def test_run_once_records_failure(monkeypatch):
    monkeypatch.setattr(mailbox, 'fetch_new', lambda: (_ for _ in ()).throw(OSError('connection refused')))
    st = mailbox.run_once()
    assert not st['ok'] and 'connection refused' in st['error'] and mailbox.last_run()['ok'] is False


def test_concurrent_fetch_is_safe(monkeypatch):
    import fcntl
    pop = FakePOP([_mail('a', 'x@x', text='1', mid='<a@x>')])
    monkeypatch.setattr(mailbox, '_connect', lambda cfg: pop)
    # 다른 프로세스가 가져오는 중이면 기다리지 않고 busy
    with open(db.DATA_DIR + '/.mail_fetch.lock', 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert mailbox.run_once()['busy'] is True
    assert mailbox.run_once()['new'] == 1
    # 같은 메일이 이미 들어가 있어도(다른 프로세스가 먼저 넣음) 오류 없이 건너뜀
    from services.db import InboundMail
    with db.SessionLocal() as s:
        s.query(InboundMail).delete()
        s.commit()
    known = mailbox.fetch_new.__globals__['select']

    def stale_select(*a, **k):  # 이미 아는 uidl 목록을 비워서 '처음 보는 메일'로 착각하게
        if a and a[0] is InboundMail.uidl:
            return known(InboundMail.uidl).where(InboundMail.id < 0)
        return known(*a, **k)
    with db.SessionLocal() as s:
        s.add(InboundMail(uidl='uid-1', status='review'))
        s.commit()
    monkeypatch.setitem(mailbox.fetch_new.__globals__, 'select', stale_select)
    assert mailbox.fetch_new(connect=lambda cfg: pop)['new'] == 0


def _tasks():
    a = store.create_task('2026 임원 평가', tags='평가, MBO', description='임원종합평가·MBO 결과 취합과 보고')
    b = store.create_task('조직개편 준비', tags='조직')
    c = store.create_task('끝난 업무: 임원 평가 시스템 교체')
    store.update_task(c['id'], status='완료')
    return a, b


def test_parent_suggested_by_keywords():
    a, b = _tasks()
    pop = FakePOP([_mail('[요청] 임원 평가 MBO 결과 제출', '인사팀 <hr@x.com>',
                         text='이번 주까지 임원 MBO 평가 결과를 제출해 주세요.', mid='<p1@x>')])
    mailbox.fetch_new(connect=lambda cfg: pop)
    sug = mailbox.list_mails()[0]['suggestion']
    assert sug['parent_task_id'] == a['id'] and '평가' in sug['parent_reason']
    assert [c['id'] for c in sug['parent_candidates']][0] == a['id']
    assert all(c['title'] != '끝난 업무: 임원 평가 시스템 교체' for c in sug['parent_candidates'])  # 완료 업무 제외


def test_parent_from_same_thread_beats_keywords():
    a, b = _tasks()
    first = FakePOP([_mail('조직도 수정 건', 'kim@x.com', text='조직도 수정 부탁', mid='<t1@x>')])
    mailbox.fetch_new(connect=lambda cfg: first)
    m = mailbox.list_mails()[0]
    mailbox.apply_review(m['id'], [{'title': '조직도 수정하기'}], b['id'], None, by='나')
    reply = FakePOP([_mail('조직도 수정 건', 'kim@x.com', text='', mid='<t1@x>'),
                     _mail('RE: 조직도 수정 건', 'kim@x.com', text='임원 평가 일정도 같이 반영해 주세요', mid='<t2@x>')])
    mailbox.fetch_new(connect=lambda cfg: reply)
    sug = mailbox.list_mails()[0]['suggestion']
    assert sug['parent_task_id'] == b['id'] and sug['parent_reason'].startswith('같은 메일 스레드')


def test_parent_picked_by_ai_and_bad_answer_ignored(monkeypatch):
    a, b = _tasks()
    cat = json.dumps({'category': '업무 이력', 'reason': '요청'}, ensure_ascii=False)  # 1차 분류 → 할 일 추출 → 상위 업무
    answers = iter([cat, json.dumps({'kind': 'task', 'reason': '요청', 'tasks': [{'title': '개편안 검토하기'}]}),
                    json.dumps({'parent_id': b['id'], 'reason': '조직 개편 관련 요청'}),
                    cat, json.dumps({'kind': 'task', 'reason': '요청', 'tasks': [{'title': '평가 자료 보내기'}]}),
                    json.dumps({'parent_id': 9999, 'reason': '없는 번호'})])
    monkeypatch.setattr(llm, 'is_configured', lambda: True)
    monkeypatch.setattr(llm, 'chat', lambda *a, **k: next(answers))
    pop = FakePOP([_mail('조직 개편안 검토 요청', 'x@x', text='조직 개편안 검토 부탁', mid='<a1@x>'),
                   _mail('MBO 평가 자료', 'y@x', text='임원 평가 MBO 자료', mid='<a2@x>')])
    mailbox.fetch_new(connect=lambda cfg: pop)
    by_subject = {m['subject']: m['suggestion'] for m in mailbox.list_mails()}
    assert by_subject['조직 개편안 검토 요청']['parent_task_id'] == b['id']
    assert by_subject['조직 개편안 검토 요청']['parent_reason'] == 'AI: 조직 개편 관련 요청'
    # AI 가 목록에 없는 번호를 주면 버리고 낱말 점수로
    assert by_subject['MBO 평가 자료']['parent_task_id'] == a['id']


def test_no_parent_when_nothing_matches():
    _tasks()
    pop = FakePOP([_mail('점심 메뉴', 'x@x', text='오늘 점심은 김밥', mid='<n@x>')])
    mailbox.fetch_new(connect=lambda cfg: pop)
    sug = mailbox.list_mails()[0]['suggestion']
    assert sug['parent_task_id'] is None and sug['parent_candidates'] == []


def test_old_task_finds_source_mail_from_task_ids():
    """메일 칸이 생기기 전에 만든 업무도 받은 메일의 '만든 업무' 목록으로 출처를 찾는다."""
    mailbox.fetch_new(connect=lambda cfg: FakePOP([_mail('자료 요청', 'kim@x.com', text='자료 부탁')]))
    m = mailbox.list_mails()[0]
    other = store.create_task('다른 업무')
    t = store.create_task('예전 업무')
    mailbox._update(m['id'], task_ids=f"1{t['id']},{t['id']}")  # 앞 id 는 다른 숫자로 시작 — 부분 일치는 무시
    assert store.task_sources(t['id'])['mail']['id'] == m['id']
    assert store.task_sources(other['id']) == {'history': None, 'mail': None, 'mails': []}



def test_link_or_create_task_from_any_mail():
    mailbox.fetch_new(connect=lambda cfg: FakePOP([_mail('RE: [공지] 임원 평가 자료 송부', '김팀장 <kim@x.com>',
                                                         text='평가 자료 보냅니다.')]))
    m = mailbox.list_mails()[0]
    mailbox.ignore(m['id'], '나')  # 무시했던 메일도 나중에 업무와 엮을 수 있다
    t = store.create_task('2026 임원 평가')
    assert mailbox.link_task(m['id'], t['id'], '나') is True
    assert mailbox.link_task(m['id'], t['id'], '나') is False  # 두 번 연결하지 않음
    m = mailbox.get_mail(m['id'])
    assert m['task_ids'] == [t['id']] and m['status'] == 'done'
    hist = [h for h in store.list_history(t['id']) if h['entry_type'] == '요청']
    assert len(hist) == 1 and '평가 자료 보냅니다' in hist[0]['content']
    src = store.task_sources(t['id'])
    assert [(x['id'], x['created']) for x in src['mails']] == [(m['id'], False)]  # 나중에 연결한 메일
    # 새 업무 만들기 — 이름을 비우면 머리말을 뗀 메일 제목
    new_id = mailbox.create_task_from_mail(m['id'], '', t['id'], '나', due='2026-10-30')
    new = store.get_task(new_id)
    assert (new['title'], new['parent_id'], new['due_date'], new['source_mail_id']) == (
        '임원 평가 자료 송부', t['id'], '2026-10-30', m['id'])
    assert mailbox.get_mail(m['id'])['task_ids'] == [t['id'], new_id]
    assert store.task_sources(new_id)['mails'][0]['created'] is True
    # 연결 끊기 — 업무와 기록은 그대로
    mailbox.unlink_task(m['id'], new_id)
    assert mailbox.get_mail(m['id'])['task_ids'] == [t['id']]
    assert store.get_task(new_id)['source_mail_id'] is None and store.task_sources(new_id)['mails'] == []
    with pytest.raises(ValueError):
        mailbox.link_task(m['id'], 9999, '나')
    # 메일 화면에서 연결된 업무를 완료·되돌리기 — 이력에 상태 변경이 남는다
    done = mailbox.set_task_status(m['id'], t['id'], '완료', '나')
    assert done['status'] == '완료' and done['done_at']
    assert any(h['entry_type'] == '상태변경' and '→ 완료' in h['content'] for h in store.list_history(t['id']))
    assert not mailbox.set_task_status(m['id'], t['id'], '진행중', '나')['done_at']
    with pytest.raises(ValueError):  # 연결 안 된 업무(방금 끊은 업무)는 바꾸지 않는다
        mailbox.set_task_status(m['id'], new_id, '완료', '나')


ABSENCE_TEXT = """이번 주 임원 부재 현황입니다.
- 김부사장: 10/26(월)~30(금) 해외출장
- 이영희 상무 10/27 오후 반차
- 홍길동 상무 10/28 휴가"""


def test_absence_rule_auto_and_review():
    kim = store.create_person('김영수', position='부사장', aliases='김부사장')
    lee = store.create_person('이영희', position='상무')
    absences.save({'kind': '교육', 'start_date': '2026-10-27'}, person_ids=[lee['id']])  # 이미 다른 부재가 있음
    mailbox.save_rule({'name': '부재 현황', 'field': 'subject', 'pattern': '부재', 'action': 'absence', 'auto': True})
    mailbox.fetch_new(connect=lambda cfg: FakePOP([_mail('[공지] 임원 부재 현황', 'sec@x.com', text=ABSENCE_TEXT)]))
    m = mailbox.list_mails()[0]
    # 겹치는 부재가 있어 자동 반영하지 않고 확인 필요로 (규칙으로 읽을 때 등록 안 된 홍길동은 못 찾음)
    assert (m['status'], m['kind']) == ('review', 'absence') and '확인' in m['reason']
    rows = m['suggestion']['absences'] + [{'person': '홍길동', 'kind': '휴가', 'start_date': '2026-10-28'}]
    assert [r['state'] for r in absences.preview(rows)] == ['new', 'overlap', 'unknown']
    r = mailbox.apply_review(m['id'], [], None, None, '나', absence_rows=rows)
    assert r['absences'] == 2  # 겹쳐도 사람이 확인했으면 등록, 임원 모름은 건너뜀
    got = absences.list_range('2026-10-01', '2026-10-31')
    assert [(x['person_name'], x['kind'], x['start_date'], x['end_date'], x['time_range']) for x in got] == [
        ('김영수', '해외출장', '2026-10-26', '2026-10-30', ''), ('이영희', '교육', '2026-10-27', '2026-10-27', ''),
        ('이영희', '휴가', '2026-10-27', '2026-10-27', '오후')]
    assert got[0]['source_mail_id'] == m['id']
    # 같은 메일을 다시 반영해도 두 번 들어가지 않음
    assert mailbox.apply_absences(m['id'], rows, '나') == {'added': 0, 'updated': 0, 'same': 2, 'unknown': 1}
    assert absences.overlaps(kim['id'], '2026-10-26', '2026-10-26')[0]['kind'] == '해외출장'


def test_absence_rule_auto_when_all_known():
    store.create_person('김영수', aliases='김부사장')
    mailbox.save_rule({'name': '부재', 'field': 'subject', 'pattern': '부재', 'action': 'absence', 'auto': True})
    mailbox.fetch_new(connect=lambda cfg: FakePOP([_mail('임원 부재 안내', 'sec@x.com',
                                                         text='김부사장 10/26~28 출장 (부산)')]))
    m = mailbox.list_mails()[0]
    assert m['status'] == 'auto' and '임원 부재 1건' in m['reason']
    assert absences.list_range('2026-10-26', '2026-10-26')[0]['end_date'] == '2026-10-28'


def test_ai_classifies_absence_and_manual_extract(monkeypatch):
    store.create_person('이영희', position='상무')

    def fake_chat(system, user, temperature=0.2):
        if '부재' in system and 'absences' in system:
            return json.dumps({'absences': [{'person': '이영희 상무', 'kind': '교육', 'start_date': '2026-11-02',
                                             'end_date': '2026-11-04', 'place': '인재개발원', 'content': '리더십 과정'}]})
        return json.dumps({'kind': 'absence', 'reason': '교육 일정 안내', 'tasks': []})
    monkeypatch.setattr(llm, 'is_configured', lambda: True)
    monkeypatch.setattr(llm, 'chat', fake_chat)
    mailbox.fetch_new(connect=lambda cfg: FakePOP([_mail('교육 참석 안내', 'hr@x.com', text='이영희 상무 교육 참석')]))
    m = mailbox.list_mails()[0]
    assert m['kind'] == 'absence' and m['suggestion']['absences'][0]['place'] == '인재개발원'
    assert absences.preview(m['suggestion']['absences'])[0]['state'] == 'new'  # '이영희 상무' → 이영희
    # 업무로 분류된 메일에서도 직접 찾기
    rows = mailbox.extract_absences(m['id'])
    assert len(rows) == 1 and mailbox.get_mail(m['id'])['suggestion']['absences'] == rows
    r = mailbox.apply_absences(m['id'], rows, '나')
    m = mailbox.get_mail(m['id'])
    assert r['added'] == 1 and m['status'] == 'review'  # 항목 처리만으로는 끝나지 않음
    assert m['suggestion']['done']['absence']['n'] == 1 and mailbox.pending_items(m) == []
    mailbox.complete(m['id'], '나')
    assert mailbox.get_mail(m['id'])['status'] == 'done'


def test_user_picks_ai_actions(monkeypatch):
    store.create_person('김영수', aliases='김부사장')
    mailbox.fetch_new(connect=lambda cfg: FakePOP([_mail('주간 안내', 'sec@x.com', html=SCHEDULE_HTML,
                                                         text='김부사장 10/26~28 출장 (부산)')]))
    m = mailbox.list_mails()[0]
    rec = dict(mailbox.recommend_actions(m))
    assert 'schedule' in rec  # 일정표가 있어 추천
    mailbox.ignore(m['id'], '나')
    with pytest.raises(ValueError):
        mailbox.run_actions(m['id'], [], '나')
    with pytest.raises(ValueError):
        mailbox.run_actions(m['id'], ['summary'], '나')  # LLM 없으면 요약 불가
    done = mailbox.run_actions(m['id'], ['schedule', 'tasks'], '나')
    m = mailbox.get_mail(m['id'])
    assert m['status'] == 'review' and m['schedule_import_id'] and done['schedule'] == 2 and done['tasks'] >= 1
    assert m['suggestion']['requested'] == ['schedule', 'tasks'] and m['suggestion']['requested_tasks']
    # 요약 (AI)
    monkeypatch.setattr(llm, 'is_configured', lambda: True)
    monkeypatch.setattr(llm, 'chat', lambda system, user, **k: json.dumps(
        {'title': '주간 일정 안내', 'summary': '임원회의와 보고 일정', 'keywords': ['임원회의'],
         'todos': [{'title': '보고 자료 준비', 'due': '2026-10-27'}]}))
    mailbox.run_actions(m['id'], ['summary'], '나')
    sug = mailbox.get_mail(m['id'])['suggestion']
    assert sug['summary']['title'] == '주간 일정 안내' and sug['tasks'][0]['title'] == '보고 자료 준비'


def test_items_handled_separately_then_complete(monkeypatch):
    kim = store.create_person('김영수', position='상무', org='AI센터', aliases='김상무')
    mailbox.fetch_new(connect=lambda cfg: FakePOP([_mail('인사 소식', 'hr@x.com', html=SCHEDULE_HTML,
                                                         text='김상무 부사장 승진. 보고 자료 준비 부탁드립니다.')]))
    m = mailbox.list_mails()[0]
    mailbox.run_actions(m['id'], ['schedule', 'tasks'], '나')
    m = mailbox.get_mail(m['id'])
    assert set(mailbox.pending_items(m)) == {'업무로 등록', '일정에 반영'}
    # 업무만 등록 — 메일은 아직 확인 필요
    ids = mailbox.add_tasks(m['id'], [{'title': '보고 자료 준비하기'}], None, '나')
    with pytest.raises(ValueError):
        mailbox.add_tasks(m['id'], [{'title': '보고 자료 준비하기'}], None, '나')  # 같은 업무를 두 번 만들지 않음
    m = mailbox.get_mail(m['id'])
    assert m['status'] == 'review' and m['task_ids'] == ids and mailbox.pending_items(m) == ['일정에 반영']
    assert m['suggestion']['done']['tasks']['n'] == 1
    # 임원 동향으로 기록
    h = mailbox.record_trend(m['id'], [kim['id']], '나', task_id=ids[0])
    assert h['entry_type'] == '동향' and [p['id'] for p in h['people']] == [kim['id']] and h['task_id'] == ids[0]
    # 임원 정보 변경 (AI 제안 → 고쳐서 반영)
    monkeypatch.setattr(llm, 'is_configured', lambda: True)
    monkeypatch.setattr(llm, 'chat', lambda system, user, **k: json.dumps({'updates': [
        {'person': '김영수', 'field': '직위', 'value': '부사장', 'reason': '부사장 승진'},
        {'person': '김영수', 'field': '수상', 'value': '2026 기술대상', 'reason': ''},
        {'person': '홍길동', 'field': '소속', 'value': '전략실', 'reason': ''}]}))
    mailbox.run_actions(m['id'], ['person'], '나')
    rows = mailbox.person_update_rows(mailbox.get_mail(m['id'])['suggestion']['person_updates'])
    assert [(r['field'], r['current'], r['state']) for r in rows] == [
        ('직위', '상무', 'new'), ('수상', '', 'new'), ('소속', '', 'unknown')]
    rows.append({'person': '김상무', 'field': '메모', 'value': '부사장 승진 축하 메일 발송'})
    r = mailbox.apply_person_updates(m['id'], rows, '나')
    assert r == {'changed': 3, 'skipped': 1}
    p = store.get_person(kim['id'])
    assert p['position'] == '부사장' and '부사장 승진 축하 메일 발송' in p['note'] and '(메일: 인사 소식)' in p['note']
    from services import profile
    assert profile.list_attributes(kim['id']) == [{'name': '수상', 'value': '2026 기술대상'}]
    # 처리 완료 — 일정은 처리하지 않고 끝내도 됨
    mailbox.complete(m['id'], '나')
    assert mailbox.get_mail(m['id'])['status'] == 'done' and mailbox.counts().get('review', 0) == 0


# ── 피플팀장 일정 메일 ────────────────────────────────────────────────

PEOPLE_HTML = SCHEDULE_HTML.replace('원장님 일정입니다.', '피플팀장 주간 일정 공유드립니다.').replace('원장실', '피플팀 회의실')


@pytest.mark.parametrize('subject, sender, body, ai, owner', [
    ('피플팀장 주간 일정', 'a@x', '원장님 보고 포함', '', 'people'),  # 제목이 가장 확실
    ('원장님 주간 일정', 'a@x', '피플팀장 배석', 'people', 'director'),
    ('주간 일정', '피플팀 비서 <pa@x.com>', '', '', 'people'),  # 보낸 사람 (.env)
    ('주간 일정', 'a@x', '', 'people', 'people'),  # AI 판단
    ('주간 일정', 'a@x', '피플팀장 면담 일정', '', 'people'),  # 본문에 피플팀장만
    ('주간 일정', 'a@x', '원장님 보고 — 피플팀장 배석', '', 'director'),
    ('주간 일정', 'a@x', '회의', '', 'director'),  # 모르면 원장님
])
def test_schedule_owner(monkeypatch, subject, sender, body, ai, owner):
    monkeypatch.setenv('MAIL_PEOPLE_SCHEDULE_SENDERS', 'pa@x.com')
    assert mailbox.schedule_owner(subject, sender, body, ai)[0] == owner


def test_people_lead_schedule_mail_goes_to_people_calendar(monkeypatch):
    mailbox.save_rule({'field': 'sender', 'pattern': 'people-sec@', 'action': 'schedule_people', 'auto': True})
    pop = FakePOP([
        _mail('주간 일정', '피플팀 <people-sec@x.com>', PEOPLE_HTML, mid='<p1@x>'),  # 규칙 → 피플팀장(자동)
        _mail('피플팀장 일정 변경', 'kim@x.com', PEOPLE_HTML, mid='<p2@x>'),  # 규칙 없음 → 제목으로 피플팀장
        _mail('원장님 일정', 'b@x', SCHEDULE_HTML, mid='<p3@x>'),
    ])
    mailbox.fetch_new(connect=lambda cfg: pop)
    by = {m['subject']: m for m in mailbox.list_mails()}
    assert by['주간 일정']['status'] == 'auto'
    assert [e['title'] for e in schedules.list_range('2026-10-27', '2026-10-28', 'people')] == ['주간 임원회의',
                                                                                              'AI센터 보고']
    assert schedules.list_range('2026-10-27', '2026-10-28') == []  # 원장님 일정엔 안 들어감
    m = by['피플팀장 일정 변경']
    assert m['status'] == 'review' and "피플팀장 일정(제목에 '피플팀장')" in m['reason']
    assert schedules.get_import(m['schedule_import_id'])['owner'] == 'people'
    assert schedules.get_import(by['원장님 일정']['schedule_import_id'])['owner'] == 'director'


def test_change_owner_before_apply_only(monkeypatch):
    pop = FakePOP([_mail('주간 일정', 'b@x', SCHEDULE_HTML, mid='<q1@x>')])
    mailbox.fetch_new(connect=lambda cfg: pop)
    m = mailbox.list_mails()[0]
    assert mailbox.set_schedule_owner(m['id'], 'director') is False  # 이미 원장님
    assert mailbox.set_schedule_owner(m['id'], 'people') is True
    imp = schedules.get_import(m['schedule_import_id'])
    r = mailbox.apply_schedule(m['id'], schedules.preview(imp['events'], 'people'), '나')
    assert r['added'] == 2 and len(schedules.list_range('2026-10-27', '2026-10-28', 'people')) == 2
    with pytest.raises(ValueError, match='이미 피플팀장 일정에 반영'):
        mailbox.set_schedule_owner(m['id'], 'director')


def test_ai_action_schedule_keeps_owner(monkeypatch):
    pop = FakePOP([_mail('피플팀장 일정', 'b@x', PEOPLE_HTML, mid='<r1@x>')])
    mailbox.fetch_new(connect=lambda cfg: pop)
    m = mailbox.list_mails()[0]
    mailbox.run_actions(m['id'], ['schedule'], '나')
    assert schedules.get_import(mailbox.get_mail(m['id'])['schedule_import_id'])['owner'] == 'people'


# ── 피드백과 함께 다시 분석 ───────────────────────────────────────────

def test_rerun_with_feedback_sends_previous_result_and_note(monkeypatch):
    calls = []

    def fake_chat(system, user, temperature=0.2):
        user, temperature = llm._with_retry(user, temperature)  # chat() 이 하는 것과 같이
        calls.append((system, user, temperature))
        if '부재' in system:
            n = len(calls)
            return json.dumps({'absences': [{'person': '김영수' if n > 1 else '이철수', 'kind': '출장',
                                             'start_date': '2026-10-27', 'end_date': '2026-10-28'}]})
        return json.dumps({'kind': 'task', 'reason': '', 'tasks': [{'title': f'할 일 {len(calls)}'}]})

    pop = FakePOP([_mail('출장 안내', 'a@x', text='김영수 부사장 10/27~28 출장, 이철수 상무 대결', mid='<f1@x>')])
    mailbox.fetch_new(connect=lambda cfg: pop)
    monkeypatch.setattr(llm, 'is_configured', lambda: True)
    monkeypatch.setattr(llm, 'chat', fake_chat)
    mid = mailbox.list_mails()[0]['id']

    mailbox.run_actions(mid, ['absence'], '나')
    assert '다시 분석 요청' not in calls[-1][1] and calls[-1][2] == 0.2  # 처음은 그냥
    mailbox.run_actions(mid, ['absence'], '나', feedback='부재자는 김영수 부사장 (이철수는 대결자)')
    sys_, user, temp = calls[-1]
    assert '다시 분석 요청' in user and '부재자는 김영수 부사장' in user and '이철수' in user.split('이전 결과')[1]
    assert temp == llm.RETRY_TEMPERATURE
    m = mailbox.get_mail(mid)
    assert m['suggestion']['absences'][0]['person'] == '김영수'
    fb = m['suggestion']['feedback'][-1]
    assert fb['note'].startswith('부재자는') and fb['actions'] == ['임원 부재 추출']
    # 피드백 없이 다시 골라도 '다시 분석'으로 (이전 결과를 되풀이하지 말라고)
    mailbox.run_actions(mid, ['absence', 'tasks'], '나')
    users = [u for _, u, _ in calls[-2:]]
    assert all('다시 분석 요청' in u for u in users[:1])  # 부재는 다시, 업무는 처음이라 그냥
    assert '다시 분석 요청' not in users[1]
    assert mailbox.get_mail(mid)['suggestion']['requested'] == ['absence', 'tasks']


def test_rerun_schedule_skips_table_rules_and_uses_ai(monkeypatch):
    pop = FakePOP([_mail('원장님 일정', 'b@x', SCHEDULE_HTML, mid='<f2@x>')])
    mailbox.fetch_new(connect=lambda cfg: pop)
    mid = mailbox.list_mails()[0]['id']
    first = schedules.get_import(mailbox.get_mail(mid)['schedule_import_id'])
    assert len(first['events']) == 2  # 표 규칙으로 읽음
    seen = []

    def fake_chat(system, user, temperature=0.2):
        seen.append(llm._with_retry(user, temperature)[0])
        return json.dumps({'events': [{'date': '2026-10-27', 'start_time': '09:30', 'title': '주간 임원회의'}]})

    monkeypatch.setattr(llm, 'is_configured', lambda: True)
    monkeypatch.setattr(llm, 'chat', fake_chat)
    mailbox.run_actions(mid, ['schedule'], '나', feedback='임원회의는 9시 30분 시작')
    imp = schedules.get_import(mailbox.get_mail(mid)['schedule_import_id'])
    assert imp['id'] != first['id'] and imp['events'][0]['start_time'] == '09:30'
    assert '임원회의는 9시 30분' in seen[0] and 'AI센터 보고' in seen[0]  # 이전 결과도 보여 줌


ABSENCE_TABLE_HTML = """<p>임원 부재 현황 공유드립니다.</p><table><tr><th>일자</th><th>시간</th><th>일정</th><th>장소</th></tr>
<tr><td>10/27(화)</td><td></td><td>김영수 부사장 휴가</td><td></td></tr>
<tr><td>10/28(수)</td><td>14:00~18:00</td><td>이영희 상무 출장</td><td>수원</td></tr></table>"""


def test_schedule_extracted_mail_can_go_to_absences_instead(monkeypatch):
    """원장님 일정으로 정리됐어도 '임원 부재'를 고르면 그 표가 임원 부재 후보가 되고, 되돌릴 수도 있다."""
    store.create_person('김영수', position='부사장')
    store.create_person('이영희', position='상무')
    monkeypatch.setattr(mailbox, 'match_rule', lambda *a: {'id': None, 'name': '원장 일정', 'action': 'schedule',
                                                           'auto': False, 'parent_task_id': None})
    mailbox.fetch_new(connect=lambda cfg: FakePOP([_mail('주간 일정', 'b@x', ABSENCE_TABLE_HTML, mid='<ab1@x>')]))
    m = mailbox.list_mails()[0]
    assert m['schedule_import_id'] and schedules.get_import(m['schedule_import_id'])['owner'] == 'director'

    assert mailbox.set_schedule_owner(m['id'], 'absence') is True
    m = mailbox.get_mail(m['id'])
    rows = m['suggestion']['absences']
    assert m['kind'] == 'absence' and m['suggestion']['schedule_as_absence']
    assert [(r['person'], r['kind'], r['start_date'], r['time_range'], r['place']) for r in rows] == [
        ('김영수', '휴가', '2026-10-27', '', ''), ('이영희', '출장', '2026-10-28', '14:00~18:00', '수원')]
    assert mailbox.set_schedule_owner(m['id'], 'absence') is False

    assert mailbox.set_schedule_owner(m['id'], 'director') is True  # 다시 원장님 일정으로
    m = mailbox.get_mail(m['id'])
    assert m['kind'] == 'schedule' and 'absences' not in m['suggestion']

    mailbox.set_schedule_owner(m['id'], 'absence')
    r = mailbox.apply_absences(m['id'], mailbox.get_mail(m['id'])['suggestion']['absences'], '나')
    assert r['added'] == 2 and schedules.list_range('2026-10-27', '2026-10-28') == []


def test_schedule_without_owner_hint_but_executive_absence_is_absence(monkeypatch):
    """AI 가 일정(원장님)이라 해도 제목·보낸 사람에 원장님·피플팀장 단서가 없고 임원 부재가 보이면 임원 부재로."""
    store.create_person('김영수', position='부사장')
    store.create_person('이영희', position='상무')
    monkeypatch.setattr(llm, 'is_configured', lambda: True)
    monkeypatch.setattr(llm, 'chat', lambda system, user, temperature=0.2: json.dumps(
        {'absences': [{'person': '김영수', 'kind': '휴가', 'start_date': '2026-10-27'}]}) if 'absences' in system else
        json.dumps({'kind': 'schedule', 'owner': 'director', 'reason': '일정표', 'tasks': []}))
    mailbox.fetch_new(connect=lambda cfg: FakePOP([
        _mail('이번 주 일정', 'b@x', ABSENCE_TABLE_HTML, mid='<ab2@x>'),
        _mail('원장님 주간 일정', 'b@x', ABSENCE_TABLE_HTML, mid='<ab3@x>')]))
    by = {m['subject']: m for m in mailbox.list_mails()}
    m = by['이번 주 일정']
    assert m['kind'] == 'absence' and not m['schedule_import_id'] and '임원 부재로' in m['reason']
    assert m['suggestion']['absences'][0]['person'] == '김영수'
    assert by['원장님 주간 일정']['kind'] == 'schedule'  # 제목에 원장님 — 원장님 일정 그대로


def test_edited_suggestion_tables_survive_redraw_and_can_be_restored():
    m = _review_mail()
    ai_tasks = mailbox.get_mail(m['id'])['suggestion'].get('tasks') or []
    parent = store.create_task('상위 업무')
    edited = [{'title': '직접 고친 보고서 준비', 'due': '2026-11-20', 'assignee': '김담당'}]
    ids = mailbox.add_tasks(m['id'], edited, parent['id'], '담당자')
    sug = mailbox.get_mail(m['id'])['suggestion']
    edited = [{**edited[0], 'task_id': str(ids[0])}]  # 등록한 업무 id 가 줄에 남는다
    assert sug['tasks'] == edited and sug['parent_choice'] == parent['id']  # 반영한 표 그대로 남는다
    assert sug['ai_original']['tasks'] == ai_tasks and store.get_task(ids[0])['title'] == '직접 고친 보고서 준비'
    assert '직접 고친' in mailbox.edit_note(mailbox.get_mail(m['id']), 'tasks')
    # 같은 표로 다시 저장하면 바뀐 것 없음, 표 칸만 고쳐도 저장(계산 칸은 버림)
    assert not mailbox.save_edits(m['id'], 'tasks', edited)
    assert mailbox.save_edits(m['id'], 'absences', [{'person': '김임원', 'kind': '출장', 'state': 'new',
                                                    'state_label': '신규', 'start_date': '2026-11-20'}])
    rows = mailbox.get_mail(m['id'])['suggestion']['absences']
    assert rows[0]['kind'] == '출장' and 'state' not in rows[0]
    # 되돌리기 → AI 원본, 표시도 지운다
    assert mailbox.restore_ai(m['id'], 'tasks')
    sug = mailbox.get_mail(m['id'])['suggestion']
    assert sug['tasks'] == ai_tasks and 'parent_choice' not in sug and 'tasks' not in sug['edited']
    assert not mailbox.restore_ai(m['id'], 'tasks')
    with pytest.raises(ValueError):
        mailbox.save_edits(m['id'], 'unknown', [])


def test_apply_absences_and_person_updates_keep_edited_rows():
    m = _review_mail()
    store.create_person('김임원', position='상무')
    mailbox.apply_person_updates(m['id'], [{'person': '김임원', 'field': '직위', 'value': '전무',
                                            'current': '상무', 'state': 'new'}], '담당자')
    assert mailbox.get_mail(m['id'])['suggestion']['person_updates'] == [
        {'person': '김임원', 'field': '직위', 'value': '전무', 'reason': ''}]
    mailbox.apply_absences(m['id'], [{'person': '김임원', 'kind': '휴가', 'start_date': '2026-11-20',
                                      'end_date': '2026-11-21'}], '담당자')
    assert mailbox.get_mail(m['id'])['suggestion']['absences'][0]['end_date'] == '2026-11-21'


def test_rerunning_ai_clears_the_edited_mark(monkeypatch):
    m = _review_mail()
    mailbox.save_edits(m['id'], 'tasks', [{'title': '사람이 고침'}])
    monkeypatch.setattr(mailbox, 'task_candidates', lambda *a: [{'title': 'AI 새 후보', 'due': '', 'assignee': ''}])
    mailbox.run_actions(m['id'], ['tasks'])
    sug = mailbox.get_mail(m['id'])['suggestion']
    assert sug['tasks'][0]['title'] == 'AI 새 후보' and 'tasks' not in sug['edited']


def test_edited_schedule_table_is_shown_as_edited_not_ai_corrected():
    from components import sched_edit
    schedules.save({'date': '2026-11-20', 'start_time': '09:00', 'title': '주간 임원회의', 'category': '회의'})
    iid = schedules.create_import('일정 메일', '2026-11-16', '11/20 09:00 주간 임원회의')
    with db.SessionLocal() as s:
        s.get(db.ScheduleImport, iid).status = 'done'
        s.commit()
    row = {'date': '2026-11-20', 'start_time': '09:00', 'title': '주간 임원회의', 'category': '보고'}
    schedules.save_import_events(iid, [row])
    imp = schedules.get_import(iid)
    assert imp['edited']
    assert schedules.preview(imp['events'], imp['owner'])[0]['category'] == '회의'  # AI 값 바로잡기는 기존 값으로
    assert sched_edit.table_rows(imp)[0]['category'] == '보고'  # 사람이 고친 표는 고친 값 그대로


def test_processing_does_not_reopen_a_mail_completed_meanwhile():
    """새 메일은 '확인 필요'로 먼저 보이고 AI 처리가 뒤에 끝난다 — 그 사이 처리 완료한 메일은 그대로 둔다."""
    mailbox.fetch_new(connect=lambda cfg: FakePOP([_mail('보고 자료 요청', 'a@x', text='보고서 준비')]),
                      process_now=False)
    m = mailbox.list_mails(['review'])[0]
    mailbox.complete(m['id'], '담당자')
    mailbox.process(m['id'])  # 늦게 끝난 처리
    after = mailbox.get_mail(m['id'])
    assert after['status'] == 'done' and after['handled_by'] == '담당자'
    assert after['kind']  # 처리 결과(종류·추천)는 남는다
    mailbox.reopen(m['id'])
    mailbox.process(m['id'])
    assert mailbox.get_mail(m['id'])['status'] == 'review'  # 확인 전이면 평소대로


def test_complete_closes_earlier_unhandled_mails_in_the_same_thread():
    mailbox.fetch_new(connect=lambda cfg: FakePOP([
        _mail('예산 요청', 'a@x', text='1', mid='<a1@x>'),
        _mail('RE: 예산 요청', 'b@x', text='2', mid='<a2@x>'),
        _mail('다른 메일', 'c@x', text='3', mid='<b1@x>')]))
    rows = {m['subject']: m for m in mailbox.list_mails()}
    first, reply, other = rows['예산 요청'], rows['RE: 예산 요청'], rows['다른 메일']
    assert first['thread_key'] == reply['thread_key']
    assert mailbox.complete(reply['id'], '담당자') == 1
    assert mailbox.get_mail(first['id'])['status'] == 'done'
    assert mailbox.get_mail(other['id'])['status'] == 'review'  # 다른 스레드는 그대로
    mailbox.reopen(first['id'])
    assert mailbox.ignore(first['id'], '담당자') == 0  # 먼저 받은 메일을 닫을 때 나중 메일은 건드리지 않음
    assert mailbox.get_mail(reply['id'])['status'] == 'done'


def test_mail_records_use_the_time_the_mail_was_received():
    from email.utils import parsedate_to_datetime
    from services import mail_text
    local = parsedate_to_datetime('Fri, 23 Oct 2026 08:10:00 +0000').astimezone().strftime('%Y-%m-%d %H:%M')
    assert mail_text.datetime_of('Fri, 23 Oct 2026 08:10:00 +0000') == local  # 서버 시간대로 (서울이면 17:10)
    assert mail_text.datetime_of('엉터리') == ''
    mailbox.fetch_new(connect=lambda cfg: FakePOP([_mail('보고 자료 요청', 'a@x', text='보고서 준비')]))
    m = mailbox.list_mails()[0]
    sent = parsedate_to_datetime('Fri, 23 Oct 2026 17:10:00 +0900').astimezone().strftime('%Y-%m-%d %H:%M')
    assert m['mail_at'] == sent
    t = store.create_task('보고서')
    mailbox.link_task(m['id'], t['id'], '담당자')
    rec = [h for h in store.list_history(t['id']) if h['entry_type'] == '요청'][0]
    assert rec['occurred_at'].startswith(sent)  # 연결한 시각이 아니라 메일을 받은 시각
    # 예전 메일(시각 없음) — 같은 날 가져왔으면 가져온 시각, 아니면 메일 날짜 09:00
    assert mailbox.mail_time({'mail_at': '', 'received_at': '2026-10-23 18:02', 'mail_date': '2026-10-23'}) \
        == '2026-10-23 18:02'
    assert mailbox.mail_time({'mail_at': '', 'received_at': '2026-11-02 10:00', 'mail_date': '2026-10-23'}) \
        == '2026-10-23 09:00'
    assert mailbox.mail_time({'mail_at': '', 'received_at': '', 'mail_date': ''}) is None


def test_fix_record_times_moves_old_mail_records():
    from services.db import HistoryEntry
    mailbox.fetch_new(connect=lambda cfg: FakePOP([_mail('보고 자료 요청', 'a@x', text='보고서 준비')]))
    m = mailbox.list_mails()[0]
    t = store.create_task('보고서')
    mailbox.link_task(m['id'], t['id'], '담당자')
    other = store.add_history(t['id'], '직접 쓴 메모', '요청', occurred_at='2026-11-01 10:00')
    with db.transaction() as s:  # 예전 방식처럼 연결한 시각으로 남은 기록
        for h in s.query(HistoryEntry).filter(HistoryEntry.entry_type == '요청'):
            if h.id != other['id']:
                h.occurred_at = datetime(2026, 11, 5, 14, 0)
    assert mailbox.fix_record_times() == {'checked': 1, 'changed': 1}
    rec = [h for h in store.list_history(t['id']) if h['entry_type'] == '요청' and h['id'] != other['id']][0]
    assert rec['occurred_at'].startswith('2026-11-05 14:00')  # 보기만 하면 그대로
    assert mailbox.fix_record_times(apply=True)['changed'] == 1
    rec = [h for h in store.list_history(t['id']) if h['id'] == rec['id']][0]
    assert rec['occurred_at'].startswith(m['mail_at'])
    assert store.get_history(other['id'])['occurred_at'].startswith('2026-11-01 10:00')  # 사람이 쓴 기록은 그대로
    assert mailbox.fix_record_times()['changed'] == 0


ABSENCE_HTML = ('<table><tr><th>성명</th><th>구분</th><th>일정</th></tr><tr>\n<td>이전무</td>\n'
                '<td>\n교육\n연차\n</td>\n<td>\n11/20 어학교육\n11/22 연차\n</td>\n</tr></table>')


def test_reread_rebuilds_body_from_server_and_keeps_results(monkeypatch):
    pop = FakePOP([_mail('부재 현황', 'a@x', ABSENCE_HTML, mid='<r1@x>'), _mail('그대로', 'b@x', text='본문', mid='<r2@x>')])
    mailbox.fetch_new(connect=lambda cfg: pop, process_now=False)
    by = {m['subject']: m for m in mailbox.list_mails()}
    old_mail, same_mail = by['부재 현황'], by['그대로']
    mailbox._update(old_mail['id'], body='이전무 | 교육 연차 | 11/20 어학교육 11/22 연차',  # 예전 변환으로 저장된 본문
                    suggestion={'absences': [{'person': '이전무'}]})
    pasted = mailbox.InboundMail(uidl='paste-1', subject='붙여넣음', body='x', status='review')
    with db.SessionLocal() as s:
        s.add(pasted)
        s.commit()
        pasted_id = pasted.id

    dry = mailbox.reread([old_mail['id'], same_mail['id'], pasted_id], connect=lambda cfg: pop, dry_run=True)
    assert (dry['updated'], dry['same'], dry['missing']) == (1, 1, 1)
    assert mailbox.get_mail(old_mail['id'])['body'].startswith('이전무 | 교육 연차')  # 셈만

    r = mailbox.reread([old_mail['id'], same_mail['id'], pasted_id], connect=lambda cfg: pop)
    assert (r['updated'], r['same'], r['missing'], r['updated_ids']) == (1, 1, 1, [old_mail['id']])
    m = mailbox.get_mail(old_mail['id'])
    assert '이전무 | 교육 | 11/20 어학교육\n이전무 | 연차 | 11/22 연차' in m['body']
    assert m['suggestion']['absences'] == [{'person': '이전무'}]  # 분석 결과는 그대로
    assert pop.quit_called


def test_reread_by_date_and_busy_lock(monkeypatch, tmp_path):
    import fcntl
    import os
    pop = FakePOP([_mail('부재 현황', 'a@x', ABSENCE_HTML, mid='<r1@x>')])
    mailbox.fetch_new(connect=lambda cfg: pop, process_now=False)
    assert mailbox.reread(since='2026-10-24', connect=lambda cfg: pop)['checked'] == 0  # 메일 날짜 10/23
    assert mailbox.reread(since='2026-10-01', connect=lambda cfg: pop)['checked'] == 1
    with open(os.path.join(str(tmp_path), '.mail_fetch.lock'), 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ValueError, match='가져오는 중'):
            mailbox.reread(since='2026-10-01', connect=lambda cfg: pop)


def test_reread_message():
    import app  # noqa: F401 — 페이지 등록
    from pages import inbox
    msg, color = inbox.reread_message({'updated': 2, 'same': 1, 'missing': 1})
    assert '바뀐 메일 2통' in msg and '원문이 없는 메일 1통' in msg and '다시 분석' in msg and color == 'success'
    assert inbox.reread_message({'updated': 0, 'same': 3, 'missing': 0})[1] == 'info'


def test_html_original_is_kept_and_body_is_rebuilt_when_reading_improves(monkeypatch):
    from services import mail_text
    pop = FakePOP([_mail('부재 현황', 'a@x', '<style>p{color:red}</style><script>x()</script>' + ABSENCE_HTML,
                         mid='<h1@x>')])
    mailbox.fetch_new(connect=lambda cfg: pop, process_now=False)
    mid = mailbox.list_mails()[0]['id']
    page = mailbox.mail_html(mid)
    assert '<table>' in page and '<script' not in page and '<style' not in page
    assert mailbox.get_mail(mid)['has_html']
    # 예전 방식으로 만든 본문 → 열 때 원문에서 지금 방식으로 다시
    mailbox._update(mid, body='이전무 | 교육 연차 | 11/20 어학교육 11/22 연차', body_ver=0)
    body = mailbox.get_mail(mid)['body']
    assert '이전무 | 교육 | 11/20 어학교육\n이전무 | 연차 | 11/22 연차' in body
    monkeypatch.setattr(mail_text, 'html_body_text', lambda h: pytest.fail('이미 지금 방식이면 다시 만들지 않는다'))
    assert mailbox.get_mail(mid)['body'] == body


def test_old_mail_without_html_gets_it_from_reread():
    pop = FakePOP([_mail('부재 현황', 'a@x', ABSENCE_HTML, mid='<h2@x>')])
    mailbox.fetch_new(connect=lambda cfg: pop, process_now=False)
    mid = mailbox.list_mails()[0]['id']
    mailbox._update(mid, body_html='', body_ver=0)  # 원문을 저장하기 전에 받은 메일
    assert not mailbox.get_mail(mid)['has_html']
    assert mailbox.reread([mid], connect=lambda cfg: pop)['updated'] == 1
    assert '<table>' in mailbox.mail_html(mid)


def test_link_addresses_stay_in_body_text():
    from services import mail_text
    text = mail_text.html_to_text('<p>부재 일정은 <a href="https://wiki.x/pages/123">여기</a> 참고. '
                                  '<a href="https://a.b/c">https://a.b/c</a> <a href="mailto:x@y">메일</a></p>'
                                  '<table><tr><td><a href="https://w/p/1">현황</a></td><td>b</td></tr></table>')
    assert text == '부재 일정은 여기 (https://wiki.x/pages/123) 참고. https://a.b/c 메일\n\n현황 (https://w/p/1) | b'


def test_html_view_blocks_outside_resources():
    import app  # noqa: F401 — 페이지 등록
    from pages import inbox
    pop = FakePOP([_mail('부재 현황', 'a@x', ABSENCE_HTML, mid='<h3@x>')])
    mailbox.fetch_new(connect=lambda cfg: pop, process_now=False)
    mid = mailbox.list_mails()[0]['id']
    doc, style = inbox.show_html(mid, 0)
    assert doc.startswith('<meta http-equiv="Content-Security-Policy"') and '<table>' in doc and style == {}
    assert inbox.show_html(None, 0) == ('', {'display': 'none'})


def test_html_view_drops_outside_images():
    import app  # noqa: F401 — 페이지 등록
    from pages import inbox
    pop = FakePOP([_mail('그림', 'a@x', '<p>x</p><img src="https://track.example/p.gif"><img src="cid:1">', mid='<h4@x>')])
    mailbox.fetch_new(connect=lambda cfg: pop, process_now=False)
    doc, _ = inbox.show_html(mailbox.list_mails()[0]['id'], 0)
    assert 'track.example' not in doc and 'cid:1' in doc



def test_editing_registered_rows_updates_them_instead_of_adding():
    m = _review_mail()
    rows = [{'title': '보고서 준비', 'due': '2026-11-20', 'assignee': '김담당'}, {'title': '자료 회신', 'due': '', 'assignee': ''}]
    r = mailbox.register_tasks(m['id'], rows, None, '나')
    assert len(r['created']) == 2 and r['updated'] == []
    rows = mailbox.get_mail(m['id'])['suggestion']['tasks']
    assert [x['task_id'] for x in rows] == [str(i) for i in r['created']]
    # 등록한 줄의 제목·기한·담당을 고쳐 다시 등록 → 그 업무를 고친다 (새로 만들지 않음)
    rows[0] = {**rows[0], 'title': '보고서 최종본 준비', 'due': '2026-11-25', 'assignee': '이담당, 박담당'}
    r2 = mailbox.register_tasks(m['id'], rows, None, '나')
    assert r2 == {'created': [], 'updated': [r['created'][0]]}
    t = store.get_task(r['created'][0])
    assert (t['title'], t['due_date'], [a['name'] for a in t['assignees']]) == \
        ('보고서 최종본 준비', '2026-11-25', ['이담당', '박담당'])
    with pytest.raises(ValueError, match='바뀐 내용이 없습니다'):
        mailbox.register_tasks(m['id'], mailbox.get_mail(m['id'])['suggestion']['tasks'], None, '나')
    with pytest.raises(ValueError, match='날짜 형식'):
        mailbox.register_tasks(m['id'], [{**rows[0], 'due': '11월 말'}], None, '나')


def test_editing_registered_absence_updates_it():
    from services import absences
    m = _review_mail()
    kim = store.create_person('김임원', position='상무')
    lee = store.create_person('이임원', position='전무')
    row = {'person': '김임원', 'kind': '교육', 'start_date': '2026-11-20', 'end_date': '2026-11-20'}
    assert mailbox.apply_absences(m['id'], [row], '나')['added'] == 1
    saved = mailbox.get_mail(m['id'])['suggestion']['absences'][0]
    aid = int(saved['absence_id'])
    # 종류·기간·임원을 고쳐 다시 등록 → 그 부재를 고친다
    fixed = {**saved, 'person': '이임원', 'kind': '휴가', 'end_date': '2026-11-21'}
    assert mailbox.apply_absences(m['id'], [fixed], '나') == {'added': 0, 'updated': 1, 'same': 0, 'unknown': 0}
    got = absences.list_range('2026-11-01', '2026-11-30')
    assert [(a['id'], a['person_id'], a['kind'], a['end_date']) for a in got] == [(aid, lee['id'], '휴가', '2026-11-21')]
    assert mailbox.apply_absences(m['id'], [fixed], '나') == {'added': 0, 'updated': 0, 'same': 1, 'unknown': 0}
    # 자동 등록처럼 id 가 없는 줄도 같은 임원·겹치는 기간이면 그 부재를 고친다
    assert mailbox.apply_absences(m['id'], [{'person': '이임원', 'kind': '출장', 'start_date': '2026-11-21'}],
                                  '나')['updated'] == 1
    assert [a['kind'] for a in absences.list_range('2026-11-01', '2026-11-30')] == ['출장']
    assert kim['id'] != lee['id']


def test_table_rows_show_registered_and_edited_state():
    import app  # noqa: F401 — 페이지 등록
    from components import absence_ui
    from pages import inbox
    m = _review_mail()
    store.create_person('김임원', position='상무')
    mailbox.apply_absences(m['id'], [{'person': '김임원', 'kind': '교육', 'start_date': '2026-11-20'}], '나')
    row = mailbox.get_mail(m['id'])['suggestion']['absences'][0]
    assert [(r['state'], r['edit']) for r in absence_ui.table_rows([row])] == [('linked', '✎')]
    assert absence_ui.table_rows([{**row, 'kind': '휴가'}])[0]['state_label'].startswith('고침')
    assert [r['reg'] for r in inbox._task_rows([{'title': 'a', 'task_id': '7'}, {'title': 'b'}])] == ['#7 등록됨', '']
    patch = inbox._status_patch([{'state': 'new', 'state_label': '신규'}], ('state', 'state_label'))
    ops = patch.to_plotly_json()['operations']
    assert {(tuple(o['location']), o['params']['value']) for o in ops} == {((0, 'state'), 'new'), ((0, 'state_label'), '신규')}


def test_written_report_mail_records_report_stage():
    """서면 보고 메일로 연결된 업무의 보고 단계를 남긴다 — 날짜는 메일 날짜, 메모는 메일 제목.
    '대기 중'은 단계만, '보고 기록'은 그 단계 보고(대기는 지워짐). 연결 안 된 업무면 먼저 연결."""
    from services import reporting
    pop = FakePOP([_mail('[서면보고] 2027 사업계획', 'boss@x', text='보고드립니다.')])
    mailbox.fetch_new(connect=lambda cfg: pop)
    m = mailbox.list_mails()[0]
    t = reporting.set_target(store.create_task('2027 사업계획')['id'], '실')
    t = reporting.record_from_mail(m['id'], t['id'], '실', wait=True, by='권동혁')
    assert t['id'] in mailbox.get_mail(m['id'])['task_ids']  # 먼저 연결
    p = reporting.progress(t)
    assert p['waiting'] == {'실': '2026-10-23'} and not p['done']
    rec = [h for h in store.list_history(t['id']) if h['title'] == '실 보고 올림 (대기)']
    assert rec and '[서면보고] 2027 사업계획' in rec[0]['content']
    t = reporting.record_from_mail(m['id'], t['id'], '실', by='권동혁')
    p = reporting.progress(t)
    assert p['done'] and p['reached'] == {'실': '2026-10-23'} and not p['waiting']
    with pytest.raises(ValueError):
        reporting.record_from_mail(m['id'], t['id'], '없는 단계')


def test_rule_auto_and_ignore_wait_for_check_and_person_actions_clear_it():
    mailbox.save_rule({'field': 'subject', 'pattern': '뉴스레터', 'action': 'ignore'})
    mailbox.save_rule({'field': 'subject', 'pattern': '[자료요청]', 'action': 'task', 'auto': True})
    pop = FakePOP([_mail('주간 뉴스레터', 'news@x.com', text='소식', mid='<c@x>'),
                   _mail('[자료요청] 실적', 'plan@x.com', text='자료 부탁', mid='<b@x>'),
                   _mail('안내', 'a@x.com', text='참고', mid='<d@x>')])
    mailbox.fetch_new(connect=lambda cfg: pop)
    by = {m['subject']: m for m in mailbox.list_mails()}
    news, req = by['주간 뉴스레터'], by['[자료요청] 실적']
    assert (news['status'], req['status']) == ('ignored', 'auto') and news['auto_check'] and req['auto_check']
    assert not by['안내']['auto_check'] and mailbox.auto_check_count() == 2
    msg = mailbox.reject_auto(news['id'])
    assert mailbox.get_mail(news['id'])['status'] == 'review' and '규칙' in msg
    assert '업무' in mailbox.reject_auto(req['id'])  # 이미 만든 업무는 그대로라고 알린다
    mailbox.ignore(req['id'], '나')  # 사람이 처리하면 확인 끝
    assert not mailbox.get_mail(req['id'])['auto_check'] and mailbox.auto_check_count() == 0


def test_inbox_page_lists_auto_mail_under_review_and_answers_it(monkeypatch):
    import app  # noqa: F401 — 페이지 등록
    from pages import inbox
    mailbox.save_rule({'field': 'subject', 'pattern': '뉴스레터', 'action': 'ignore'})
    pop = FakePOP([_mail('주간 뉴스레터', 'news@x.com', text='소식', mid='<n1@x>'),
                   _mail('주간 뉴스레터 2', 'news@x.com', text='소식', mid='<n2@x>')])
    mailbox.fetch_new(connect=lambda cfg: pop)
    a, b = [m['id'] for m in mailbox.list_mails()]
    assert "'ib-auto-ok'" in str(inbox.layout()) and "'ib-auto-bad'" in str(inbox.layout())  # 읽기 화면에 빠지지 않게
    view, opts, *_ = inbox.render_list('review', 0, 'all', False, inbox.PAGE, '', None, [])
    text = str(view)
    assert '자동 분류 확인' in text and '규칙' in text
    assert next(o['label'] for o in opts if o['value'] == 'review').endswith('· 자동 2')
    style, msg, *_ = inbox.auto_box(a, 0)
    assert style == {} and '자동 분류됨' in str(msg)
    monkeypatch.setattr(inbox, 'ctx', type('C', (), {'triggered_id': 'ib-auto-ok',
                                                     'triggered': [{'value': 1}]})())
    assert inbox.auto_answer(1, None, a, 0)[0] == 1 and inbox.auto_box(a, 0)[0] == {'display': 'none'}
    monkeypatch.setattr(inbox, 'ctx', type('C', (), {'triggered_id': 'ib-auto-bad',
                                                     'triggered': [{'value': 1}]})())
    inbox.auto_answer(None, 1, b, 0)
    assert mailbox.get_mail(b)['status'] == 'review'
    monkeypatch.setattr(inbox, 'ctx', type('C', (), {'triggered_id': 'ib-bulk-ok',
                                                     'triggered': [{'value': 1}]})())
    assert inbox.bulk_action(None, None, 1, [a, b], None, 0)[3] == 'warning'  # 확인할 메일이 남지 않음
