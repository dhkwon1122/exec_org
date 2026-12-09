"""리더급 기간 — 보직·직책 기간으로 기준일 명단 (services/leader_terms.py), People in SAIT 이력으로 기간 만들기."""
from datetime import date

import pytest

from services import db, leader_sync, leader_terms as lt, leaders, store
from tests.test_leaders import TEAM, _team, env  # noqa: F401 — 같은 가짜 People in SAIT


def _names(day, **kw):
    return [r['성명'] for r in lt.roster(day, **kw)]


def test_roster_by_post_and_title_periods():
    a = store.create_person('가팀장', role='leader', source_id='A1')
    b = store.create_person('나마스터', role='leader', source_id='B1')
    lt.add_term(a['id'], lt.POST, '그룹장', '2024-01-01', '2025-06-30', org_levels={1: 'AI센터', 2: 'AI팀'}, layer=2,
                values={'과제구분': '선행'})
    lt.add_term(a['id'], lt.POST, 'PM', '2025-07-01', '', org_levels={1: 'AI센터', 2: 'AI팀', 3: '비전파트'}, layer=3,
                values={'과제구분': '양산'})
    lt.add_term(b['id'], lt.TITLE, 'R.Master', '2025-01-01', '')
    assert _names('2023-12-31') == []
    r = {x['성명']: x for x in lt.roster('2024-06-01')}
    assert list(r) == ['가팀장']
    g = r['가팀장']
    assert (g['Platform'], g['그룹'], g['과제/파트명']) == ('AI센터', 'AI팀', '')
    assert (g['보직구분'], g['보직상세'], g['직책구분']) == ('4. 그룹장/PL', '40. 그룹장', '9. 일반')
    assert g['과제구분'] == '선행' and g['보직 수행시작일'] == '2024-01-01' and g['보직 수행기간'] == '0.4년'
    r = {x['성명']: x for x in lt.roster('2025-08-01')}
    assert set(r) == {'가팀장', '나마스터'}
    assert r['가팀장']['과제/파트명'] == '비전파트' and r['가팀장']['보직상세'] == '51. PM(공식)' and r['가팀장']['과제구분'] == '양산'
    m = r['나마스터']
    assert m['직책구분'] == '3. Research Master' and m['보직구분'] == '9. 일반' and m['직책 수행시작일'] == '2025-01-01'
    assert m['직책 수행기간'] == '0.6년'
    # 칸 고치기 — 그날 기간의 값으로 (다른 기간은 그대로), 사람 칸은 사람에게
    lt.set_cell('2025-08-01', a['id'], '과제명', '비전 과제')
    lt.set_cell('2025-08-01', a['id'], 'Knox ID', 'ga.tj')
    assert lt.roster_row(a['id'], '2025-08-01')['과제명'] == '비전 과제'
    assert lt.roster_row(a['id'], '2024-06-01')['과제명'] == '' and lt.roster_row(a['id'], '2024-06-01')['Knox ID'] == 'ga.tj'
    lt.set_cell('2025-08-01', a['id'], '보직 수행시작일', '2025.7.15')
    assert lt.roster_row(a['id'], '2025-08-01')['보직 수행시작일'] == '2025-07-15'
    lt.set_cell('2025-08-01', b['id'], '직책구분', '임원 Master')
    assert lt.roster_row(b['id'], '2025-08-01')['직책구분'] == '1. 임원/Master'
    with pytest.raises(ValueError, match='기간'):
        lt.set_cell('2025-08-01', a['id'], '보직 수행기간', '')
    # 명단에서 빼기 — 그날부터 (전날로 끝), 다시 넣기 — 지난 기간을 이어서
    assert lt.leave([a['id']], '2026-01-01') == ['가팀장']
    assert _names('2025-12-31') == ['나마스터', '가팀장'] and _names('2026-01-01') == ['나마스터']  # 임원/Master 가 맨 위
    assert '가팀장' in _names('2026-01-01', include_former=True)
    assert lt.join([a['id']], '2026-03-01') == ['가팀장']
    again = lt.roster_row(a['id'], '2026-03-01')
    assert again['과제/파트명'] == '비전파트' and again['보직 수행시작일'] == '2026-03-01' and again['과제명'] == '비전 과제'
    assert lt.roster_row(a['id'], '2026-02-01') is None
    with pytest.raises(ValueError):
        lt.add_term(a['id'], lt.POST, '', '2026-05-01', '2026-04-01')
    with pytest.raises(ValueError):
        lt.add_term(b['id'], lt.TITLE, '', '2026-05-01')


def test_sait_history_to_terms_and_first_time_seed():
    leader_sync.sync_leaders()  # 처음 — 지금 명단(서마스터 R.Master 포함)도 기간으로
    by = {r['성명']: r for r in lt.roster(date.today().isoformat())}
    assert set(by) == {'박팀장', '정그룹', '서마스터'}
    park = by['박팀장']
    assert park['보직 수행시작일'] == '2026-06-30' and park['그룹'] == 'AI팀' and park['구분'] == 'R&D'
    assert (by['정그룹']['보직구분'], by['정그룹']['보직상세']) == ('3. 팀장', '31. 팀장')  # 두 조직 — 큰 보직(팀장)
    assert by['서마스터']['직책구분'] == '3. Research Master'  # R.Master 직급 → 3
    # 지난 직책자(최예전 — 조직이 없어짐)는 지난 리더로 만들어 그때 명단에
    assert set(_names('2026-07-15')) == {'박팀장', '최예전', '서마스터'}  # 서마스터 — 시작일 모름(비움)
    choi = next(r for r in lt.roster('2026-07-15') if r['성명'] == '최예전')
    assert choi['그룹'] == '소재팀' and choi['보직 수행시작일'] == '2026-06-30'
    assert lt.roster_row(choi['id'], '2026-09-30') is None  # 9/30 스냅샷에서 조직이 지워짐 → 9/29 까지
    # 고친 기간은 다시 불러와도 그대로, 고치지 않은 불러온 기간은 새로
    pid = park['id']
    post = next(t for t in lt.terms_of(pid) if t['kind'] == lt.POST)
    lt.update_term(post['id'], start='2026-01-01')
    lt.set_cell('', pid, '과제구분', '선행')
    leader_sync.sync_leaders()
    posts = [t for t in lt.terms_of(pid) if t['kind'] == lt.POST]
    assert len(posts) == 1 and posts[0]['start'] == '2026-01-01' and posts[0]['edited']
    assert lt.roster_row(pid)['과제구분'] == '선행'
    # 임원 — researchers 의 임원 직급 달로 '임원/Master' 직책 (지금 임원이면 끝 없음)
    kim = store.create_person('김영수', position='부사장', role='exec', source_id='E001')
    leader_sync.sync_terms()
    t = [t for t in lt.terms_of(kim['id']) if t['kind'] == lt.TITLE]
    assert [(x['title'], x['start'], x['end']) for x in t] == [('1. 임원/Master', '2026-09-01', '')]
    k = lt.roster_row(kim['id'], '2026-09-30')
    assert (k['직책구분'], k['보직구분'], k['보직상세']) == ('1. 임원/Master', '3. 팀장', '32. 센터장')  # 센터장 보직도


def test_seed_without_sait_keeps_current_list(monkeypatch):
    a = leaders.add_leader('한직접', '파트장', '경영지원팀')
    leaders.save_status(a['id'], '과제구분', '기반')
    leaders.save_status(a['id'], '직책구분', 'R.Master')
    assert lt.seed_from_current() == 1 and lt.seed_from_current() == 0
    r = lt.roster_row(a['id'])
    assert r['직책구분'] == '3. Research Master' and r['과제구분'] == '기반'
    assert lt.roster_row(a['id'], '2000-01-01')['성명'] == '한직접'  # 시작일을 모르면 비워 — 어느 기준일에도


def test_seed_keeps_hand_typed_title_kinds():
    """직책구분을 손으로 적어 둔 사람 — 목록 이름은 코드로, 그 밖은 적은 그대로, '보직장'만 적은 사람은 보직으로."""
    cases = {'가마스터': 'Master', '나수석': '수석', '다보직': '보직장'}
    ids = {}
    for n, kind in cases.items():
        ids[n] = leaders.add_leader(n, '', 'AI팀')['id']
        leaders.save_person_status(ids[n], '직책구분', kind)
    lt.ensure()
    got = {n: (lt.roster_row(pid) or {}).get('직책구분') for n, pid in ids.items()}
    assert got == {'가마스터': '1. 임원/Master', '나수석': '수석', '다보직': '9. 일반'}
    assert lt.roster_row(ids['다보직'])['보직구분'] != '9. 일반'  # 보직 기간이 생김


def test_post_holder_change_and_exec_leaving(env):
    """조직은 그대로 보직장만 바뀜 → 앞 사람은 바뀐 스냅샷 전날까지, 새 사람은 그날부터.
    임원/Master — 임원 직급인 달이 끊기면(전출·퇴임) 그 마지막 달 말일까지."""
    from tests.test_leaders import COLS, PEOPLE, _text_table
    new_holder = ('AI팀', 'R&D', 'AI센터', 'AI팀', '', '1010', 'D-AI', 'D-C', '2', 'L004', '한직접', '팀장', '',
                  '2026', '12', '31')
    _team(env, TEAM + [new_holder])
    gone = [('E002', '이전무', '전략기획실', 'D01', '상무', '', '', '재직', '2026', str(m), 'Y', '1966', '1990-03-01', '')
            for m in (6, 7, 8)]
    _text_table(env, 'researchers', COLS, PEOPLE + gone)
    han = store.create_person('한직접', role='leader', source_id='L004')
    leader_sync.sync_leaders()
    park = next(r for r in lt.roster('2026-12-30') if r['성명'] == '박팀장')
    assert park['그룹'] == 'AI팀' and park['보직구분'] == '3. 팀장'
    assert '박팀장' not in _names('2026-12-31')
    h = lt.roster_row(han['id'], '2026-12-31')
    assert (h['그룹'], h['보직상세'], h['보직 수행시작일']) == ('AI팀', '31. 팀장', '2026-12-31')
    lee = [r for r in lt.roster('2026-08-31') if r['성명'] == '이전무']
    assert lee and lee[0]['직책구분'] == '1. 임원/Master'
    assert '이전무' not in _names('2026-09-01')


def test_codes_for_title_and_post_with_free_text():
    """직책구분 1·2·3·9, 보직구분 1~6·9, 보직상세 10~61 — 코드·이름·흔한 말로 맞추고, 목록에 없는 말은 적은 그대로."""
    from services import leader_codes as lc
    assert [lc.norm_title(v) for v in ('R. Master', 'DE', '임원 / Master', 'Master', '2', '3', '9', '수석', '')] == \
        ['3. Research Master', '2. Distinguished Engineer', '1. 임원/Master', '1. 임원/Master',
         '2. Distinguished Engineer', '3. Research Master', '9. 일반', '수석', '']
    # 예전 코드 값 — 번호가 바뀌었다 (2. DE/R.Master → 3, 3. 일반 → 9)
    assert [lc.norm_title(v) for v in ('2. DE/R.Master', '3. 일반', '3.일반', 'Research Master', 'distinguished engineer')] == \
        ['3. Research Master', '9. 일반', '9. 일반', '3. Research Master', '2. Distinguished Engineer']
    assert [lc.norm_kind(v) for v in ('3', '팀장', 'PL', '파트장(비공식)', 'TF')] == \
        ['3. 팀장', '3. 팀장', '4. 그룹장/PL', '6. 파트장/PM(비공식)', 'TF']
    # 5 는 파트장/PM(공식) — 예전 이름(파트장/TL(공식))·파트장/PM 으로 적어도 5
    assert [lc.norm_kind(v) for v in ('5. 파트장/TL(공식)', '파트장/TL(공식)', '파트장/PM', 'TL', '파트장/PM(비공식)')] == \
        ['5. 파트장/PM(공식)'] * 4 + ['6. 파트장/PM(비공식)']
    assert [lc.norm_detail(v) for v in ('20', '센터장', 'T/F장', 'pm', '61 PM(비공식)', '본부장')] == \
        ['20. 센터장', '32. 센터장', '42. T/F장', '51. PM(공식)', '61. PM(비공식)', '본부장']
    assert [lc.detail_from(t, layer) for t, layer in (('플랫폼장', 1), ('센터장', 1), ('센터장', 0), ('PL', 3),
                                                      ('파트장', 3), ('부원장', 0), ('본부장', 1))] == \
        ['30. 플랫폼장', '32. 센터장', '20. 센터장', '41. PL', '50. 파트장(공식)', '11. 부원장', '본부장']
    assert lc.kind_from('42. T/F장') == '4. 그룹장/PL' and lc.kind_from('본부장', 1) == '3. 팀장'

    a = leaders.add_leader('가마스터', '', 'AI팀')
    b = leaders.add_leader('나팀장', '팀장', 'AI팀')
    lt.ensure()
    lt.add_term(b['id'], lt.POST, '팀장', '2026-01-01', org_levels={1: 'AI센터', 2: 'AI팀'}, layer=2)
    r = lt.roster_row(b['id'])
    assert (r['보직구분'], r['보직상세'], r['직책구분']) == ('3. 팀장', '31. 팀장', '9. 일반')
    # 표에서 고치기 — 보직상세를 바꾸면 보직구분도 따라가고, 보직구분만 따로 고칠 수도
    lt.set_cell('', b['id'], '보직상세', '42')
    r = lt.roster_row(b['id'])
    assert (r['보직구분'], r['보직상세']) == ('4. 그룹장/PL', '42. T/F장') and '보직상세' in r['edited']
    lt.set_cell('', b['id'], '보직구분', '사업부장')
    assert lt.roster_row(b['id'])['보직구분'] == '1. 사업부장'
    lt.set_cell('', b['id'], '보직구분', '')  # 비우면 다시 보직상세로
    lt.set_cell('', b['id'], '보직상세', '')  # 비우면 다시 보직명으로 — 42 를 고를 때 보직명도 T/F장 이 됐다
    assert lt.roster_row(b['id'])['보직상세'] == '42. T/F장'
    lt.set_cell('', b['id'], '보직상세', '연구소장')  # 주관식
    assert (lt.roster_row(b['id'])['보직상세'], lt.roster_row(b['id'])['보직구분']) == ('연구소장', '4. 그룹장/PL')  # 보직명(T/F장)으로
    with pytest.raises(ValueError, match='끝내세요'):
        lt.set_cell('', b['id'], '보직구분', '9')
    # 보직이 없는 사람에게 보직구분을 적으면 그날부터 보직
    lt.set_cell('', a['id'], '보직구분', '6')
    assert lt.roster_row(a['id'])['보직구분'] == '6. 파트장/PM(비공식)'
    # 직책 — 코드로, 주관식도 그대로
    lt.set_cell('', a['id'], '직책구분', 'R.Master')
    assert lt.roster_row(a['id'])['직책구분'] == '3. Research Master'
    lt.set_cell('', a['id'], '직책구분', '수석')
    assert lt.roster_row(a['id'])['직책구분'] == '수석'
    with pytest.raises(ValueError, match='끝내세요'):
        lt.set_cell('', a['id'], '직책구분', '9')


def test_old_title_names_and_post_marks_are_migrated():
    """예전 값 — 직책 '임원/Master'·'R.Master'·'DE'·'일반' 은 코드 값으로, 사람에게 붙은 보직장 O 는 보직 기간으로."""
    import json
    from services.db import LeaderTerm, Person
    a = leaders.add_leader('가예전', '', 'AI팀')
    b = leaders.add_leader('나예전', '파트장', 'AI팀')
    with db.SessionLocal() as s:
        s.get(Person, b['id']).leader_manual = json.dumps({'보직장': 'O', 'PM/파트장': 'O', '직책구분': '보직장'},
                                                          ensure_ascii=False)
        s.commit()
    lt.ensure()
    assert (lt.roster_row(b['id'])['보직구분'], lt.roster_row(b['id'])['보직상세']) == ('5. 파트장/PM(공식)', '50. 파트장(공식)')
    with db.SessionLocal() as s:
        for t, name in ((s.get(LeaderTerm, lt.terms_of(a['id'])[0]['id']), 'R.Master'),):
            t.title = name
        s.add(LeaderTerm(person_id=a['id'], kind='직책', title='DE', source='manual'))
        s.add(LeaderTerm(person_id=a['id'], kind='직책', title='2. DE/R.Master', source='manual'))  # 예전 코드 값
        s.add(LeaderTerm(person_id=a['id'], kind='직책', title='3. 일반', source='manual'))
        s.commit()
    lt.ensure()
    assert sorted(t['title'] for t in lt.terms_of(a['id'])) == \
        ['2. Distinguished Engineer', '3. Research Master', '3. Research Master', '9. 일반']


def test_roster_sorted_by_org_code_then_post_detail():
    """조직 건제 순(조직코드 오름차순) → 같은 조직이면 보직상세 순 → 보직 없는 사람."""
    from services import leader_codes as lc
    assert [lc.detail_rank(d, k) for d, k in (('31. 팀장', ''), ('연구소장', '3. 팀장'), ('본부장', ''), ('', '9. 일반'))] == \
        [31.0, 39.0, 70.0, 99.0]
    ppl = {n: store.create_person(n, role='leader', source_id=n)['id'] for n in ('가PM', '나팀장', '다PL', '라없음', '마타조직')}
    lt.ensure()
    team, other = [1010, '1010', 0, 'AI팀'], [900, '900', 0, '기획팀']
    for n, title, order in (('가PM', 'PM', team), ('나팀장', '팀장', team), ('다PL', 'PL', team),
                            ('마타조직', '파트장', other)):
        lt.add_term(ppl[n], lt.POST, title, '2026-01-01', org_levels={2: 'AI팀'}, layer=2, values={'_order': order})
    from services.db import Person
    with db.SessionLocal() as s:  # 보직 없는 사람 — 소속 조직(AI팀) 코드로
        import json
        s.get(Person, ppl['라없음']).leader_info = json.dumps({'_order': team})
        s.commit()
    assert _names('2026-06-01') == ['마타조직', '나팀장', '다PL', '가PM', '라없음']


def test_org_order_follows_latest_org_codes(env):
    """Researcher-board 는 저장할 때마다 조직코드를 다시 매긴다 — 기간에 남긴 옛 열쇠가 아니라 마지막으로 불러온
    조직코드로 정렬 (고쳐서 그대로 두는 기간·직접 넣은 보직·보직 없는 사람 모두)."""
    leader_sync.sync_leaders()
    today = date.today().isoformat()
    assert [n for n in _names(today) if n in ('박팀장', '정그룹')] == ['박팀장', '정그룹']  # 1010 < 2000
    jung = next(r for r in lt.roster(today) if r['성명'] == '정그룹')
    for t in lt.terms_of(jung['id']):  # 고쳐 둔 기간 — 다시 불러와도 그대로 (옛 열쇠를 품고 있음)
        if t['kind'] == lt.POST:
            lt.update_term(t['id'], note='확인')
            lt.update_term(t['id'], start=t['start'])
    renum = [r[:5] + (('0500',) if r[6] in ('D-S', 'D-S1') else (r[5],)) + r[6:] for r in TEAM]  # 반도체 쪽을 앞으로
    _team(env, renum)
    leader_sync.sync_leaders()
    assert [n for n in _names(today) if n in ('박팀장', '정그룹')] == ['정그룹', '박팀장']


def test_clearing_a_cell_saves_blank(env):
    """칸을 비우기만 해도 저장 — 불러온 값(구분·과제명)·다른 기간·사람에게 붙은 값이 다시 나오지 않는다.
    조직 칸(Platform·그룹·과제/파트명)은 비우면 보직의 조직으로. 다시 적으면 그 값."""
    leader_sync.sync_leaders()
    r = next(x for x in lt.roster() if x['과제명'] and x['구분'])
    pid = r['id']
    lt.set_cell('', pid, '과제명', '')
    lt.set_cell('', pid, '구분', '')
    got = lt.roster_row(pid)
    assert (got['과제명'], got['구분']) == ('', '') and {'과제명', '구분'} <= set(got['edited'])
    leader_sync.sync_leaders()  # 다시 불러와도 빈 값 그대로
    assert (lt.roster_row(pid)['과제명'], lt.roster_row(pid)['구분']) == ('', '')
    assert next(x for x in leaders.list_status() if x['id'] == pid)['과제명'] == ''
    lt.set_cell('', pid, '과제명', '새 과제')
    assert lt.roster_row(pid)['과제명'] == '새 과제' and lt.roster_row(pid)['구분'] == ''
    lt.set_cell('', pid, 'Platform', '')
    assert lt.roster_row(pid)['Platform'] == r['Platform']


def test_no_post_hides_member_count(env):
    """보직구분이 9. 일반(보직 없음·해제)이면 부서원 수를 보이지 않는다 — 보직이 있으면 그대로."""
    leader_sync.sync_leaders()
    r = next(x for x in lt.roster() if x['부서원 수'] and x['보직구분'] != lt.NO_POST)
    pid, count = r['id'], r['부서원 수']
    assert all(x['부서원 수'] == '' for x in lt.roster() if x['보직구분'] == lt.NO_POST)
    lt.add_term(pid, lt.TITLE, 'R.Master', '2020-01-01', '')  # 보직이 끝나도 직책으로 명단에 남는다
    for t in lt.terms_of(pid):
        if t['kind'] == lt.POST:
            lt.delete_term(t['id'])
    row = lt.roster_row(pid)
    assert row['보직구분'] == lt.NO_POST and row['부서원 수'] == ''
    assert next(x for x in leaders.list_status() if x['id'] == pid)['부서원 수'] == ''
    lt.set_cell('', pid, '보직구분', '3')  # 다시 보직 — 부서원 수가 보인다
    assert lt.roster_row(pid)['부서원 수'] == count


def test_member_count_is_whole_part_org(env):
    """부서원 수 — 과제/파트명에 적힌 조직(3단계)의 부서원 전체(하위 조직·본인 포함). 3단계가 없으면 맡은 조직."""
    from tests.test_leaders import PEOPLE, _text_table
    from tests.test_people_sync import COLS
    people = [p if p[0] != 'M001' else p[:3] + ('일반파트',) + p[4:] for p in PEOPLE]  # 서마스터 → 일반파트 소속
    people.append(('P001', '오파트', '일반파트', '일반파트', 'CL3', '', '', '재직', '2026', '9', 'Y', '1985', '2012-01-01', ''))
    people.append(('P002', '유연구', '일반파트', '일반파트', 'CL2', '', '', '재직', '2026', '9', 'Y', '1990', '2016-01-01', ''))
    people.append(('P003', '나팀원', 'AI팀', 'AI팀', 'CL2', '', '', '재직', '2026', '9', 'Y', '1991', '2017-01-01', ''))
    _text_table(env, 'researchers', COLS, people)
    _team(env, TEAM + [('일반파트', 'R&D', 'AI센터', 'AI팀', '일반파트', '1011', 'D-P', 'D-AI', '3', 'P001', '오파트',
                        '파트장', '', '2026', '09', '30')])
    leader_sync.sync_leaders()
    rows = {r['성명']: r for r in lt.roster()}
    assert rows['오파트']['과제/파트명'] == '일반파트' and rows['오파트']['부서원 수'] == '3'  # 본인·서마스터·유연구
    assert rows['박팀장']['부서원 수'] == '4'  # AI팀 (과제/파트명 없음) — 나팀원 + 하위 일반파트 3명


def test_member_count_follows_leader_db_org(env):
    """부서원 수는 리더 DB 에 적힌 과제/파트명(없으면 그룹) 조직 기준 — People in SAIT 에서는 하위 조직장이어도
    리더 DB 에서 상위 조직으로 바꿔 두면 상위 조직 전체 수. 직접 적은 부서원 수는 그대로."""
    test_member_count_is_whole_part_org(env)
    oh = next(r for r in lt.roster() if r['성명'] == '오파트')
    post = lt.covering(oh['id'], lt._day(''))[0]
    lt.update_term(post['id'], org_levels={1: 'AI센터', 2: 'AI팀'}, layer=2)  # ✎ 이력에서 AI팀(상위) 리더로
    oh = next(r for r in lt.roster() if r['성명'] == '오파트')
    assert oh['그룹'] == 'AI팀' and oh['과제/파트명'] == '' and oh['부서원 수'] == '4'
    lt.set_cell('', oh['id'], '과제/파트명', '일반파트')
    assert next(r for r in lt.roster() if r['성명'] == '오파트')['부서원 수'] == '3'
    lt.set_cell('', oh['id'], '부서원 수', '10')
    assert next(r for r in lt.roster() if r['성명'] == '오파트')['부서원 수'] == '10'
    lt.set_cell('', oh['id'], '부서원 수', '')  # 비우면 빈칸으로 저장 — 자동 숫자가 다시 나오지 않는다
    got = next(r for r in lt.roster() if r['성명'] == '오파트')
    assert got['부서원 수'] == '' and '부서원 수' in got['edited']
    leader_sync.sync_leaders()  # 다시 불러와도 빈칸
    assert next(r for r in lt.roster() if r['성명'] == '오파트')['부서원 수'] == ''
    leaders.reset_person_status(oh['id'], '부서원 수')  # ✎ 'People in SAIT에서 불러오기'
    got = next(r for r in lt.roster() if r['성명'] == '오파트')
    assert got['부서원 수'] == '3' and '부서원 수' not in got['edited']


def test_member_count_kept_for_post_only_in_leader_db():
    """People in SAIT 에서는 보직이 없지만(일반) 리더 DB 에 보직 기간이 있으면 부서원 수를 보인다."""
    import json
    a = store.create_person('나보직', position='CL4', role='leader', source_id='B9')
    lt.add_term(a['id'], lt.POST, '팀장', '2024-01-01', '', org_levels={1: 'AI센터', 2: 'AI팀'}, layer=2)
    with db.SessionLocal() as s:
        s.get(db.Person, a['id']).leader_info = json.dumps({'부서원 수': '7', '보직구분': '9. 일반'})
        s.commit()
    assert lt.roster_row(a['id'])['부서원 수'] == '7'


def test_post_detail_fills_post_name():
    """보직상세를 목록에서 고르면 보직명에 괄호 뺀 이름 — 50. 파트장(공식) → 파트장. 보직명을 따로 고치면 그대로,
    목록에 없는 말(주관식)은 보직명을 바꾸지 않는다."""
    from services import leader_codes as lc
    assert [lc.detail_name(v) for v in ('50. 파트장(공식)', '61', 'T/F장', '센터장', '연구소장(겸)', '')] == \
        ['파트장', 'PM', 'T/F장', '센터장', '', '']
    a = store.create_person('가보직', role='leader', source_id='A9')
    t = lt.add_term(a['id'], lt.POST, '팀장', '2024-01-01', '', org_levels={1: 'AI센터', 2: 'AI팀'}, layer=2)
    lt.set_post_code(t['id'], '보직상세', '60')
    got = next(x for x in lt.terms_of(a['id']) if x['id'] == t['id'])
    assert got['title'] == '파트장' and lt.post_detail(got) == '60. 파트장(비공식)'
    lt.set_post_code(t['id'], '보직상세', '51', fill_title=False)
    got = next(x for x in lt.terms_of(a['id']) if x['id'] == t['id'])
    assert got['title'] == '파트장' and lt.post_detail(got) == '51. PM(공식)'
    lt.set_cell('', a['id'], '보직상세', '41')  # 표에서 바로 고쳐도
    assert next(x for x in lt.terms_of(a['id']) if x['id'] == t['id'])['title'] == 'PL'
