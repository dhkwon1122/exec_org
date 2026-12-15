"""리더급 — team_refer 직책자 불러오기(services/leader_sync.py), 목록·엑셀·메일 첨부(services/leaders.py)."""
import io

import pytest
from openpyxl import load_workbook

from services import db, leader_sync, leaders, outbox, people_sync, profile, store, users
from tests.test_people_sync import COLS


def _text_table(path, name, cols, rows):
    """전 컬럼 TEXT 표 (2026_salary_grade 처럼 숫자로 시작하는 이름도 되게 따옴표로)."""
    from sqlalchemy import create_engine, text
    with create_engine(f'sqlite:///{path}').begin() as c:
        c.execute(text(f'DROP TABLE IF EXISTS {name}'))
        c.execute(text(f'CREATE TABLE {name} (' + ', '.join(f'"{col}" TEXT' for col in cols) + ')'))
        for r in rows:
            c.execute(text(f"INSERT INTO {name} VALUES ({', '.join(f':p{i}' for i in range(len(cols)))})"),
                      {f'p{i}': v for i, v in enumerate(r)})

TEAM_COLS = ['org_name_wd', 'work_type', 'dep_1st_name', 'dep_2nd_name', 'dep_3rd_name', 'dep_code', 'dep_id',
             'upper_dep_id', 'team_layer', 'researcher_id', 'name', 'assignment_name', 'deleted',
             'valid_year', 'valid_month', 'valid_day']
PEOPLE = [
    ('E001', '김영수', '전략기획실', 'D01', '부사장', '', '', '재직', '2026', '9', 'Y', '1968', '1995-03-01', '2023-01-01'),
    ('L001', '박팀장', 'AI팀', 'D11', 'CL4', '', '', '재직', '2026', '9', 'Y', '1978', '2005-01-01', '2020-03-01'),
    ('L002', '정그룹', '반도체연구소', 'D12', 'CL4', '', '', '재직', '2026', '9', 'Y', '1975', '2003-01-01', '2019-03-01'),
    ('L003', '최예전', '소재팀', 'D13', 'CL3', '', '', '재직', '2026', '9', 'Y', '1980', '2008-01-01', '2021-03-01'),
    ('L004', '한직접', '경영지원', 'D14', 'CL3', '', '', '재직', '2026', '9', 'Y', '1982', '2010-01-01', '2022-03-01'),
    ('M001', '서마스터', 'AI팀', 'AI팀', 'R. Master', '', 'sm.seo', '재직', '2026', '9', 'Y', '1979', '2006-01-01', ''),
]


def _team(path, rows):
    _text_table(path, 'team_refer', TEAM_COLS, rows)


TEAM = [  # 조직 행 — 조직장급만 사번이 있다
    ('AI팀', 'R&D', 'AI센터', 'AI팀', '', '1010', 'D-AI', 'D-C', '2', '', '', '', '', '2026', '03', '31'),
    ('AI팀', 'R&D', 'AI센터', 'AI팀', '', '1010', 'D-AI', 'D-C', '2', 'L001', '박팀장', '팀장', '', '2026', '06', '30'),
    ('AI팀', 'R&D', 'AI센터', 'AI팀', '', '1010', 'D-AI', 'D-C', '2', 'L001', '박팀장', '팀장', '', '2026', '09', '30'),
    ('AI센터', 'R&D', 'AI센터', '', '', '1000', 'D-C', '', '1', 'E001', '김영수', '센터장', '', '2026', '09', '30'),
    ('반도체연구소', 'R&D', '반도체연구소', '', '', '2000', 'D-S', '', '1', 'L002', '정그룹', '그룹장', '', '2026', '09', '30'),
    ('반도체1팀', 'R&D', '반도체연구소', '반도체1팀', '', '2010', 'D-S1', 'D-S', '2', 'L002', '정그룹', '팀장', '', '2026', '09', '30'),
    ('소재팀', 'R&D', '소재연구소', '소재팀', '', '3010', 'D-M', '', '2', 'L003', '최예전', '팀장', '', '2026', '06', '30'),
    ('소재팀', 'R&D', '소재연구소', '소재팀', '', '3010', 'D-M', '', '2', '', '', '', 'Y', '2026', '09', '30'),  # 없어짐
    ('일반파트', 'R&D', 'AI센터', 'AI팀', '일반파트', '1011', 'D-P', 'D-AI', '3', '', '', '', '', '2026', '09', '30'),
]


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    db.configure('sqlite:///' + str(tmp_path / 'app.db'))
    pdb = tmp_path / 'people.db'
    _text_table(pdb, 'researchers', COLS, PEOPLE)
    _team(pdb, TEAM)
    _text_table(pdb, 'evaluations', ['researcher_id', '2026_salary_grade', '2025_second_half_grade', 'is_current'],
                [('L001', '가', 'EM', 'Y'), ('L002', '', 'ES', 'Y')])
    _text_table(pdb, 'leadership', ['researcher_id', 'year', 'evaluator_group', '미래통찰', '성과창출', '몰입촉진',
                                    '인재육성', '자기관리', '저해행동'],
                [('L001', '2025', '타인평균', '4.0', '3.8', '3.6', '4.2', '4.0', '1.2'),
                 ('L001', '2025', '본인', '4.5', '4.5', '4.5', '4.5', '4.5', '1.0'),
                 ('L001', '2024', '타인평균', '3.5', '3.5', '3.5', '3.5', '3.5', '1.5')])
    _text_table(pdb, 'tasks', ['researcher_id', 'task_name', 'the_task_name', 'start_date', 'end_date', 'input_rate'],
                [('L001', '비전과제', '', '2026-01-01', '2027-12-31', '30'),
                 ('L001', '언어과제', '언어과제(신)', '2026-01-01', '', '70'),
                 ('L001', '끝난과제', '', '2024-01-01', '2025-01-01', '100')])
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{pdb}')
    monkeypatch.delenv('USER_DATABASE_URL', raising=False)
    monkeypatch.delenv('EXEC_ORG_POSITIONS', raising=False)
    users.reset()
    yield pdb
    users.reset()


def test_fetch_leaders_current_holders_and_rmaster():
    got = {x['name']: x for x in leader_sync.fetch_leaders()}
    assert set(got) == {'김영수', '박팀장', '정그룹', '서마스터'}  # 없어진 조직의 직책자(최예전) 빼고
    assert got['김영수']['exec'] and not got['박팀장']['exec']
    st = got['박팀장']['status']
    assert (st['Platform'], st['그룹'], st['과제/파트명'], st['부서명'], st['CL'], st['구분']) == \
        ('AI센터', 'AI팀', '', 'AI팀', 'CL4', 'R&D')
    # 직책명 '팀장' 이라 2단계 조직이어도 3. 팀장 (직책명이 단계보다 먼저)
    assert (st['직책구분'], st['보직구분'], st['보직상세']) == ('9. 일반', '3. 팀장', '31. 팀장')
    assert st['과제명'] == '언어과제(신), 비전과제' and st['보직 수행시작일'] == '2026-06-30'
    assert got['김영수']['status']['직책구분'] == '1. 임원/Master' and got['김영수']['status']['보직상세'] == '32. 센터장'
    sm = got['서마스터']['status']  # 보직 없는 R.Master — 자기 소속(org_code)의 조직으로
    assert (sm['직책구분'], sm['보직구분'], sm['Platform'], sm['그룹'], sm['Knox ID']) == \
        ('3. Research Master', '9. 일반', 'AI센터', 'AI팀', 'sm.seo')
    assert (got['정그룹']['status']['보직구분'], got['정그룹']['status']['보직상세']) == ('3. 팀장', '31. 팀장')  # 큰 보직
    assert got['정그룹']['assignment'] == '그룹장, 팀장' and got['정그룹']['org'] == '반도체연구소, 반도체1팀'
    assert got['박팀장']['org_path'] == 'AI센터 > AI팀' and got['박팀장']['position'] == 'CL4'
    assert got['박팀장']['hire_date'] == '2005-01-01'


def test_sync_adds_updates_former_and_brings_evals_leadership(env):
    r = leader_sync.sync_leaders()
    assert sorted(r['added']) == ['박팀장', '서마스터', '정그룹'] and r['eval_changed'] == 3 and r['leadership_changed'] == 3
    assert r['skipped_exec'] == ['김영수']  # 임원 불러오기 전이라 사람 행이 없음
    rows = {x['name']: x for x in leaders.list_leaders()}
    assert set(rows) == {'박팀장', '정그룹', '서마스터'}
    park = rows['박팀장']
    assert park['assignment'] == '팀장' and park['eval'].startswith('2026 연봉등급 가')
    assert park['leadership'] == '2025 3.92'  # 저해행동 뺀 다섯 역량 평균
    assert store.list_people(role='exec') == []  # 임원 목록엔 안 나옴
    assert [p['name'] for p in store.list_people(role='all')] and store.detect_people('박팀장 면담') == [park['id']]
    kinds, years = profile.evaluation_table(park['id'], defaults=False)
    assert kinds == ['연봉등급', '하반기업적'] and years[0] == {'year': 2026, '연봉등급': '가'}
    lead = leaders.leadership(park['id'])
    assert [(x['year'], x['group']) for x in lead] == [(2025, '본인'), (2025, '타인평균'), (2024, '타인평균')]

    # 직접 추가한 리더(사번 있음)는 빈 칸만 채우고, 직책자에서 빠진 불러온 리더는 지난 리더로
    leaders.add_leader('한직접', '파트장', '경영지원팀', 'L004')
    with pytest.raises(ValueError):
        leaders.add_leader('중복', source_id='L004')
    _team(env, [t for t in TEAM if t[9] != 'L002'])
    r = leader_sync.sync_leaders()
    assert r['former'] == ['정그룹'] and r['added'] == []
    assert {x['name'] for x in leaders.list_leaders()} == {'박팀장', '한직접', '서마스터'}
    allrows = {x['name']: x for x in leaders.list_leaders(include_former=True)}
    assert allrows['정그룹']['former'] and allrows['한직접']['position'] == 'CL3'
    assert allrows['한직접']['assignment'] == '파트장' and allrows['한직접']['hr_state'] == ''
    # 다시 직책자가 되면 지금 리더로
    _team(env, TEAM)
    assert leader_sync.sync_leaders()['added'] == []
    assert not {x['name']: x for x in leaders.list_leaders()}['정그룹']['former']


def test_status_rows_execs_and_manual_edits_survive_sync(env):
    people_sync.sync_people()
    leader_sync.sync_leaders()
    leaders.add_leader('무사번', '파트장', '테스트파트')
    rows = {r['성명']: r for r in leaders.list_status()}
    # 조직 편제 순 — AI센터(1000, 김영수) > AI팀(1010, 박팀장 → 소속원 서마스터) > 반도체연구소(2000) > 조직 모름
    assert list(rows) == ['김영수', '박팀장', '서마스터', '정그룹', '무사번']
    # 부서원 수 — 과제/파트명 조직(없으면 맡은 조직, 하위 포함)에 지금 소속된 사람 전체 (서마스터만 AI팀 소속으로 잡힘)
    assert (rows['김영수']['부서원 수'], rows['박팀장']['부서원 수'], rows['서마스터']['부서원 수']) == ('1', '1', '')
    assert rows['김영수']['직책구분'] == '1. 임원/Master' and rows['김영수']['Platform'] == 'AI센터'
    assert rows['무사번']['직책구분'] == '9. 일반' and rows['무사번']['부서명'] == '테스트파트'
    assert list(leaders.list_status()[0])[:len(leaders.STATUS_COLUMNS)] == leaders.STATUS_COLUMNS
    park = rows['박팀장']['id']
    leaders.save_status(park, '과제구분', '국책')
    leaders.save_status(park, 'CL', 'CL5')
    leader_sync.sync_leaders()  # 다시 불러와도 고친 칸은 그대로
    r = {x['성명']: x for x in leaders.list_status()}['박팀장']
    assert (r['과제구분'], r['CL'], r['edited']) == ('국책', 'CL5', ['CL', '과제구분'])
    leaders.save_status(park, 'CL', 'CL4')  # 불러온 값과 같아지면 고친 표시가 지워짐
    assert {x['성명']: x for x in leaders.list_status()}['박팀장']['edited'] == ['과제구분']
    assert [x['성명'] for x in leaders.list_status('국책')] == ['박팀장']
    with pytest.raises(ValueError):
        leaders.save_status(park, '없는칸', 'x')


def test_exec_sync_leaves_leaders_alone_and_promotes(env):
    leader_sync.sync_leaders()
    people_sync.sync_people()  # 임원 불러오기가 리더를 '퇴직·전출'로 바꾸지 않는다
    park = next(p for p in store.list_people(role='leader') if p['name'] == '박팀장')
    assert park['hr_state'] == 'current' and park['role'] == 'leader'
    assert [p['name'] for p in store.list_people(role='exec')] == ['김영수']
    # 리더가 임원이 되면 임원으로 옮긴다
    from sqlalchemy import create_engine, text
    with create_engine(f'sqlite:///{env}').begin() as c:
        c.execute(text("UPDATE researchers SET position='상무' WHERE researcher_id='L001'"))
    r = people_sync.sync_people()
    assert '박팀장 (리더 → 임원)' in r['updated']
    assert {p['name'] for p in store.list_people(role='exec')} == {'김영수', '박팀장'}


def test_export_whole_list_with_options_and_mail_attachment(env):
    from datetime import date
    leader_sync.sync_leaders()
    park = next(x for x in leaders.list_status() if x['성명'] == '박팀장')
    store.add_history(None, '면담 — 차기 과제 논의', '동향', author='나', title='박팀장 면담', person_ids=[park['id']])
    assert leaders.export_filename(date(2026, 11, 10)) == '(26-1110) 대외비_SAIT 리더급 현황.xlsx'
    # 기본 — 전체 명단, 화면의 칸·순서 그대로, 시트 하나
    wb = load_workbook(io.BytesIO(leaders.export_xlsx()))
    assert wb.sheetnames == ['리더급 현황']
    rows = list(wb['리더급 현황'].values)
    assert list(rows[0]) == leaders.DEFAULT_COLUMNS
    assert [r[5] for r in rows[1:]] == [x['성명'] for x in leaders.list_status()]
    # 고르면 칸·시트를 더한다
    wb = load_workbook(io.BytesIO(leaders.export_xlsx(['hr', 'lead', 'note', 'history', 'leadership', 'nope'])))
    assert wb.sheetnames == ['리더급 현황', '리더십진단', '최근 기록']
    head = [c.value for c in wb['리더급 현황'][1]]
    assert head[len(leaders.DEFAULT_COLUMNS):] == ['재직상태', '나이', '입사일', '근속(년)', '승격일', '연차', '최종학력',
                                                  '리더십진단(타인평균)', '메모']
    assert list(wb['최근 기록'].values)[1][4] == '박팀장 면담'
    draft = leaders.draft_mail(['eval', 'career'])
    assert draft['attach_value'] == ['leaders::eval,career'] and '대외비' in draft['subject']
    name, data = outbox._load_attachments(draft['attach_value'])[0]
    assert name == leaders.export_filename() and data[:2] == b'PK'
    assert load_workbook(io.BytesIO(data)).sheetnames == ['리더급 현황', '경력·발령']
    # 지난 리더 포함이면 '상태' 칸
    assert leaders.attachment_key([], True) == 'leaders:F:'
    wb = load_workbook(io.BytesIO(leaders.export_xlsx([], include_former=True)))
    assert [c.value for c in wb['리더급 현황'][1]][-1] == '상태'


def test_leader_excel_upload_status_columns_and_new_leaders(env):
    from services import excel_import
    leader_sync.sync_leaders()
    park = next(x for x in leaders.list_status() if x['성명'] == '박팀장')
    headers = ['사원번호', '성명', '과제구분', 'Platform', '25MBO', '비고']
    rows = [['L001', '박팀장', '국책', 'AI센터', 'S', '면담 예정'],
            ['', '새리더', '자체', '', '', ''],
            ['L999', '', '', '', '', '']]
    m = excel_import.suggest_mapping(headers, rows, use_ai=False, role='leader')
    targets = [x['target'] for x in m]
    assert targets == ['key:source_id', 'key:name', 'status:과제구분', 'ignore', 'eval:MBO:2025', 'field:note']
    assert 'People in SAIT' in m[3]['reason']  # Platform 은 SAIT 에서 읽는 칸 — 기본은 무시
    assert any(o['value'] == 'status:Platform' for o in excel_import.target_options(m, 'leader'))  # 고르면 고친다
    assert not any(o['value'] == 'status:보직 수행기간' for o in excel_import.target_options(m, 'leader'))
    assert any(o['value'] == 'status:과제구분' for o in excel_import.target_options(m, 'leader'))
    assert not any(o['value'].startswith('status:') for o in excel_import.target_options(m, 'exec'))
    assert excel_import.suggest_mapping(headers, rows, use_ai=False)[2]['target'] == 'attr:과제구분'  # 임원 업로드는 그대로
    table = {'headers': headers, 'rows': rows}
    pre = excel_import.run(table, targets, create_missing=True, role='leader')
    assert pre['created'] == ['새리더'] and pre['unmatched'] == ['L999']
    assert pre['changes']['리더급 현황 · 과제구분'] == 2
    assert leaders.list_status() and {x['성명'] for x in leaders.list_status()} == {'박팀장', '정그룹', '서마스터'}  # 미리보기
    excel_import.run(table, targets, create_missing=True, apply=True, role='leader')
    rows_now = {x['성명']: x for x in leaders.list_status()}
    assert rows_now['박팀장']['과제구분'] == '국책' and rows_now['박팀장']['edited'] == ['과제구분']
    assert rows_now['새리더']['과제구분'] == '자체' and rows_now['새리더']['role'] == 'leader'
    assert profile.list_evaluations(park['id'])[0]['kind'] in ('MBO', '연봉등급')
    leader_sync.sync_leaders()  # 다시 불러와도 올린 값 유지
    assert {x['성명']: x for x in leaders.list_status()}['박팀장']['과제구분'] == '국책'
    wb = load_workbook(io.BytesIO(leaders.export_xlsx()))
    assert [c.value for c in wb['리더급 현황'][1]] == leaders.DEFAULT_COLUMNS


def _upload(wb_or_bytes, name='현황.xlsx'):
    import base64
    if not isinstance(wb_or_bytes, bytes):
        buf = io.BytesIO()
        wb_or_bytes.save(buf)
        wb_or_bytes = buf.getvalue()
    return 'data:application/octet-stream;base64,' + base64.b64encode(wb_or_bytes).decode(), name


def test_upload_finds_header_row_and_sheet_and_explains_drm():
    from openpyxl import Workbook
    from services import excel_import
    wb = Workbook()
    wb.active.title = '안내'
    wb.active.append(['이 파일은 리더급 현황입니다'])
    ws = wb.create_sheet('리더급 현황')
    ws.append(['리더급 현황 (2026.11 기준)'])  # 제목 행
    ws.append([])
    ws.append(['', '작성: 피플팀'])
    ws.append(['사원번호', 'Platform', '그룹', '성명', '과제구분'])
    ws.append(['L001', 'AI센터', 'AI팀', '박팀장', '국책'])
    t = excel_import.parse_upload(*_upload(wb))
    assert t['sheet'] == '리더급 현황' and t['headers'] == ['사원번호', 'Platform', '그룹', '성명', '과제구분']
    assert t['rows'] == [['L001', 'AI센터', 'AI팀', '박팀장', '국책']]
    # 암호·DRM(OLE 머리나 zip 이 아닌 내용) — 알아볼 수 있는 안내
    for raw in (b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1' + b'\0' * 600, b'SCDSA002' + b'x' * 100):
        with pytest.raises(excel_import.ImportError_, match='DRM'):
            excel_import.parse_upload(*_upload(raw))
    with pytest.raises(excel_import.ImportError_, match='xlsx·xls·csv'):
        excel_import.parse_upload(*_upload(b'abc', '현황.pdf'))


def test_platform_group_dept_come_from_own_record_by_sid(env):
    from sqlalchemy import create_engine, text
    with create_engine(f'sqlite:///{env}').begin() as c:  # 정그룹: 맡은 조직은 반도체연구소지만 소속은 AI팀
        c.execute(text("UPDATE researchers SET org_code='AI팀', department='AI전략실' WHERE researcher_id='L002'"))
    st = {x['name']: x['status'] for x in leader_sync.fetch_leaders()}['정그룹']
    assert (st['Platform'], st['그룹'], st['부서명']) == ('AI센터', 'AI팀', 'AI전략실')
    assert st['보직구분'] == '3. 팀장'  # 보직은 맡은 조직 기준 그대로
    leader_sync.sync_leaders()
    jung = {x['성명']: x for x in leaders.list_status()}['정그룹']
    base = jung['Platform']  # 보직 기간의 조직(맡은 조직)
    # People in SAIT 에서 읽는 칸도 고칠 수 있다 — 고친 값이 앞서고, 다시 불러와도 유지, 비우면 SAIT 값으로
    leaders.save_status(jung['id'], 'Platform', '다른플랫폼')
    leaders.save_status(jung['id'], '과제구분', '국책')
    jung = {x['성명']: x for x in leaders.list_status()}['정그룹']
    assert jung['Platform'] == '다른플랫폼' and jung['과제구분'] == '국책' and sorted(jung['edited']) == ['Platform', '과제구분']
    leader_sync.sync_leaders()
    assert {x['성명']: x for x in leaders.list_status()}['정그룹']['Platform'] == '다른플랫폼'
    leaders.save_status(jung['id'], 'Platform', '')
    jung = {x['성명']: x for x in leaders.list_status()}['정그룹']
    assert jung['Platform'] == base and jung['edited'] == ['과제구분']
    with pytest.raises(ValueError, match='계산하는 칸'):
        leaders.save_status(jung['id'], '보직 수행기간', '3년')
    # 사번으로 직접 추가하면 바로 채워진다 (불러오기 전에도)
    leaders.add_leader('한직접', '파트장', '', 'L004')
    han = {x['성명']: x for x in leaders.list_status()}['한직접']
    assert han['부서명'] == '경영지원' and han['CL'] == 'CL3'


def test_head_columns_follow_assignment_title(env):
    assert [leader_sync.head_layer(a, 1) for a in ('PM', 'PL', '파트장', '그룹장', '팀장', '본부장', '연구위원', 'APM팀')] == \
        [3, 2, 3, 2, 1, 1, 1, 1]
    assert leader_sync.head_layer('', 3) == 3
    team = [t for t in TEAM if t[9] != 'L001'] + [  # 박팀장이 과제 단계(3)가 아닌 2단계 조직의 PM 으로 등록된 경우
        ('비전과제', 'R&D', 'AI센터', 'AI팀', '비전과제', '1012', 'D-V', 'D-AI', '2', 'L001', '박팀장', 'PM', '', '2026', '09', '30'),
        ('AI팀', 'R&D', 'AI센터', 'AI팀', '', '1010', 'D-AI', 'D-C', '', 'L003', '최예전', 'PL', '', '2026', '09', '30')]
    _team(env, team)
    got = {x['name']: x['status'] for x in leader_sync.fetch_leaders()}
    assert (got['박팀장']['보직구분'], got['박팀장']['보직상세']) == ('5. 파트장/PM(공식)', '51. PM(공식)')
    assert (got['최예전']['보직구분'], got['최예전']['보직상세']) == ('4. 그룹장/PL', '41. PL')  # 단계 칸이 비어도 직책명으로


def test_numeric_sids_keep_leading_zeros(env, tmp_path):
    from services import excel_import
    assert [store.norm_sid(v) for v in ('12345', '12345.0', '00012345', 'E001', ' 7 ', '', '123456789')] == \
        ['00012345', '00012345', '00012345', 'E001', '00000007', '', '123456789']
    # 엑셀이 숫자로 읽어 0 이 지워진 사번 — DB 에 없어도 8자리로 새로 넣는다
    table = {'headers': ['사원번호', '성명', '과제구분'], 'rows': [['12345', '영빠짐', '국책']]}
    targets = [m['target'] for m in excel_import.suggest_mapping(table['headers'], table['rows'], use_ai=False,
                                                                   role='leader')]
    r = excel_import.run(table, targets, create_missing=True, apply=True, role='leader')
    assert r['created'] == ['영빠짐']
    row = {x['성명']: x for x in leaders.list_status()}['영빠짐']
    assert row['사원번호'] == '00012345'
    r = excel_import.run(table, targets, apply=True, role='leader')  # 다시 올려도 같은 사람으로
    assert r['matched'] == 1 and r['created'] == []
    leaders.add_leader('직접', source_id='777')
    assert '00000777' in {x['사원번호'] for x in leaders.list_status()}
    # 내보낸 엑셀의 사원번호 칸은 텍스트 서식
    wb = load_workbook(io.BytesIO(leaders.export_xlsx()))
    assert {c.number_format for c in list(wb['리더급 현황'].columns)[0][1:]} == {'@'}
    # 예전에 짧게 들어간 사번은 시작할 때 8자리로 (겹치면 그대로)
    from services.db import Person
    with db.SessionLocal() as s:
        s.add(Person(name='짧은', source_id='4321', role='leader'))
        s.add(Person(name='겹침', source_id='777', role='leader'))  # 00000777 이 이미 있음
        s.commit()
    db.configure(str(db.engine.url))
    got = {p['name']: p['source_id'] for p in store.list_people(role='leader', include_inactive=True)}
    assert got['짧은'] == '00004321' and got['겹침'] == '777'


def test_delete_leaders_stays_deleted_after_sync(env):
    people_sync.sync_people()
    leader_sync.sync_leaders()
    rows = {x['성명']: x for x in leaders.list_status()}
    hid = store.add_history(None, '면담', '동향', author='나', person_ids=[rows['정그룹']['id']])['id']
    res = leaders.delete_leaders([rows['박팀장']['id'], rows['김영수']['id'], rows['정그룹']['id']], by='나')
    assert res['deleted'] == ['박팀장'] and res['execs'] == ['김영수']
    assert res['blocked'][0][0] == '정그룹' and '이 사람에게만' in res['blocked'][0][1]
    assert hid and '박팀장' not in {x['성명'] for x in leaders.list_status()}
    leader_sync.sync_leaders()  # 다시 불러와도 생기지 않는다
    assert '박팀장' not in {x['성명'] for x in leaders.list_status()}
    assert leaders.excluded_sids() == {'L001'}
    leaders.add_leader('박팀장', '팀장', '', 'L001')  # 같은 사번으로 직접 추가하면 다시
    assert leaders.excluded_sids() == set()
    leader_sync.sync_leaders()
    assert [x['성명'] for x in leaders.list_status()].count('박팀장') == 1


def test_plan_then_apply_only_chosen(env):
    from sqlalchemy import create_engine, text
    first = leader_sync.plan_leaders()
    assert {i['kind'] for i in first['items']} >= {'add', 'extras'} and leaders.list_status() == []  # 제안만
    leader_sync.apply_leaders([i['key'] for i in first['items'] if i['key'] != 'add:L002'])
    names = {x['성명'] for x in leaders.list_status()}
    assert '박팀장' in names and '정그룹' not in names
    with create_engine(f'sqlite:///{env}').begin() as c:
        c.execute(text("UPDATE researchers SET position='CL5' WHERE researcher_id='L001'"))
    _team(env, [t for t in TEAM if t[9] != 'M001'])  # 바뀌는 것 없음(서마스터는 R.Master 라 그대로)
    plan = leader_sync.plan_leaders()
    by_key = {i['key']: i for i in plan['items']}
    assert 'set:L001' in by_key and '직급 CL4 → CL5' in by_key['set:L001']['label']
    assert 'CL CL4 → CL5' in by_key['set:L001']['label']  # 현황 칸도
    assert 'add:L002' in by_key  # 지난번에 고르지 않은 새 리더는 다시 제안
    park = {x['성명']: x for x in leaders.list_status()}['박팀장']
    assert park['CL'] == 'CL4'  # 제안만으로는 그대로
    r = leader_sync.apply_leaders(['set:L001'])
    assert r['updated'] == ['박팀장'] and r['added'] == []
    assert {x['성명']: x for x in leaders.list_status()}['박팀장']['CL'] == 'CL5'
    assert not any(i['key'] == 'set:L001' for i in leader_sync.plan_leaders()['items'])  # 반영 뒤엔 제안 없음


def test_sorted_by_org_code(env):
    # 반도체연구소(2000) 아래지만 조직코드가 1500 인 팀 — 조직코드 순이면 반도체연구소보다 앞
    _team(env, TEAM + [('X팀', 'R&D', '반도체연구소', 'X팀', '', '1500', 'D-X', 'D-S', '2', 'L004', '한직접', '팀장', '',
                        '2026', '09', '30')])
    people_sync.sync_people()
    leader_sync.sync_leaders()
    assert [x['성명'] for x in leaders.list_status()] == ['김영수', '박팀장', '서마스터', '한직접', '정그룹']


def test_start_date_format_and_tenure_years(env):
    from datetime import date
    assert [leaders.norm_start_date(v) for v in ('2023.3.1', '20230301', '2023/3/1', '2023-03', '2023년 3월 1일',
                                                 '2023-03-01', '모름', '')] == \
        ['2023-03-01'] * 6 + ['모름', '']
    assert leaders.tenure_years('2024-11-15', today=date(2026, 11, 15)) == '2.0년'
    assert leaders.tenure_years('2026-05-15', today=date(2026, 11, 15)) == '0.5년'
    assert leaders.tenure_years('모름') == ''
    leader_sync.sync_leaders()
    park = {x['성명']: x for x in leaders.list_status()}['박팀장']
    assert park['보직 수행시작일'] == '2026-06-30' and park['보직 수행기간'].endswith('년')
    leaders.save_status(park['id'], '보직 수행시작일', '2020.1.2')
    park = {x['성명']: x for x in leaders.list_status()}['박팀장']
    assert park['보직 수행시작일'] == '2020-01-02' and park['edited'] == ['보직 수행시작일']
    with pytest.raises(ValueError):
        leaders.save_status(park['id'], '보직 수행기간', '9.9년')


def test_leader_status_versions_by_valid_date():
    from services import leader_versions, leaders, store
    a = store.create_person('가리더', position='CL3', role='leader', source_id='L1')
    store.create_person('나리더', position='CL3', role='leader', source_id='L2')
    leaders.save_status(a['id'], '과제구분', '선행')
    v1 = leader_versions.save('2026-06-30', by='나', note='상반기')
    assert (v1['valid_date'], v1['count'], v1['note']) == ('2026-06-30', 2, '상반기')
    # 현황이 바뀜 → 새 유효일 버전
    leaders.save_status(a['id'], '과제구분', '양산')
    store.create_person('다리더', role='leader', source_id='L3')
    v2 = leader_versions.save('2026-12-31')
    assert [v['valid_date'] for v in leader_versions.list_versions()] == ['2026-12-31', '2026-06-30']
    assert leader_versions.as_of('2026-09-01')['valid_date'] == '2026-06-30'
    assert leader_versions.as_of('2026-01-01') is None
    old = leader_versions.get('2026-06-30')
    assert next(r for r in old['rows'] if r['성명'] == '가리더')['과제구분'] == '선행'  # 그때 값 그대로
    d = leader_versions.diff(old['rows'], leader_versions.get('2026-12-31')['rows'])
    assert [r['성명'] for r in d['added']] == ['다리더'] and d['removed'] == []
    assert d['changed'] == [{'name': '가리더', 'key': 'L1', 'cols': [('과제구분', '선행', '양산')]}]
    assert leader_versions.summary(d) == '새로 1명 · 바뀜 1명'
    # 같은 유효일로 다시 저장하면 바꾼다, 바뀐 게 없으면 자동 저장은 건너뛴다
    assert leader_versions.save('2026-12-31', note='다시')['note'] == '다시' and len(leader_versions.list_versions()) == 2
    assert leader_versions.export_xlsx(old)[:2] == b'PK'
    with pytest.raises(ValueError):
        leader_versions.save('12월 말')
    leader_versions.delete('2026-12-31')
    assert [v['valid_date'] for v in leader_versions.list_versions()] == ['2026-06-30']
    assert v2['count'] == 3


def test_versions_are_only_saved_on_purpose():
    """명단은 기간으로 계산 — 확정본(버전)은 사람이 저장할 때만 남는다."""
    from services import leader_versions, leaders, store
    a = store.create_person('가리더', role='leader', source_id='L1')
    assert leader_versions.save_if_changed(note='SAIT 불러오기') is None
    leaders.save_status(a['id'], '과제구분', '선행')
    assert leader_versions.save_if_changed(note='엑셀 업로드') is None and leader_versions.list_versions() == []


def test_roster_removal_keeps_people_and_can_be_undone():
    from services import leader_sync, leaders, store
    a = store.create_person('가리더', role='leader', source_id='L1')
    store.create_person('나리더', role='leader', source_id='L2')
    h = store.add_history(None, '가리더 면담', '동향', person_ids=[a['id']])
    r = leaders.remove_from_roster([a['id']], by='나')
    assert r['removed'] == ['가리더']
    p = store.get_person(a['id'])
    assert p is not None and p['hr_state'] == 'former' and store.get_history(h['id'])['people'][0]['id'] == a['id']
    assert [x['성명'] for x in leaders.list_status()] == ['나리더']
    assert '가리더' in [x['성명'] for x in leaders.list_status(include_former=True)]
    assert 'L1' in leaders.excluded_sids()
    assert leaders.restore_to_roster([a['id']]) == ['가리더']
    assert store.get_person(a['id'])['hr_state'] == 'current' and 'L1' not in leaders.excluded_sids()
    assert sorted(x['성명'] for x in leaders.list_status()) == ['가리더', '나리더']


def test_edit_roster_by_reference_date():
    from services import leader_terms, leader_versions, leaders, store
    a = store.create_person('가리더', role='leader', source_id='L1')
    b = store.create_person('나리더', role='leader', source_id='L2')
    # 어느 기준일이든 기간으로 계산한 명단 — 버전은 생기지 않는다
    rows, src = leader_versions.rows_for('2026-03-01')
    assert src == 'terms' and len(rows) == 2 and leader_versions.get('2026-03-01') is None
    leader_versions.edit_cell('2026-03-01', str(a['id']), '과제구분', '선행')
    assert leader_versions.list_versions() == []
    rows, _ = leader_versions.rows_for('2026-07-01')  # 같은 기간이라 그 뒤 기준일에도
    assert next(r for r in rows if r['성명'] == '가리더')['과제구분'] == '선행'
    # 7월부터 빼기 — 3월 명단·사람은 그대로
    assert leader_versions.remove('2026-07-01', [str(b['id'])]) == ['나리더']
    assert [r['성명'] for r in leader_versions.rows_for('2026-07-01')[0]] == ['가리더']
    assert len(leader_versions.rows_for('2026-03-01')[0]) == 2 and store.get_person(b['id'])
    # 다시 넣기 — 지난 기간을 그날부터 이어서
    assert leader_versions.add('2026-09-01', [b['id']]) == ['나리더']
    assert sorted(r['성명'] for r in leader_versions.rows_for('2026-09-01')[0]) == ['가리더', '나리더']
    assert [r['성명'] for r in leader_versions.rows_for('2026-08-01')[0]] == ['가리더']
    # 계산 칸은 못 고친다
    with pytest.raises(ValueError):
        leader_versions.edit_cell('2026-07-01', str(a['id']), '보직 수행기간', '3년')
    # 보직 기간을 넣으면 보직 수행시작일·기간이 그 기준일로 계산된다
    leader_terms.add_term(a['id'], leader_terms.POST, '파트장', '2025-07-01', org_levels={3: '비전파트'}, layer=3)
    r = leader_terms.roster_row(a['id'], '2026-07-01')
    assert (r['보직 수행시작일'], r['보직 수행기간'], r['과제/파트명'], r['보직상세']) == ('2025-07-01', '1.0년', '비전파트', '50. 파트장(공식)')
    assert {c['id'] for c in leaders.people_choices()} == {a['id'], b['id']}


def test_columns_per_reference_date(tmp_path, monkeypatch):
    from services import leader_versions, leaders, store
    monkeypatch.setattr(db, 'DATA_DIR', str(tmp_path))
    a = store.create_person('가리더', role='leader', source_id='L1')
    assert leaders.live_columns() == leaders.DEFAULT_COLUMNS and '구분' not in leaders.live_columns()
    # 칸을 숨기고 '승진 예정' 칸을 더해 값을 적는다
    cols = ['성명', 'CL', '직책구분', '승진 예정']
    leader_versions.set_columns('', cols)
    assert leaders.live_columns() == cols
    leaders.save_status(a['id'], '승진 예정', '2027 상무')
    row = next(r for r in leaders.list_status() if r['id'] == a['id'])
    assert row['승진 예정'] == '2027 상무'
    with pytest.raises(ValueError, match='없는 칸'):
        leaders.save_status(a['id'], '아무 칸', 'x')
    # 확정본이 없는 기준일은 지금 칸 — 칸을 바꾸면 지금 칸이 바뀐다 (버전은 생기지 않음)
    assert leader_versions.columns_for('2026-03-01') == cols
    leader_versions.set_columns('2026-03-01', ['성명', 'CL', '승진 예정'])
    assert leaders.live_columns() == ['성명', 'CL', '승진 예정'] and leader_versions.list_versions() == []
    # 확정본의 칸은 그 확정본에만
    leader_versions.save('2026-03-01')
    leader_versions.set_columns('2026-03-01', ['성명', 'CL', 'Platform'])
    v = leader_versions.get('2026-03-01')
    assert v['columns'] == ['성명', 'CL', 'Platform'] and leaders.live_columns() == ['성명', 'CL', '승진 예정']
    assert leader_versions.columns_for('2026-06-01') == ['성명', 'CL', '승진 예정']
    from openpyxl import load_workbook
    import io
    ws = load_workbook(io.BytesIO(leader_versions.export_xlsx(v))).active
    assert [c.value for c in ws[1]] == ['성명', 'CL', 'Platform']
    # 숨겨도 값은 남는다
    leader_versions.set_columns('', ['성명', 'CL'])
    assert next(r for r in leaders.list_status() if r['id'] == a['id'])['승진 예정'] == '2027 상무'
    assert leaders.clean_columns(['CL']) == ['성명', 'CL']
    # 더한 칸 값은 기준일 기간에 — 지난 기준일에서 고쳐도
    leader_versions.set_columns('', ['성명', '비고'])
    leader_versions.edit_cell('2026-03-01', str(a['id']), '비고', '휴직 복귀')
    assert leader_versions.rows_for('2026-03-01')[0][0]['비고'] == '휴직 복귀'


def test_row_refresh_after_edit_shows_saved_values():
    import json
    import app  # noqa: F401 — 페이지 등록
    from pages import leaders as page
    from services import leader_terms, leaders, store
    from services.db import Person
    a = store.create_person('가리더', role='leader', source_id='L1')
    with db.SessionLocal() as s:
        s.get(Person, a['id']).leader_info = json.dumps({'Platform': 'AI센터'}, ensure_ascii=False)
        s.commit()
    assert leaders.sait_values(a['id'])['Platform'] == 'AI센터'
    leader_terms.add_term(a['id'], leader_terms.POST, '팀장', '2022-01-01', org_levels={1: 'AI센터'}, layer=1)
    cols = ['성명', 'Platform', '보직 수행시작일', '보직 수행기간']
    saved, errors = page._save_cells('', a['id'], {'Platform': 'DS부문', '보직 수행시작일': '2023.3.1', '없는칸': 'x'}, '나')
    assert saved == ['Platform', '보직 수행시작일'] and errors and '없는칸' in errors[0]
    row = page._fresh_row('', a['id'], cols)
    assert row['Platform'] == 'DS부문' and '|Platform|' in row['ov'] and row['보직 수행시작일'] == '2023-03-01'
    assert row['보직 수행기간'].endswith('년') and row['edit'] == '✎'
    page._save_cells('', a['id'], {'Platform': ''}, '나')  # 비우면 보직 기간의 조직으로
    row = page._fresh_row('', a['id'], cols)
    assert row['Platform'] == 'AI센터' and '|Platform|' not in row['ov']


def test_move_rows_today_and_by_reference_date(tmp_path, monkeypatch):
    from services import leader_terms, leader_versions, leaders, store
    monkeypatch.setattr(db, 'DATA_DIR', str(tmp_path))
    assert leader_versions.move_keys(['a', 'b', 'c', 'd'], ['c', 'd'], up=True) == ['a', 'c', 'd', 'b']
    assert leader_versions.move_keys(['a', 'b', 'c'], ['a'], up=True) == ['a', 'b', 'c']  # 맨 위에서 멈춤
    assert leader_versions.move_keys(['a', 'b', 'c'], ['a'], up=False) == ['b', 'a', 'c']
    ids = [store.create_person(n, role='leader', source_id=f'L{i}')['id'] for i, n in enumerate(['가', '나', '다'])]
    names = lambda: [r['성명'] for r in leaders.list_status()]  # noqa: E731
    assert names() == ['가', '나', '다']  # 편제 순 (같은 조직이면 이름 순)
    leaders.move([ids[0]], up=False)  # 가를 한 칸 아래로
    assert names() == ['나', '가', '다']
    leaders.move([ids[2]], up=True)  # 다를 한 칸 위로
    assert names() == ['나', '다', '가']
    d = store.create_person('라', role='leader', source_id='L9')  # 새로 들어온 사람은 맨 아래
    assert names()[-1] == '라'
    leaders.reset_order()
    assert names() == ['가', '나', '다', '라']
    # 기준일마다 순서 — 저장한 기준일부터 다음에 저장한 기준일 전까지 이어진다
    from datetime import date, timedelta
    today = date.today()
    past, mid = (today - timedelta(days=60)).isoformat(), (today - timedelta(days=30)).isoformat()
    on = lambda day: [r['성명'] for r in leader_terms.roster(day)]  # noqa: E731
    assert on(past) == ['가', '나', '다']  # 라는 오늘 들어와 지난 기준일 명단에 없다
    leaders.move([ids[2]], up=True, day=past)  # 지난 기준일에 다를 한 칸 위로
    assert on(past) == ['가', '다', '나'] and on(mid) == ['가', '다', '나']
    assert names() == ['가', '나', '다', '라']  # 오늘은 위에서 편제 순으로 되돌려 둔 그대로
    leaders.move([ids[0]], up=False)  # 오늘 가를 아래로 — 지난 기준일 순서는 그대로
    assert names() == ['나', '가', '다', '라'] and on(past) == ['가', '다', '나']
    assert on(today.isoformat()) == names()
    leaders.reset_order(mid)  # 가운데 날부터 편제 순 — 오늘 순서·지난 기준일 순서는 그대로
    assert on(mid) == ['가', '나', '다'] and on(past) == ['가', '다', '나'] and names()[0] == '나'
    assert leaders.order_days() == [past, mid, today.isoformat()]
    # 지난 기준일 명단(버전 화면)에서 옮겨도 그 기준일 순서로
    rows, _ = leader_versions.rows_for(past)
    first = leader_versions.row_key(rows[0])
    leader_versions.move(past, [first], up=False)
    assert leader_versions.row_key(leader_versions.rows_for(past)[0][1]) == first and names()[0] == '나'


def test_old_order_file_is_the_first_order(tmp_path, monkeypatch):
    """예전 파일(기준일 없는 순서 하나)은 처음 순서로 — 순서를 저장한 기준일 전에는 그 순서."""
    import json
    from services import leaders
    monkeypatch.setattr(db, 'DATA_DIR', str(tmp_path))
    (tmp_path / 'leader_order.json').write_text(json.dumps({'order': [3, 1, 2]}), encoding='utf-8')
    assert leaders.live_order() == [3, 1, 2] and leaders.live_order('2020-01-01') == [3, 1, 2]
    leaders.set_live_order([1, 2, 3], '2026-01-01')
    assert leaders.live_order('2025-12-31') == [3, 1, 2] and leaders.live_order('2026-01-02') == [1, 2, 3]


def test_overwrite_reference_date_from_excel(tmp_path, monkeypatch):
    from services import leader_terms, leader_versions, leaders, store
    monkeypatch.setattr(db, 'DATA_DIR', str(tmp_path))
    a = store.create_person('가리더', role='leader', source_id='00000001')
    b = store.create_person('나리더', role='leader', source_id='00000002')
    leader_terms.ensure()
    leader_terms.add_term(a['id'], leader_terms.POST, '파트장', '2025-01-01', org_levels={3: '비전파트'}, layer=3)
    table = {'headers': ['사원번호', '성명', 'CL', '보직 수행시작일', '승진 예정'],
             'rows': [['1', '가리더', 'CL4', '2024.3.1', '상무'],  # 엑셀이 앞 0 을 지운 사번
                      ['', '없는사람', 'CL3', '', ''],
                      ['', '', '', '', '']]}
    up = leader_versions.read_upload(table)
    assert (up['matched'], up['unmatched'], up['skipped']) == (1, ['없는사람'], 1)
    assert up['columns'] == ['사원번호', '성명', 'CL', '보직 수행시작일', '승진 예정']
    assert up['rows'][0]['person_id'] == a['id'] and up['rows'][0]['보직 수행시작일'] == '2024-03-01'
    r = leader_versions.replace_from_upload('2026-03-01', up, by='나')
    # 나리더는 그날부터 빠지고, 앱에 없는 사람은 넣지 못한다고 알려 준다
    assert r['count'] == 1 and any('없는사람' in e for e in r['errors'])
    got = leader_terms.roster_row(a['id'], '2026-03-01')
    assert (got['CL'], got['보직 수행시작일'], got['보직 수행기간'], got['승진 예정']) == ('CL4', '2024-03-01', '2.0년', '상무')
    assert '승진 예정' in leaders.live_columns()
    assert leader_terms.roster_row(b['id'], '2026-03-01') is None and leader_terms.roster_row(b['id'], '2026-02-28')
    assert leader_versions.list_versions() == []  # 확정본은 따로 저장할 때만
    with pytest.raises(ValueError, match='성명'):
        leader_versions.read_upload({'headers': ['이름', '부서'], 'rows': [['a', 'b']]})


def test_sait_changes_can_be_applied_value_by_value(env):
    from sqlalchemy import create_engine, text
    leader_sync.sync_leaders()
    with create_engine(f'sqlite:///{env}').begin() as c:
        c.execute(text("UPDATE researchers SET position='CL5' WHERE researcher_id='L001'"))
    plan = leader_sync.plan_leaders()
    item = next(i for i in plan['items'] if i['key'] == 'set:L001')
    cells = {c['column']: c for c in item['cells']}
    assert cells['직급']['old'] == 'CL4' and cells['직급']['new'] == 'CL5' and cells['직급']['kind'] == '변경'
    assert 'CL' in cells  # 현황 칸도 값마다
    # 직급만 고르고 현황 칸 CL 은 뺀다 → CL 은 그대로, 다음 불러오기 때 다시 제안
    leader_sync.apply_leaders(['cell:L001:직급'])
    park = {x['성명']: x for x in leaders.list_status()}['박팀장']
    assert park['CL'] == 'CL4' and store.get_person(park['id'])['position'] == 'CL5'
    again = next(i for i in leader_sync.plan_leaders()['items'] if i['key'] == 'set:L001')
    assert [c['column'] for c in again['cells']] == ['CL']
    leader_sync.apply_leaders(['cell:L001:CL'])
    assert {x['성명']: x for x in leaders.list_status()}['박팀장']['CL'] == 'CL5'
    assert not any(i['key'] == 'set:L001' for i in leader_sync.plan_leaders()['items'])


def test_excel_upload_shows_each_value_and_can_skip():
    from services import excel_import, leaders, store
    a = store.create_person('가리더', role='leader', source_id='00000001')
    leaders.save_status(a['id'], '과제구분', '선행')
    table = {'headers': ['사원번호', '성명', '과제구분', '과제명', 'Platform'],
             'rows': [['1', '가리더', '양산', '새 과제', ''], ['9', '새리더', '선행', '', '']]}
    targets = ['key:source_id', 'key:name', 'status:과제구분', 'status:과제명', 'ignore']
    prev = excel_import.run(table, targets, create_missing=True, apply=False, role='leader')
    cells = {c['key']: c for c in prev['cells']}
    assert cells['0:status:과제구분']['old'] == '선행' and cells['0:status:과제구분']['new'] == '양산'
    assert cells['0:status:과제구분']['kind'] == '변경' and cells['0:status:과제명']['kind'] == '추가'
    assert cells['1:__new']['kind'] == '새 사람'
    # 과제명 값과 새 사람은 빼고 반영
    r = excel_import.run(table, targets, create_missing=True, apply=True, role='leader',
                         skip={'0:status:과제명', '1:__new'})
    row = {x['성명']: x for x in leaders.list_status()}['가리더']
    assert (row['과제구분'], row['과제명']) == ('양산', '') and r['created'] == []
    assert '새리더' not in {x['성명'] for x in leaders.list_status()}


def test_version_overwrite_value_by_value():
    from services import leader_versions, store
    a = store.create_person('가리더', role='leader', source_id='00000001')
    store.create_person('나리더', role='leader', source_id='00000002')
    leader_versions.edit_cell('2026-03-01', str(a['id']), 'CL', 'CL3')
    up = leader_versions.read_upload({'headers': ['사원번호', '성명', 'CL', '과제구분'],
                                      'rows': [['1', '가리더', 'CL4', '선행'], ['', '새사람', 'CL2', '']]})
    rows, _ = leader_versions.rows_for('2026-03-01')
    ch = {c['key']: c for c in leader_versions.cell_changes(rows, up['rows'], up['columns'])}
    k = str(a['id'])
    assert ch[f'{k}|CL']['kind'] == '변경' and ch[f'{k}|과제구분']['kind'] == '추가'
    assert ch['name:새사람|__add']['kind'] == '새 사람'
    removed = [c for c in ch.values() if c['kind'] == '빠지는 사람']
    assert [c['name'] for c in removed] == ['나리더']
    # CL 변경과 나리더 빼기는 반영하지 않음 → CL 은 CL3 그대로, 나리더는 남는다
    r = leader_versions.replace_from_upload('2026-03-01', up, skip={f'{k}|CL', removed[0]['key']})
    got = {x['성명']: x for x in leader_versions.rows_for('2026-03-01')[0]}
    assert sorted(got) == ['가리더', '나리더'] and r['count'] == 2
    assert (got['가리더']['CL'], got['가리더']['과제구분']) == ('CL3', '선행')


def test_edit_day_without_version_loads_previous():
    """확정본이 없는 기준일을 고치려 하면 직전 기준일 명단을 불러올 수 있다 — 그날 명단을 직전 확정본과 같게
    (빠진 사람은 그날부터 빼고, 칸 값도), 그날 확정본도 저장."""
    from services import leader_terms, leader_versions, store
    a = store.create_person('가리더', role='leader', source_id='L1', position='CL3')
    b = store.create_person('나리더', role='leader', source_id='L2', position='CL3')
    for p in (a, b):
        leader_terms.add_term(p['id'], leader_terms.POST, '팀장', '2024-01-01', '', org_levels={1: 'AI센터'}, layer=1)
    leader_terms.set_cell('2026-01-01', a['id'], '과제구분', '선행')
    leader_terms.set_cell('2026-01-01', b['id'], '과제구분', '양산')
    leader_versions.save('2026-01-01')
    leader_terms.leave([b['id']], '2026-01-01')  # 확정본 저장 뒤에 나리더를 뺐다 (기간에서)
    leader_terms.set_cell('2026-01-01', a['id'], '과제구분', '기초')
    st = leader_versions.start_edit('2026-03-01')
    assert st == {'day': '2026-03-01', 'today': False, 'has': False, 'previous': '2026-01-01'}
    r = leader_versions.load_previous('2026-03-01', by='나')
    assert r['from'] == '2026-01-01' and r['count'] == 2 and not r['errors']
    got = {x['성명']: x for x in leader_versions.rows_for('2026-03-01')[0]}
    assert sorted(got) == ['가리더', '나리더'] and got['가리더']['과제구분'] == '선행'
    assert leader_versions.get('2026-03-01')['note'] == '2026-01-01 명단을 불러옴'
    assert leader_versions.start_edit('2026-03-01')['has']
    with pytest.raises(ValueError, match='이전에 저장된'):
        leader_versions.load_previous('2025-06-01')


def test_rename_columns(tmp_path, monkeypatch):
    from services import excel_import, leader_versions, leaders, store
    monkeypatch.setattr(db, 'DATA_DIR', str(tmp_path))
    a = store.create_person('가리더', role='leader', source_id='L1')
    # 기본 칸 — 보이는 이름만
    leaders.rename_column('과제구분', '과제 유형')
    assert leaders.label('과제구분') == '과제 유형' and leaders.column_of('과제 유형') == '과제구분'
    assert excel_import.rule_match('과제 유형', [], 'leader') == 'status:과제구분'  # 바꾼 이름으로 올려도
    assert excel_import.rule_match('과제구분', [], 'leader') == 'status:과제구분'  # 원래 이름도
    leaders.rename_column('과제구분', '과제구분')  # 원래 이름으로 되돌리기
    assert leaders.labels() == {}
    # 더한 칸 — 이름 자체를 바꾸고 오늘 값·버전 값도 옮긴다
    leader_versions.set_columns('', ['성명', '승진예정'])
    leaders.save_status(a['id'], '승진예정', '상무')
    leader_versions.save('2026-03-01')
    leaders.rename_column('승진예정', '승진 예정')
    assert leaders.live_columns() == ['성명', '승진 예정']
    row = next(r for r in leaders.list_status() if r['id'] == a['id'])
    assert row['승진 예정'] == '상무' and '승진예정' not in row
    v = leader_versions.get('2026-03-01')
    assert v['columns'] == ['성명', '승진 예정'] and v['rows'][0]['승진 예정'] == '상무'
    with pytest.raises(ValueError, match='이미 있습니다'):
        leaders.rename_column('승진 예정', 'Platform')
    with pytest.raises(ValueError, match='찾을 수 없습니다'):
        leaders.rename_column('없는칸', '새칸')


def test_search_all_sait_people_and_add_to_roster(env):
    from services import leader_versions, store
    hits = leader_sync.search_people('최예')  # 리더가 아닌 사람도 People in SAIT 임직원이면 찾는다
    assert [(h['sid'], h['name'], h['current']) for h in hits] == [('L003', '최예전', True)]
    assert {h['sid'] for h in leader_sync.search_people('L00')} >= {'L001', 'L002', 'L003', 'L004'}  # 사번으로도
    assert leader_sync.search_people('') == []
    # 오늘 명단에 넣기 — 없으면 리더로 새로 넣고 현황 칸도 채운다
    pid, what = leaders.person_for_sait('L003', '최예전', 'CL3', '소재팀')
    assert what == '새로 넣음' and store.get_person(pid)['source_id'] == 'L003'
    assert '최예전' in [r['성명'] for r in leaders.list_status()]
    assert leaders.person_for_sait('L003', '최예전')[1] == '이미 있음'
    # 다른 기준일에만 넣기 — 오늘 명단에는 들어가지 않는다
    pid2, what2 = leaders.person_for_sait('L004', '한직접', 'CL3', '경영지원', on_roster=False)
    assert what2 == '새로 넣음' and '한직접' not in [r['성명'] for r in leaders.list_status()]
    leader_versions.add('2026-03-01', [pid2])
    assert '한직접' in [r['성명'] for r in leader_versions.rows_for('2026-03-01')[0]]
    # 지난 리더를 오늘 명단에 다시 넣으면 되돌린다
    assert leaders.person_for_sait('L004', '한직접')[1] == '명단으로 되돌림'
    assert '한직접' in [r['성명'] for r in leaders.list_status()]


def test_row_editor_shows_other_leaders_values_as_options():
    """✎ 줄 고치기 — 다른 리더의 같은 칸 값이 ▾ 보기로 뜨고, 고르면 입력 칸에 들어가며 직접 적을 수도 있다."""
    from unittest.mock import patch

    import app  # noqa: F401 — 페이지 등록
    from pages import leaders as page

    def _find(node, pred, out):
        if pred(node):
            out.append(node)
        kids = getattr(node, 'children', None)
        for k in (kids if isinstance(kids, list) else [kids] if kids is not None else []):
            if hasattr(k, 'to_plotly_json'):
                _find(k, pred, out)
        return out

    col = page._field('과제구분', '선행', False, {}, 0, ['선행', '양산', '기반'])
    items = _find(col, lambda n: type(n).__name__ == 'DropdownMenuItem', [])
    assert [i.children for i in items] == ['선행', '양산', '기반']
    assert _find(col, lambda n: getattr(n, 'id', None) == {'type': 'le-f', 'col': '과제구분'}, [])[0].value == '선행'
    assert not _find(page._field('메모', '', False, {}, 1, []), lambda n: type(n).__name__ == 'DropdownMenu', [])

    def ctx_with(t):
        return patch.object(page, 'ctx', type('C', (), {'triggered_id': t})())
    with ctx_with({'type': 'le-o', 'col': '과제구분', 'v': 2}):
        assert page.pick_option([None, None, 1], ['선행', '양산', '기반']) == '기반'
    with ctx_with({'type': 'le-o', 'col': '과제구분', 'v': 0}):  # 칸이 새로 그려질 때(눌린 적 없음)는 그대로
        assert page.pick_option([None, None, None], ['선행', '양산', '기반']) is page.no_update


def test_save_view_as_other_valid_date_and_delete():
    """보이는 명단을 기준일 확정본으로 저장(있으면 덮어쓰기) · 확정본 지우기."""
    from datetime import date

    from services import leader_terms, leader_versions, leaders, store
    a = store.create_person('가리더', role='leader', source_id='L1')
    store.create_person('나리더', role='leader', source_id='L2')
    leader_terms.ensure()  # 처음 화면을 열 때처럼 — 지금 명단으로 기간을 만든다
    leaders.save_status(a['id'], '과제구분', '선행')
    leader_terms.add_term(a['id'], leader_terms.POST, '파트장', '2020-01-01', org_levels={3: '비전파트'}, layer=3)
    # 오늘 명단 → 2025-01-01 확정본, 그날 기간으로 계산 (보직 수행기간은 그 날짜 기준)
    v = leader_versions.save_as('', '2025-01-01', by='나', note='연초')
    assert (v['valid_date'], v['count'], v['note']) == ('2025-01-01', 2, '연초')
    row = next(r for r in leader_versions.get('2025-01-01')['rows'] if r['성명'] == '가리더')
    assert row['과제구분'] == '선행' and row['보직 수행기간'] == leaders.tenure_years('2020-01-01', today=date(2025, 1, 1))
    # 확정본은 저장한 그대로 — 명단이 바뀌어도
    leader_versions.remove('2025-01-01', [str(a['id'])])
    assert leader_versions.get('2025-01-01')['count'] == 2
    v2 = leader_versions.save_as('2025-01-01', '2025-07-01')
    assert v2['count'] == 1 and leader_versions.get('2025-07-01')['note'] == ''
    # 있는 날짜에 덮어쓰기 — 메모는 비우면 그대로
    leader_versions.save('2025-03-01', note='3월', rows=[])
    v3 = leader_versions.save_as('', '2025-03-01')
    assert v3['count'] == 1 and v3['note'] == '3월'
    with pytest.raises(ValueError):  # 지난 기준일 명단으로 오늘을 덮지 않는다
        leader_versions.save_as('2025-01-01', date.today().isoformat())
    with pytest.raises(ValueError):
        leader_versions.save_as('', '')
    leader_versions.delete('2025-03-01')
    assert [x['valid_date'] for x in leader_versions.list_versions()] == ['2025-07-01', '2025-01-01']
    assert store.get_person(a['id']) is not None  # 사람은 그대로


def test_export_file_name_and_list_follow_valid_date(env):
    """내려받기·메일 첨부 — 파일 이름 날짜는 내려받는 날이 아니라 기준일, 내용도 그 기준일 명단."""
    from datetime import date

    from services import leader_versions
    a = store.create_person('가리더', role='leader', source_id='L1')
    store.create_person('나리더', role='leader', source_id='L2')
    leader_versions.save_as('', '2025-01-01')
    leader_versions.remove('2025-01-01', [str(a['id'])])  # 그날 명단은 나리더만
    assert leaders.export_filename('2025-01-01') == '(25-0101) 대외비_SAIT 리더급 현황.xlsx'
    assert leader_versions.export_filename(leader_versions.get('2025-01-01')) == '(25-0101) 대외비_SAIT 리더급 현황.xlsx'
    today = date.today()
    assert leaders.export_filename(None) == leaders.export_filename(today)
    ws = load_workbook(io.BytesIO(leaders.export_xlsx(['eval', 'career'], day='2025-01-01')))['리더급 현황']
    names = [c.value for c in ws['A'][1:]] + [c.value for row in ws.iter_rows(min_row=2) for c in row]
    assert '나리더' in names and '가리더' not in names
    ws = load_workbook(io.BytesIO(leaders.export_xlsx([], day=today.isoformat())))['리더급 현황']
    assert ws.max_row == 2  # 오늘 — 2025-01-01 부터 빠진 가리더는 오늘도 없다 (나리더 1명)
    # 메일 — 첨부 이름·보낼 때 만드는 파일 모두 기준일
    d = leaders.draft_mail(['eval'], day='2025-01-01')
    assert d['attach_value'] == ['leaders::eval:2025-01-01'] and '2025-01-01 기준' in d['subject']
    assert d['attachments'][0]['label'] == '(25-0101) 대외비_SAIT 리더급 현황.xlsx' and '1명' in d['text']
    from services import outbox
    [(name, data)] = outbox._load_attachments(d['attach_value'])
    assert name == '(25-0101) 대외비_SAIT 리더급 현황.xlsx' and data[:2] == b'PK'
    assert leaders.draft_mail([])['attach_value'] == ['leaders::']  # 오늘이면 예전 모양 그대로
    assert outbox._load_attachments(['leaders::'])[0][0] == leaders.export_filename(today)


def test_gubun_hidden_from_saved_columns_once(tmp_path, monkeypatch):
    """예전에 저장한 칸 목록의 '구분' 은 한 번 빠지고, 다시 켜면 남는다."""
    import json
    from services import leaders
    monkeypatch.setattr(db, 'DATA_DIR', str(tmp_path))
    (tmp_path / 'leader_columns.json').write_text(json.dumps({'columns': ['성명', '구분', 'CL']}), encoding='utf-8')
    assert leaders.live_columns() == ['성명', 'CL']
    leaders.set_live_columns(['성명', 'CL', '구분'])
    assert leaders.live_columns() == ['성명', 'CL', '구분']


def test_export_style_10pt_shrink_to_fit_and_narrow(tmp_path, monkeypatch):
    """엑셀 — 글자 10pt(맑은 고딕, 문서 기본 글꼴도 — 엑셀이 11pt 로 보이지 않게), 모든 칸 셀에 맞춤(줄바꿈 없음),
    긴 글도 열 너비는 기준의 0.5배까지."""
    import io
    from openpyxl import Workbook as WB, load_workbook
    wb = WB()
    ws = wb.active
    ws.append(['성명', '과제명', '메모'])
    ws.append(['가리더', '아주 긴 과제 이름' * 10, 'x'])
    leaders.style_sheet(ws, caps=[30, 40, 30])
    for row in ws.iter_rows():
        for c in row:
            assert c.font.size == 10
    data = ws[2]
    assert all(c.alignment.shrink_to_fit and not c.alignment.wrap_text for c in data)
    assert ws.column_dimensions['B'].width == 20 and ws.column_dimensions['A'].width < 8
    buf = io.BytesIO()
    wb.save(buf)
    back = load_workbook(io.BytesIO(buf.getvalue()))
    assert back._fonts[0].sz == 10 and back.active['A2'].font.name == '맑은 고딕'
    assert back.active['F9'].font.sz == 10  # 빈 칸(표준 스타일)도 10pt


def test_roster_upload_from_mail_attachment(tmp_path, monkeypatch):
    import os

    import app  # noqa: F401
    from openpyxl import Workbook

    from pages import inbox
    from pages import leaders as page
    from services import leader_terms, store
    from services.db import InboundMail, MailAttachment
    monkeypatch.setattr(db, 'DATA_DIR', str(tmp_path))
    a = store.create_person('가리더', role='leader', source_id='00000001')
    leader_terms.ensure()
    leader_terms.add_term(a['id'], leader_terms.POST, '파트장', '2025-01-01', org_levels={3: '비전파트'}, layer=3)
    wb = Workbook()
    wb.active.append(['사원번호', '성명', 'CL'])
    wb.active.append(['00000001', '가리더', 'CL4'])
    buf = io.BytesIO()
    wb.save(buf)
    os.makedirs(os.path.join(db.UPLOAD_DIR, 'mail/1'), exist_ok=True)
    with open(os.path.join(db.UPLOAD_DIR, 'mail/1/명단.xlsx'), 'wb') as f:
        f.write(buf.getvalue())
    with db.SessionLocal() as s:
        s.add(InboundMail(uidl='u', subject='리더 명단', sender='a', body='', status='review', mail_date='2026-03-01',
                          suggestion='{}'))
        s.flush()
        s.add(MailAttachment(mail_id=1, filename='명단.xlsx', file_path='mail/1/명단.xlsx'))
        s.commit()
    monkeypatch.setattr(page, 'ctx', type('C', (), {'triggered_id': 'ld-up-mail-go'})())
    out = page.upload_version(None, None, None, '2026-03-01', 1, None, None, 0, None, None, 1)
    assert out[0]['matched'] == 1 and out[2] == {} and '명단.xlsx' in str(out[1])
    miss = page.upload_version(None, None, None, '2026-03-01', 1, None, None, 0, None, None, None)
    assert miss[0] is None and '고르세요' in str(miss[1])
    assert '/leaders?att=1' in str(inbox._excel_upload_links(1))
    assert "메일 첨부 '명단.xlsx'" in str(page.layout(att='1'))
