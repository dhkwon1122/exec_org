"""원장님 일정의 보고 기록 — 보고 내용·피드백을 '보고' 이력으로, 관련 업무·보고 단계와 함께."""
import pytest

from services import db, reporting, schedule_records, schedules, store


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    db.configure('sqlite:///' + str(tmp_path / 'test.db'))


def test_record_with_task_marks_director_stage():
    e = schedules.save({'date': '2026-11-27', 'start_time': '14:00', 'title': '2027 사업계획 보고', 'category': '보고'})
    t = reporting.set_target(store.create_task('2027 사업계획')['id'], '대표이사')
    h = schedule_records.add(e['id'], '사업계획 초안 설명', '예산 10% 줄여서 다시 보고', t['id'], '담당자',
                             mark_stage=True)
    assert h['entry_type'] == '보고' and h['task_id'] == t['id']
    assert h['title'] == '원장님 보고: 2027 사업계획 보고' and h['occurred_at'].startswith('2026-11-27 14:00')
    assert '보고 내용:\n사업계획 초안 설명' in h['content'] and '피드백·지시:\n예산 10%' in h['content']
    p = reporting.progress(store.get_task(t['id']))
    assert p['reached'] == {'원장': '2026-11-27'}
    assert [x['entry_type'] for x in store.list_history(t['id'])].count('보고') == 1  # 단계 표시로 기록이 겹치지 않음
    assert [x['id'] for x in schedule_records.for_schedule(e['id'])] == [h['id']]
    assert schedule_records.counts([e['id'], 999]) == {e['id']: 1}


def test_record_without_task_and_validation():
    store.create_person('김상무')
    e = schedules.save({'date': '2026-11-27', 'title': '현안 보고', 'attendees': '김상무'})
    h = schedule_records.add(e['id'], feedback='다음 주 다시')  # 업무 없이 — 참석한 임원에 연결
    assert h['task_id'] is None and h['occurred_at'].startswith('2026-11-27 09:00')
    assert [p['name'] for p in store.get_history(h['id'])['people']] == ['김상무']
    lone = schedules.save({'date': '2026-11-27', 'title': '혼자 보고'})
    with pytest.raises(ValueError, match='관련 업무'):
        schedule_records.add(lone['id'], '내용')
    plain = store.create_task('보고 업무 아님')
    schedule_records.add(e['id'], '내용', task_id=plain['id'], mark_stage=True)
    assert store.get_task(plain['id'])['report_log'] == {}  # 보고 업무가 아니면 단계는 건드리지 않음
    with pytest.raises(ValueError):
        schedule_records.add(e['id'], ' ', ' ')
    with pytest.raises(ValueError):
        schedule_records.add(999, '내용')
    with pytest.raises(ValueError):
        schedule_records.add(e['id'], '내용', task_id=999)


def test_people_schedule_does_not_mark_director_stage():
    e = schedules.save({'date': '2026-11-27', 'title': '피플팀장 보고'}, owner='people')
    t = reporting.set_target(store.create_task('인사 제도')['id'], '원장')
    h = schedule_records.add(e['id'], '내용', task_id=t['id'], mark_stage=True)
    assert h['title'].startswith('피플팀장 보고:') and store.get_task(t['id'])['report_log'] == {}


def _mail(subject, body, mail_date='2026-11-26'):
    from services.db import InboundMail
    with db.SessionLocal() as s:
        m = InboundMail(uidl=subject, subject=subject, sender='비서실 <sec@x.com>', body=body, status='review',
                        mail_date=mail_date, suggestion='{}')
        s.add(m)
        s.commit()
        return m.id


def test_link_mail_reuses_task_record_or_creates_one():
    from services import mailbox
    e = schedules.save({'date': '2026-11-27', 'start_time': '14:00', 'title': '2027 사업계획 보고'})
    other = schedules.save({'date': '2026-12-30', 'title': '먼 일정'})
    t = store.create_task('2027 사업계획')
    mid = _mail('사업계획 보고 자료', '첨부 보고 자료입니다')
    near = schedule_records.schedules_near('2026-11-26')
    assert [x['id'] for x in near] == [e['id']]  # 2주 밖 일정은 빠짐
    assert schedule_records.schedule_label(near[0]) == '원장님 · 11-27 14:00 2027 사업계획 보고'
    mailbox.link_task(mid, t['id'], '담당자')  # 이미 업무 기록으로 옮긴 메일
    res = schedule_records.link_mail(e['id'], mid, '담당자')
    assert not res['created'] and len(res['history_ids']) == 1
    recs = schedule_records.for_schedule(e['id'])
    assert [r['id'] for r in recs] == res['history_ids'] and recs[0]['task_id'] == t['id']
    assert len([h for h in store.list_history(t['id']) if h['entry_type'] == '요청']) == 1  # 기록이 겹치지 않음
    assert [x['id'] for x in schedule_records.linked_schedules(mailbox.get_mail(mid))] == [e['id']]
    # 업무에 연결하지 않은 메일 — 고른 업무에 새 기록
    mid2 = _mail('원장님 피드백 정리', '예산 10% 조정')
    res = schedule_records.link_mail(e['id'], mid2, '담당자', task_id=t['id'])
    assert res['created']
    h = store.get_history(res['history_ids'][0])
    assert h['task_id'] == t['id'] and h['title'] == '원장님 일정 · 원장님 피드백 정리'
    assert h['occurred_at'].startswith('2026-11-26')  # 메일 받은 날
    assert len(schedule_records.for_schedule(e['id'])) == 2
    assert other['id'] not in [x['id'] for x in schedule_records.linked_schedules(mailbox.get_mail(mid2))]
    # 업무도 임원도 없으면 안내
    mid3 = _mail('일반 공지', '내용')
    with pytest.raises(ValueError, match='업무나 임원'):
        schedule_records.link_mail(e['id'], mid3)
    with pytest.raises(ValueError):
        schedule_records.link_mail(9999, mid3)


def test_search_finds_schedules_outside_two_weeks_by_text_or_date():
    near = schedules.save({'date': '2026-11-27', 'title': '사업계획 보고'})
    far = schedules.save({'date': '2026-03-05', 'title': '사업계획 착수 보고', 'location': '대회의실'})
    people = schedules.save({'date': '2026-03-05', 'title': '면담'}, owner='people')
    found = schedule_records.search_schedules('사업계획', '2026-11-26')
    assert [x['id'] for x in found] == [near['id'], far['id']]  # 메일 날짜에 가까운 일정 먼저
    assert [x['id'] for x in schedule_records.search_schedules('대회의실', '2026-11-26')] == [far['id']]
    by_day = {x['id'] for x in schedule_records.search_schedules('3/5', '2026-11-26')}
    assert by_day == {far['id'], people['id']}  # 날짜만 치면 그날 일정(두 사람 모두)
    assert {x['id'] for x in schedule_records.search_schedules('2026-03-05')} == by_day
    assert schedule_records.search_schedules('', '2026-11-26') == []
    assert schedule_records.search_schedules('13/40', '2026-11-26') == []
    assert schedule_records.schedule_label(far, full_date=True) == '원장님 · 2026-03-05 사업계획 착수 보고'


def test_inbox_schedule_dropdown_adds_search_results(monkeypatch):
    import app  # noqa: F401
    from pages import inbox
    near = schedules.save({'date': '2026-11-27', 'title': '사업계획 보고'})
    far = schedules.save({'date': '2026-03-05', 'title': '사업계획 착수 보고'})
    mid = _mail('사업계획 보고 자료', '첨부')
    monkeypatch.setattr(inbox, 'ctx', type('C', (), {'triggered_id': 'ib-sel'})())
    opts, value, _ = inbox.render_sched_links(mid, 0, None, None, [])
    assert [o['value'] for o in opts] == [near['id']] and value is None
    monkeypatch.setattr(inbox, 'ctx', type('C', (), {'triggered_id': 'ib-link-sched'})())
    opts, value, linked = inbox.render_sched_links(mid, 0, '3/5', far['id'], [])
    assert [o['value'] for o in opts] == [near['id'], far['id']] and '3/5' in opts[1]['search']
    assert '2주 밖' in opts[1]['label'] and value is inbox.no_update and linked is inbox.no_update
    # 검색어를 바꿔도 이미 고른 일정은 목록에 남는다
    keep = {'label': 'x', 'value': far['id']}
    opts, *_ = inbox.render_sched_links(mid, 0, '없는일정', far['id'], [keep])
    assert keep in opts
