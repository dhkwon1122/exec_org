"""리더급 기간 — 보직·직책 기간으로 기준일 명단 (services/leader_terms.py), People in SAIT 이력으로 기간 만들기."""
from datetime import date

import pytest

from services import leader_sync, leader_terms as lt, leaders, store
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
    assert g['보직장'] == 'O' and g['그룹장/PL'] == 'O' and g['PM/파트장'] == '' and g['직책구분'] == '보직장'
    assert g['과제구분'] == '선행' and g['보직 수행시작일'] == '2024-01-01' and g['보직 수행기간'] == '0.4년'
    r = {x['성명']: x for x in lt.roster('2025-08-01')}
    assert set(r) == {'가팀장', '나마스터'}
    assert r['가팀장']['과제/파트명'] == '비전파트' and r['가팀장']['PM/파트장'] == 'O' and r['가팀장']['과제구분'] == '양산'
    m = r['나마스터']
    assert m['직책구분'] == 'R.Master' and m['보직장'] == '' and m['직책 수행시작일'] == '2025-01-01'
    assert m['직책 수행기간'] == '0.6년'
    # 칸 고치기 — 그날 기간의 값으로 (다른 기간은 그대로), 사람 칸은 사람에게
    lt.set_cell('2025-08-01', a['id'], '과제명', '비전 과제')
    lt.set_cell('2025-08-01', a['id'], 'Knox ID', 'ga.tj')
    assert lt.roster_row(a['id'], '2025-08-01')['과제명'] == '비전 과제'
    assert lt.roster_row(a['id'], '2024-06-01')['과제명'] == '' and lt.roster_row(a['id'], '2024-06-01')['Knox ID'] == 'ga.tj'
    lt.set_cell('2025-08-01', a['id'], '보직 수행시작일', '2025.7.15')
    assert lt.roster_row(a['id'], '2025-08-01')['보직 수행시작일'] == '2025-07-15'
    lt.set_cell('2025-08-01', b['id'], '직책구분', '임원 Master')
    assert lt.roster_row(b['id'], '2025-08-01')['직책구분'] == '임원/Master'
    with pytest.raises(ValueError, match='기간'):
        lt.set_cell('2025-08-01', a['id'], '보직장', '')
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
    assert by['정그룹']['플랫폼장/팀장'] == 'O' and by['정그룹']['그룹장/PL'] == 'O'  # 두 조직 — 그룹장·팀장
    assert by['서마스터']['직책구분'] == 'R.Master'  # R.Master 는 직접 지정(처음엔 지금 명단에서)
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
    assert [(x['title'], x['start'], x['end']) for x in t] == [('임원/Master', '2026-09-01', '')]
    k = lt.roster_row(kim['id'], '2026-09-30')
    assert k['직책구분'] == '임원/Master' and k['플랫폼장/팀장'] == 'O'  # 센터장 보직도 함께


def test_seed_without_sait_keeps_current_list(monkeypatch):
    a = leaders.add_leader('한직접', '파트장', '경영지원팀')
    leaders.save_status(a['id'], '과제구분', '기반')
    leaders.save_status(a['id'], '직책구분', 'R.Master')
    assert lt.seed_from_current() == 1 and lt.seed_from_current() == 0
    r = lt.roster_row(a['id'])
    assert r['직책구분'] == 'R.Master' and r['과제구분'] == '기반'
    assert lt.roster_row(a['id'], '2000-01-01')['성명'] == '한직접'  # 시작일을 모르면 비워 — 어느 기준일에도


def test_seed_keeps_hand_typed_title_kinds():
    """직책구분을 손으로 적어 둔 사람 — 임원/Master·R.Master 가 아닌 이름은 '일반', '보직장'만 적은 사람도 명단에 남는다."""
    cases = {'가마스터': 'Master', '나수석': '수석', '다보직': '보직장'}
    ids = {}
    for n, kind in cases.items():
        ids[n] = leaders.add_leader(n, '', 'AI팀')['id']
        leaders.save_person_status(ids[n], '직책구분', kind)
    lt.ensure()
    got = {n: (lt.roster_row(pid) or {}).get('직책구분') for n, pid in ids.items()}
    assert got == {'가마스터': '일반', '나수석': '일반', '다보직': '보직장'}
    assert lt.roster_row(ids['다보직'])['보직장'] == 'O'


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
    assert park['그룹'] == 'AI팀' and park['보직장'] == 'O'
    assert '박팀장' not in _names('2026-12-31')
    h = lt.roster_row(han['id'], '2026-12-31')
    assert (h['그룹'], h['보직장'], h['보직 수행시작일']) == ('AI팀', 'O', '2026-12-31')
    lee = [r for r in lt.roster('2026-08-31') if r['성명'] == '이전무']
    assert lee and lee[0]['직책구분'] == '임원/Master'
    assert '이전무' not in _names('2026-09-01')


def test_titles_are_only_exec_master_or_r_master():
    """직책은 임원/Master · R.Master · DE 뿐 — 그 밖에 적은 이름은 '일반', 보직이 있으면 '일반'은 보지 않는다."""
    assert [lt.norm_title(v) for v in ('R. Master', 'rmaster', '임원 / Master', 'Master', '수석', '')] == \
        ['R.Master', 'R.Master', '임원/Master', '일반', '일반', '']
    a = leaders.add_leader('가마스터', '', 'AI팀')
    b = leaders.add_leader('나팀장', '팀장', 'AI팀')
    leaders.save_person_status(a['id'], '직책구분', 'Master')
    leaders.save_person_status(b['id'], '보직장', 'O')
    leaders.save_person_status(b['id'], '직책구분', '수석')
    lt.ensure()
    assert lt.roster_row(a['id'])['직책구분'] == '일반'
    assert lt.roster_row(b['id'])['직책구분'] == '보직장'  # 보직이 있으면 '일반' 직책은 보지 않는다
    lt.set_cell('', b['id'], '직책구분', 'r.master')
    assert lt.roster_row(b['id'])['직책구분'] == 'R.Master'
    with pytest.raises(ValueError, match='끝내세요'):
        lt.set_cell('', b['id'], '직책구분', '일반')
    t = lt.add_term(a['id'], lt.TITLE, '수석연구원', '2026-01-01')
    assert t['title'] == '일반'
    assert lt.norm_title('de') == 'DE' and lt.add_term(a['id'], lt.TITLE, 'D.E', '2026-02-01')['title'] == 'DE'
    assert lt.roster_row(a['id'], '2026-02-01')['직책구분'] == 'DE'
