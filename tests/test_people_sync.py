import pytest
from sqlalchemy import create_engine, inspect, text

from services import db, people_sync, store, users


COLS = ['researcher_id', 'name', 'department', 'org_code', 'position', 'job_function', 'knox_id',
        'employment_status', 'valid_year', 'valid_month', 'is_current', 'birth_year', 'hire_date', 'promotion_date']
HR = {'E001': ('1968', '1995-03-01', '2023-01-01'), 'E006': ('1972.0', '2001-07-01', '2024-01-01')}
ORDER_COLS = ['researcher_id', 'order_date', 'order_name', 'order_dep', 'order_cl', 'order_assignment']


def _text_table(path, name, cols, rows):
    """Researcher-board load_to_db 처럼 전 컬럼 TEXT 로 테이블을 만든다."""
    with create_engine(f'sqlite:///{path}').begin() as c:
        c.execute(text(f'DROP TABLE IF EXISTS {name}'))
        c.execute(text(f'CREATE TABLE {name} (' + ', '.join(f'{col} TEXT' for col in cols) + ')'))
        if rows:
            if name in ('researchers', 'researchers_history'):  # 인사 정보 열은 HR 에 있는 사번만 채움
                rows = [tuple(r) + HR.get(r[0], ('', '', ''))[len(r) - 11:] for r in rows]
            c.execute(text(f"INSERT INTO {name} VALUES ({', '.join(':' + col for col in cols)})"),
                      [dict(zip(cols, r)) for r in rows])


def _researchers(path, rows):
    _text_table(path, 'researchers', COLS, rows)


ROWS = [
    ('E001', '김영수', '전략기획실', 'D01', '부사장', '', 'ys.kim', '재직', '2026', '9', 'Y'),
    ('E002', '이민정', 'AI센터', 'D02', '상무', '', 'mj.lee', '재직', '2026', '9', 'Y'),
    ('E003', '박철호', '경영지원', 'D03', '사장', '', 'ch.park', '재직', '2026', '9', 'Y'),
    ('E004', '김지훈', '소자연구소', 'D04', '상무', '', 'jh.kim', '재직', '2026', '9', 'Y'),
    ('E005', '김태현', '반도체연구소', 'D05', '상무', '', 'th.kim', '재직', '2026', '9', 'Y'),
    ('E006', '한수진', '소재연구소', 'D06', 'Master', '', 'sj.han', '재직', '2026', '9', 'Y'),
    ('E007', '오민석', 'AI센터', 'D02', ' FELLOW', '', 'ms.oh', '재직', '2026', '9', 'Y'),  # 대소문자·공백 달라도
    ('R100', '최연구', 'AI센터', 'D02', 'CL3', '', 'yg.choi', '재직', '2026', '9', 'Y'),  # 임원 아님
    ('E009', '정퇴임', '전략기획실', 'D01', '상무', '', 'tr.jung', '재직', '2026', '6', 'N'),  # 과거 시점
]


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    db.configure('sqlite:///' + str(tmp_path / 'app.db'))
    people_db = tmp_path / 'people.db'
    _researchers(people_db, ROWS)
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{people_db}')
    monkeypatch.delenv('USER_DATABASE_URL', raising=False)
    monkeypatch.delenv('EXEC_ORG_POSITIONS', raising=False)
    users.reset()
    yield people_db
    users.reset()


def test_fetch_only_current_executives():
    execs = people_sync.fetch_executives()
    assert [(e['name'], e['position'], e['org']) for e in execs] == [
        ('박철호', '사장', '경영지원'), ('김영수', '부사장', '전략기획실'),
        ('김지훈', '상무', '소자연구소'), ('김태현', '상무', '반도체연구소'), ('이민정', '상무', 'AI센터'),
        ('한수진', 'Master', '소재연구소'), ('오민석', 'Fellow', 'AI센터')]


def test_sync_adds_with_title_aliases_and_preserves_local_fields(env):
    r = people_sync.sync_people()
    assert r['total'] == 7 and len(r['added']) == 7 and r['missing'] == []
    by_name = {p['name']: p for p in store.list_people()}
    assert by_name['김영수']['aliases'] == ['김부사장', '김 부사장']
    assert by_name['이민정']['aliases'] == ['이상무', '이 상무']
    assert by_name['김지훈']['aliases'] == []  # 김상무가 둘이라 모호 → 별칭 안 만듦
    assert by_name['한수진']['aliases'] == ['한마스터', '한 마스터', '한 Master']
    assert by_name['오민석']['aliases'] == ['오펠로우', '오 펠로우', '오펠로', '오 펠로', '오 Fellow']
    assert store.detect_people('한 마스터님 의견') == [by_name['한수진']['id']]
    assert by_name['김영수']['source_id'] == 'E001'
    # 원문 자동 연결이 바로 된다
    assert store.detect_people('김부사장 보고 일정') == [by_name['김영수']['id']]

    # 로컬에서 고친 별칭·메모는 다음 불러오기에서 유지, 승진·부서 이동은 반영
    store.update_person(by_name['김영수']['id'], aliases='김부사장, 전략실장', note='해외 경험 많음')
    _researchers(env, [('E001', '김영수', '미래전략실', 'D09', '사장', '', '', '재직', '2026', '10', 'Y')]
                 + [r for r in ROWS if r[0] != 'E001'])
    r = people_sync.sync_people()
    assert r['added'] == [] and r['updated'] == ['김영수 (직위, 소속)'] and r['unchanged'] == 6
    p = store.get_person(by_name['김영수']['id'])
    assert (p['position'], p['org'], p['aliases'], p['note']) == ('사장', '미래전략실', ['김부사장', '전략실장'],
                                                                  '해외 경험 많음')


def test_sync_links_manually_added_person_by_unique_name():
    mine = store.create_person('이민정', '상무', aliases='이상무')
    h = store.add_history(None, '이상무 동향', '동향', person_ids=[mine['id']])
    store.create_person('김태현', '상무')
    store.create_person('김태현', '전무')  # 같은 이름 둘 → 어느 쪽인지 모르므로 연결 안 함
    r = people_sync.sync_people()
    assert r['linked'] == ['이민정'] and '김태현' in r['added']
    p = store.get_person(mine['id'])
    assert p['source_id'] == 'E002' and p['org'] == 'AI센터'
    assert store.get_history(h['id'])['people'][0]['id'] == mine['id']  # 기존 기록 연결 유지


def test_sync_reports_executives_no_longer_listed(env):
    people_sync.sync_people()
    _researchers(env, [r for r in ROWS if r[0] != 'E002'])
    r = people_sync.sync_people()
    assert r['missing'] == ['이민정 상무']
    assert any(p['name'] == '이민정' and p['active'] for p in store.list_people())  # 자동으로 지우거나 멈추지 않음


def test_positions_configurable(monkeypatch):
    monkeypatch.setenv('EXEC_ORG_POSITIONS', '사장,부사장')
    assert [e['name'] for e in people_sync.fetch_executives()] == ['박철호', '김영수']
    monkeypatch.setenv('EXEC_ORG_POSITIONS', 'fellow')  # 설정 쪽 대소문자도 무시, 표기는 설정값
    assert [(e['name'], e['position']) for e in people_sync.fetch_executives()] == [('오민석', 'fellow')]


def test_sync_errors(monkeypatch, tmp_path):
    monkeypatch.delenv('DATABASE_URL')
    assert not people_sync.is_available()
    with pytest.raises(people_sync.SyncError):
        people_sync.sync_people()
    empty = tmp_path / 'empty.db'
    create_engine(f'sqlite:///{empty}').connect().close()
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{empty}')
    with pytest.raises(people_sync.SyncError, match='researchers'):
        people_sync.sync_people()


def test_people_in_sait_db_is_read_only(env):
    eng = create_engine(f'sqlite:///{env}')
    before = set(inspect(eng).get_table_names())
    people_sync.sync_people()
    assert set(inspect(eng).get_table_names()) == before
    with eng.connect() as c:
        assert c.execute(text('SELECT COUNT(*) FROM researchers')).scalar() == len(ROWS)


def _keys(plan, kind=None):
    return [i['key'] for i in plan['items'] if kind is None or i['kind'] == kind]


def test_plan_only_proposes_and_apply_takes_selected(env):
    people_sync.sync_people()
    by_name = {p['name']: p for p in store.list_people()}
    _researchers(env, [('E001', '김영수', '미래전략실', 'D09', '사장', '', '', '재직', '2026', '10', 'Y'),
                       ('E010', '신임원', '경영지원', 'D03', '상무', '', '', '재직', '2026', '10', 'Y')]
                 + [r for r in ROWS if r[0] != 'E001'])
    plan = people_sync.plan_sync()
    assert sorted(_keys(plan)) == ['add:E010', 'set:E001:org', 'set:E001:position']
    labels = {i['key']: i['label'] for i in plan['items']}
    assert labels['set:E001:position'] == '김영수 직위: 부사장 → 사장'
    assert store.get_person(by_name['김영수']['id'])['position'] == '부사장'  # 제안만으로는 안 바뀐다

    # 직위만 덮어쓰고 소속은 유지, 새 임원은 추가하지 않음
    r = people_sync.apply_sync(plan, ['set:E001:position'])
    assert r['updated'] == ['김영수 (직위)'] and r['kept'] == ['김영수 소속'] and r['added'] == []
    p = store.get_person(by_name['김영수']['id'])
    assert (p['position'], p['org']) == ('사장', '전략기획실')

    # 다음 제안: 유지한 소속은 '지난번에 유지함'으로 기본 해제, 추가 제안은 여전히 나온다
    plan = people_sync.plan_sync()
    kept = [i for i in plan['items'] if i['kind'] == 'set']
    assert len(kept) == 1 and kept[0]['kept'] and '지난번에 유지함' in kept[0]['label']
    assert people_sync.default_keys(plan) == ['add:E010']

    # People in SAIT 값이 또 바뀌면 다시 기본 선택
    _researchers(env, [('E001', '김영수', '신사업실', 'D09', '사장', '', '', '재직', '2026', '11', 'Y')]
                 + [r for r in ROWS if r[0] != 'E001'])
    plan = people_sync.plan_sync()
    assert 'set:E001:org' in people_sync.default_keys(plan)


def test_link_is_a_proposal_and_its_changes_need_it(env):
    mine = store.create_person('이민정', '전무', aliases='이상무')
    plan = people_sync.plan_sync()
    assert {'link:E002', 'set:E002:position', 'set:E002:org'} <= set(_keys(plan))
    # 연결을 고르지 않으면 변경도 반영되지 않는다
    people_sync.apply_sync(plan, ['set:E002:position'])
    assert store.get_person(mine['id'])['source_id'] == ''
    plan = people_sync.plan_sync()
    r = people_sync.apply_sync(plan, ['link:E002', 'set:E002:position'])
    p = store.get_person(mine['id'])
    assert r['linked'] == ['이민정'] and (p['source_id'], p['position'], p['org']) == ('E002', '상무', '')


def test_apply_skips_stale_proposals():
    plan = people_sync.plan_sync()
    people_sync.apply_sync(plan, _keys(plan, 'add'))
    r = people_sync.apply_sync(plan, _keys(plan, 'add'))  # 같은 제안을 두 번 반영해도 중복 추가 없음
    assert r['added'] == [] and len(r['skipped']) == 7
    assert len(store.list_people()) == 7


HISTORY = [  # 월별 스냅샷 — 김영수: CL4 → 상무 → 부사장, 한과거: 상무였다가 지금은 목록에 없음
    ('E001', '김영수', '전략기획실', 'D01', 'CL4', '', '', '재직', '2022', '1', ''),
    ('E001', '김영수', '전략기획실', 'D01', 'CL4', '', '', '재직', '2022', '2', ''),
    ('E001', '김영수', 'AI센터', 'D02', '상무', '', '', '재직', '2023', '3', ''),
    ('E001', '김영수', 'AI센터', 'D02', '상무', '', '', '재직', '2024', '3', ''),
    ('E001', '김영수', '전략기획실', 'D01', '부사장', '', '', '재직', '2025', '3', ''),
    ('P001', '한과거', '소재연구소', 'D06', '상무', '', '', '재직', '2021', '6', ''),
    ('P001', '한과거', '소재연구소', 'D06', 'Corporate VP', '', '', '재직', '2022', '1', ''),
    ('P001', '한과거', '경영지원', 'D03', '부사장', '', '', '재직', '2023', '1', ''),
]
ORDERS = [
    ('E001', '2023-03-01', '임원 선임', 'AI센터', '상무', '센터장'),
    ('E001', '2025-03-01', '승진', '전략기획실', '부사장', '실장'),
    ('P001', '2023-12-31', '퇴임', '경영지원', '부사장', ''),
]


def test_past_executives_and_career_accumulate(env):
    _text_table(env, 'researchers_history', COLS, HISTORY)
    _text_table(env, 'hr_orders', ORDER_COLS, ORDERS)
    plan = people_sync.plan_sync()
    past = {i['name']: i for i in plan['items'] if i['kind'] == 'past'}
    # 이력에서 마지막 임원 시점 값, researchers 에 지난 시점(N)으로 남은 정퇴임도 과거 임원
    assert past['한과거']['label'] == '한과거 · 부사장 · 경영지원 (2023-01까지)'
    assert '정퇴임' in past and plan['past_total'] == 2
    assert '김영수' not in past  # 현재 임원은 과거 임원으로 중복 제안하지 않는다

    r = people_sync.apply_sync(plan, people_sync.default_keys(plan))
    assert sorted(r['past_added']) == ['정퇴임', '한과거'] and len(r['added']) == 7
    by_name = {p['name']: p for p in store.list_people(include_inactive=True)}
    # 퇴직·전출(former)이지만 추적 상태 — 기록 입력·원문 자동 연결에 나오고, 재직 임원 목록에서만 빠진다
    assert by_name['한과거']['active'] is True and by_name['한과거']['hr_state'] == 'former'
    assert any(p['name'] == '한과거' for p in store.list_people())
    assert all(p['name'] != '한과거' for p in store.list_people(include_inactive=True, employed_only=True))

    kim = store.list_career(by_name['김영수']['id'])
    assert [(c['date'], c['kind'], c['position'], c['org'], c['title']) for c in kim] == [
        ('2025-03-01', '발령', '부사장', '전략기획실', '승진'),
        ('2025-03', '직급·소속', '부사장', '전략기획실', ''),
        ('2023-03-01', '발령', '상무', 'AI센터', '임원 선임'),
        ('2023-03', '직급·소속', '상무', 'AI센터', ''),
        ('2022-01', '직급·소속', 'CL4', '전략기획실', '')]  # 바뀐 달만 (2022-02, 2024-03 는 같은 값)
    assert [c['title'] for c in store.list_career(by_name['한과거']['id']) if c['kind'] == '발령'] == ['퇴임']

    # 다시 불러와도 중복 없음, 원천에서 지워져도 남고, 새 이력은 더 쌓인다
    _text_table(env, 'researchers_history', COLS, HISTORY[-3:] + [
        ('E001', '김영수', '미래전략실', 'D09', '부사장', '', '', '재직', '2026', '3', '')])
    _text_table(env, 'hr_orders', ORDER_COLS, [])
    plan = people_sync.plan_sync()
    assert plan['career_new'] == 1 and plan['items'] == []
    r = people_sync.apply_sync(plan, [])
    assert r['career_added'] == 1
    kim = store.list_career(by_name['김영수']['id'])
    assert kim[0]['date'] == '2026-03' and len(kim) == 6


def test_career_for_manually_linked_and_missing_tables(env):
    mine = store.create_person('김영수', '부사장')
    people_sync.sync_people()  # history·orders 테이블이 없는 예전 적재본이어도 동작
    assert store.get_person(mine['id'])['source_id'] == 'E001' and store.list_career(mine['id']) == []
    _text_table(env, 'hr_orders', ORDER_COLS, ORDERS)
    plan = people_sync.plan_sync()
    assert plan['career_new'] == 2  # 이미 연결된 김영수(E001)의 발령 2건
    people_sync.apply_sync(plan, [])
    assert len(store.list_career(mine['id'])) == 2
    store.delete_person(mine['id'])  # 임원을 지우면 경력 이력도 같이
    with db.SessionLocal() as s:
        assert s.query(db.PersonCareer).count() == 0


EDU_COLS = ['researcher_id', 'degree', 'school', 'major', 'graduation_year']


def test_hr_fields_fill_and_propose(env):
    _text_table(env, 'education', EDU_COLS, [('E001', '석사', 'KAIST', '전자공학', '1995'),
                                             ('E001', '박사', 'KAIST', '전자공학', '1999'),
                                             ('E001', '학사', '서울대학교', '전자공학', '1993')])
    people_sync.sync_people()
    kim = next(p for p in store.list_people() if p['name'] == '김영수')
    assert (kim['birth_year'], kim['hire_date'], kim['promotion_date'], kim['education'], kim['employment_status']) == (
        '1968', '1995-03-01', '2023-01-01', '박)KAIST 전자공학', '재직')
    assert kim['hr_state'] == 'current' and kim['employed'] and kim['age'] is not None
    han = next(p for p in store.list_people() if p['name'] == '한수진')
    assert han['birth_year'] == '1972'  # pandas 가 남긴 '1972.0' 정리

    # 직접 등록 후 연결된 사람은 빈 인사 정보를 제안 없이 채운다
    lee = store.list_people(query='이민정')[0]
    with db.SessionLocal() as s:
        p = s.get(db.Person, lee['id'])
        p.employment_status = p.hire_date = ''
        s.commit()
    plan = people_sync.plan_sync()
    assert [i['key'] for i in people_sync.proposals(plan)] == []
    assert {i['key'] for i in plan['items'] if i.get('auto')} == {'set:E002:employment_status'}
    people_sync.apply_sync(plan, [])
    assert store.get_person(lee['id'])['employment_status'] == '재직'

    # 값이 있는데 바뀌면 덮어쓸지 제안 (휴직)
    _researchers(env, [('E001', '김영수', '전략기획실', 'D01', '부사장', '', '', '휴직', '2026', '9', 'Y')]
                 + [r for r in ROWS if r[0] != 'E001'])
    plan = people_sync.plan_sync()
    assert [i['label'] for i in people_sync.proposals(plan)] == ['김영수 재직상태: 재직 → 휴직']


def test_list_employed_only_and_rank_order(env):
    people_sync.sync_people()
    store.create_person('최수동', '상무')  # 직접 등록(사번 없음) — 추적 중이면 재직으로 본다
    names = [p['name'] for p in store.list_people(include_inactive=True, employed_only=True, order='rank')]
    assert names[:2] == ['박철호', '김영수'] and '정퇴임' not in names and '최수동' in names
    assert names[-2:] == ['한수진', '오민석']  # Master·Fellow 는 설정 순서대로 뒤
    # 현재 목록에서 빠지면 퇴직·전출로 — 기본 목록에서 빠지고 전체 조회에만
    _researchers(env, [r for r in ROWS if r[0] != 'E002'])
    people_sync.sync_people()
    emp = [p['name'] for p in store.list_people(include_inactive=True, employed_only=True)]
    every = {p['name']: p for p in store.list_people(include_inactive=True)}
    assert '이민정' not in emp and every['이민정']['hr_state'] == 'former' and every['이민정']['active']
    assert store.list_people(query='E001')[0]['name'] == '김영수'  # 사번 검색


def test_hr_figures():
    from datetime import date
    f = store.hr_figures('1968', '1995-03-01', '2023-01-01', today=date(2026, 10, 18))
    assert f == {'age': 58, 'grade_years': 4, 'tenure': 31.7}  # 연차 기준일 2027-03-01
    assert store.hr_figures('', 'x', '', today=date(2026, 10, 18)) == {'age': None, 'grade_years': None, 'tenure': None}


def test_protected_fields_are_not_overwritten_by_default(env, monkeypatch, tmp_path):
    monkeypatch.setattr(db, 'DATA_DIR', str(tmp_path / 'data'))
    people_sync.sync_people()
    by_name = {p['name']: p for p in store.list_people()}
    _researchers(env, [('E001', '김영수', '미래전략실', 'D09', '사장', '', '', '재직', '2026', '10', 'Y'),
                       ('E002', '이민정', 'AI연구소', 'D02', '부사장', '', '', '재직', '2026', '10', 'Y')]
                 + [r for r in ROWS if r[0] not in ('E001', 'E002')])
    assert people_sync.protected_fields() == set()
    people_sync.set_protected_fields(['org', '없는 칸'])
    assert people_sync.protected_fields() == {'org'}
    plan = people_sync.plan_sync()
    sets = {i['key']: i for i in plan['items'] if i['kind'] == 'set'}
    assert sets['set:E001:org']['protected'] and not sets['set:E001:position']['protected']
    assert sorted(k for k in people_sync.default_keys(plan) if k.startswith('set')) == \
        ['set:E001:position', 'set:E002:position']  # 소속은 기본 해제
    assert sorted(people_sync.set_keys_for(plan, ['position', 'org'])) == sorted(sets)  # 다시 고르면 한꺼번에
    r = people_sync.apply_sync(plan, people_sync.default_keys(plan))
    assert r['kept'] == []  # 덮어쓰지 않는 항목은 사람별 '유지'로 따로 기억하지 않음
    p = store.get_person(by_name['김영수']['id'])
    assert (p['position'], p['org']) == ('사장', '전략기획실')
    # 사람별로 다시 고르면 그 사람만 덮어쓴다
    plan = people_sync.plan_sync()
    people_sync.apply_sync(plan, ['set:E002:org'])
    assert store.get_person(by_name['이민정']['id'])['org'] == 'AI연구소'
    assert store.get_person(by_name['김영수']['id'])['org'] == '전략기획실'


def test_sync_popup_field_checklist(env, monkeypatch, tmp_path):
    from types import SimpleNamespace
    monkeypatch.setattr(db, 'DATA_DIR', str(tmp_path / 'data'))
    import app  # noqa: F401
    from pages import people as page
    people_sync.sync_people()
    _researchers(env, [('E001', '김영수', '미래전략실', 'D09', '사장', '', '', '재직', '2026', '10', 'Y')]
                 + [r for r in ROWS if r[0] != 'E001'])
    people_sync.set_protected_fields(['org'])
    plan = people_sync.plan_sync()
    view = page._plan_view(plan)
    assert 'org' not in view[-1] and 'position' in view[-1]  # 덮어쓸 항목 체크 — 소속만 빠짐
    monkeypatch.setattr(page, 'ctx', SimpleNamespace(triggered_id='ps-fields'))
    assert sorted(page.choose_fields(['position', 'org'], plan)) == ['set:E001:org', 'set:E001:position']
    assert page.choose_fields([], plan) == []


def test_new_executive_from_leader_keeps_record_and_survives_sync(env):
    from services import leaders
    people_sync.sync_people()
    leader = store.create_person('최연구', position='CL4', role='leader', source_id='R100')
    h = store.add_history(None, '최연구 리더 면담', '동향', person_ids=[leader['id']])
    # 같은 사번으로 임원 추가 → 그 리더를 임원으로 (새로 만들지 않음, 기록 유지)
    p = store.create_person('최연구', position='상무', org='AI센터', source_id='R100')
    assert p['promoted'] and p['id'] == leader['id'] and p['role'] == '' and p['position'] == '상무'
    assert p['exec_manual'] and store.get_history(h['id'])['people'][0]['id'] == leader['id']
    assert [x['name'] for x in store.list_people() if x['name'] == '최연구'] == ['최연구']
    assert next(r for r in leaders.list_status() if r['id'] == p['id'])['직책구분'] == '1. 임원/Master'
    # People in SAIT 임원 목록에는 아직 없음 → 퇴직 처리하지 않고, '빠진 임원'에도 넣지 않는다
    r = people_sync.sync_people()
    q = store.get_person(p['id'])
    assert (q['role'], q['hr_state'], q['exec_manual'] != '') == ('', 'current', True) and '최연구 상무' not in r['missing']
    # People in SAIT 에 임원으로 나오면 직접 올림 표시를 지운다
    _researchers(env, ROWS[:-2] + [('R100', '최연구', 'AI센터', 'D02', '상무', '', 'yg.choi', '재직', '2026', '10', 'Y')])
    people_sync.sync_people()
    assert store.get_person(p['id'])['exec_manual'] == ''
    # 임원이 있는 사번으로 리더 추가 / 다른 임원 추가는 막는다
    with pytest.raises(ValueError, match='임원 최연구'):
        store.create_person('최연구', role='leader', source_id='R100')
    with pytest.raises(ValueError, match='이미 임원'):
        store.create_person('다른이름', source_id='R100')


def test_demote_only_manual_promotion():
    leader = store.create_person('이리더', role='leader', source_id='L001')
    store.promote_leader(leader['id'])
    assert store.demote_to_leader(leader['id'])['role'] == 'leader'
    execu = store.create_person('김임원', source_id='E777')
    with pytest.raises(ValueError, match='직접 임원으로 올린'):
        store.demote_to_leader(execu['id'])


def test_deleted_executive_is_not_proposed_again_and_trends_go_to_trash():
    from services import records
    people_sync.sync_people()
    kim = next(p for p in store.list_people() if p['name'] == '김영수')
    h = store.add_history(None, '김영수 동향', '동향', person_ids=[kim['id']])
    assert store.orphan_trend_count(kim['id']) == 1
    with pytest.raises(ValueError, match='동향 1건'):
        store.delete_person(kim['id'])  # 확인 없이 지우면 막는다
    store.delete_person(kim['id'], trash_orphans=True, by='나')
    assert store.get_person(kim['id']) is None and store.get_history(h['id']) is None  # 동향은 휴지통으로
    assert any(t['id'] == h['id'] for t in records.list_trash(kind='history'))
    plan = people_sync.plan_sync()
    assert not any(i.get('source_id') == 'E001' for i in plan['items'])  # 다시 추가하자고 하지 않음
    # 같은 사번으로 직접 다시 넣으면 제외가 풀린다
    again = store.create_person('김영수', source_id='E001')
    store.delete_person(again['id'])
    store.create_person('김영수', source_id='E001')
    from services.db import ExecExclusion
    with db.SessionLocal() as s:
        assert s.get(ExecExclusion, 'E001') is None


def test_manual_employment_status_wins_until_sait_catches_up(env):
    people_sync.sync_people()
    kim = next(p for p in store.list_people() if p['name'] == '김영수')
    p = store.set_employment(kim['id'], '퇴직')
    assert (p['employment_status'], p['hr_state'], p['active'], p['employed']) == ('퇴직', 'former', True, False)
    assert p['status_manual'] == '퇴직' and p['status_manual_at']
    assert kim['id'] not in [x['id'] for x in store.list_people(employed_only=True)]
    assert kim['id'] in [x['id'] for x in store.list_people()]  # 추적은 계속
    # People in SAIT 에는 아직 재직 — 불러와도 퇴직 그대로, 재직상태 덮어쓰기 제안도 없음
    plan = people_sync.plan_sync()
    assert not any(i.get('person_id') == kim['id'] and i.get('field') == 'employment_status' for i in plan['items'])
    people_sync.sync_people()
    q = store.get_person(kim['id'])
    assert (q['hr_state'], q['employment_status'], q['status_manual']) == ('former', '퇴직', '퇴직')
    # People in SAIT 임원 목록에서도 빠지면 직접 정한 표시가 풀린다
    _researchers(env, [r for r in ROWS if r[0] != 'E001'])
    people_sync.sync_people()
    q = store.get_person(kim['id'])
    assert (q['hr_state'], q['status_manual']) == ('former', '')
    # 직접 정한 값을 지우면 SAIT 값을 따른다 / 잘못된 값은 막는다
    lee = next(p for p in store.list_people() if p['name'] == '이민정')
    store.set_employment(lee['id'], '휴직')
    assert store.get_person(lee['id'])['employed']
    assert store.set_employment(lee['id'], '')['status_manual'] == ''
    with pytest.raises(ValueError):
        store.set_employment(lee['id'], '사라짐')
