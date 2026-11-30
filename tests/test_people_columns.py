"""임원 목록 — 엑셀로 올린 추가 항목·평가·주요 이력을 열로 보기, 엑셀 내보내기."""
import io

import pytest
from openpyxl import load_workbook

from services import db, people_columns, store
from services.db import PersonAttribute, PersonEvaluation, PersonHighlight


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    db.configure('sqlite:///' + str(tmp_path / 'test.db'))
    for k in ('USER_DATABASE_URL', 'DATABASE_URL', 'EXEC_ORG_ROLES'):
        monkeypatch.delenv(k, raising=False)


def _seed():
    a = store.create_person('김상무', position='상무', org='AI센터', source_id='00012345')
    b = store.create_person('이전무', position='전무', org='경영지원')
    with db.transaction() as s:
        s.add_all([PersonAttribute(person_id=a['id'], name='겸직', value='데이터팀장'),
                   PersonEvaluation(person_id=a['id'], year=2025, kind='25MBO', grade='S'),
                   PersonEvaluation(person_id=b['id'], year=2024, kind='종합평가', grade='A'),
                   PersonHighlight(person_id=a['id'], date='2024.03', text='AI센터장 보임', sort=1),
                   PersonHighlight(person_id=a['id'], date='2021', text='상무 승진', sort=2)])
    return a, b


def test_catalog_and_values():
    a, b = _seed()
    opts = {o['value']: o['label'] for o in people_columns.catalog()}
    assert opts['attr:겸직'] == '[추가 항목] 겸직'
    assert list(opts).index('eval:2025:25MBO') < list(opts).index('eval:2024:종합평가')  # 최근 연도 먼저
    assert 'highlights' in opts and 'assignment' in opts and 'name' not in opts  # 기본 열은 이미 보임
    people = people_columns.list_people('', show_all=True)
    rows = {p['name']: r for p, r in zip(people, people_columns.values(
        people, ['name', 'attr:겸직', 'eval:2025:25MBO', 'highlights', 'status']))}
    assert rows['김상무']['attr:겸직'] == '데이터팀장' and rows['김상무']['eval:2025:25MBO'] == 'S'
    assert rows['김상무']['highlights'] == '2024.03 AI센터장 보임\n2021 상무 승진'
    assert rows['이전무']['attr:겸직'] == '' and rows['이전무']['eval:2025:25MBO'] == ''
    assert people_columns.label('eval:2025:25MBO') == '2025 25MBO'


def test_export_visible_columns_and_everything():
    _seed()
    people = people_columns.list_people('', show_all=True)
    keys = people_columns.DEFAULT + ['attr:겸직']
    wb = load_workbook(io.BytesIO(people_columns.export_xlsx(people, keys)))
    assert wb.sheetnames == ['임원']
    head = [c.value for c in wb['임원'][1]]
    assert head[0] == '성명' and head[-1] == '겸직' and len(head) == len(keys)
    wb = load_workbook(io.BytesIO(people_columns.export_xlsx(people, people_columns.all_keys(), detail_sheets=True)))
    assert wb.sheetnames == ['임원', '평가', '주요 이력']
    assert [c.value for c in wb['평가'][2]] == ['00012345', '김상무', 2025, '25MBO', 'S']
    assert wb['주요 이력'].max_row == 3
    assert people_columns.export_filename().endswith('대외비_SAIT 임원 현황.xlsx')


def test_people_page_shows_chosen_columns_and_exports():
    import json
    import app  # noqa: F401
    from pages import people as page
    _seed()
    out = page.render('', True, 0, 0, ['attr:겸직', 'eval:2025:25MBO'])
    text = json.dumps(out[0], default=lambda o: o.to_plurality_json() if hasattr(o, 'to_plurality_json') else str(o),
                      ensure_ascii=False)
    assert '겸직' in text and '데이터팀장' in text and '2025 25MBO' in text
    sent = page.export(1, '', True, ['attr:겸직'], False)
    assert sent['filename'].endswith('임원 현황.xlsx') and sent['base64']


def test_save_edits_changes_only_editable_cells_and_logs():
    from services.db import PersonEvaluation
    a, b = _seed()
    keys = people_columns.DEFAULT + ['assignment', 'aliases', 'attr:겸직', 'eval:2025:25MBO', 'eval:2024:종합평가']
    people = people_columns.list_people('', show_all=True)
    rows = [{'id': p['id'], **r} for p, r in zip(people, people_columns.values(people, keys))]
    by = {r['name']: r for r in rows}
    by['김상무'].update({'org': 'AI연구소', 'attr:겸직': '', 'eval:2025:25MBO': 'A', 'aliases': '김상, 김AI',
                       'source_id': '99999999', 'age': 99})  # 사번·나이는 고칠 수 없는 칸 — 무시
    by['이전무'].update({'assignment': '경영지원실장', 'eval:2024:종합평가': '', 'eval:2025:25MBO': 'B+'})
    res = people_columns.save_edits(list(by.values()), keys, '담당자')
    assert res == {'people': 2, 'cells': 7}
    ka, kb = store.get_person(a['id']), store.get_person(b['id'])
    assert ka['org'] == 'AI연구소' and ka['aliases'] == ['김상', '김AI'] and ka['source_id'] == '00012345'
    assert kb['assignment'] == '경영지원실장'
    vals = {p['name']: r for p, r in zip(people_columns.list_people('', True),
                                        people_columns.values(people_columns.list_people('', True), keys))}
    assert vals['김상무']['attr:겸직'] == '' and vals['김상무']['eval:2025:25MBO'] == 'A'
    assert vals['이전무']['eval:2025:25MBO'] == 'B+' and vals['이전무']['eval:2024:종합평가'] == ''
    with db.SessionLocal() as s:
        assert s.query(PersonEvaluation).filter_by(person_id=b['id'], year=2024).count() == 0  # 등급을 지우면 줄도
    logs = [h for h in store.search_history('', person_id=a['id'], include_auto=True) if h['title'] == '임원 정보 수정']
    assert len(logs) == 1 and '소속: AI센터 → AI연구소' in logs[0]['content'] and '겸직: 데이터팀장 → (없음)' in logs[0]['content']
    assert people_columns.save_edits(list(by.values()), keys, '담당자') == {'people': 0, 'cells': 0}  # 다시 저장 — 바뀐 것 없음
    assert people_columns.editable('source_id') and not people_columns.editable('age')  # 사번은 빈 칸만 채움
    assert people_columns.editable('attr:겸직') and people_columns.editable('eval:2025:25MBO')


def test_edit_log_does_not_count_as_a_record():
    a, _ = _seed()
    keys = people_columns.DEFAULT
    p = store.get_person(a['id'])
    row = {'id': a['id'], **people_columns.values([p], keys)[0], 'org': '새 소속'}
    people_columns.save_edits([row], keys)
    listed = [x for x in people_columns.list_people('', True) if x['id'] == a['id']][0]
    assert listed['count'] == 0 and listed['org'] == '새 소속'


def test_saved_views_private_shared_and_delete():
    v = people_columns.save_view('평가 보기', ['name', 'eval:2025:25MBO', 'attr:겸직', 'eval:2025:25MBO'], 'kim', '김철수')
    assert v['columns'] == ['eval:2025:25MBO', 'attr:겸직'] and not v['shared']  # 기본 열·중복은 빼고
    assert [x['name'] for x in people_columns.list_views('kim')] == ['평가 보기']
    assert people_columns.list_views('park') == []  # 나만 보는 보기
    v2 = people_columns.save_view('평가 보기', ['highlights'], 'kim', '김철수', shared=True)  # 같은 이름 → 덮어씀
    assert v2['id'] == v['id'] and v2['columns'] == ['highlights']
    assert [x['owner_name'] for x in people_columns.list_views('park')] == ['김철수']  # 공유하면 다른 사람도 봄
    with pytest.raises(ValueError, match='다른 사람'):
        people_columns.delete_view(v['id'], 'park')
    with pytest.raises(ValueError):
        people_columns.save_view(' ', ['attr:겸직'], 'kim')
    with pytest.raises(ValueError, match='추가한 열'):
        people_columns.save_view('빈 보기', ['name'], 'kim')
    people_columns.delete_view(v['id'], 'kim')
    assert people_columns.list_views('kim') == []


def test_people_page_view_callbacks(monkeypatch):
    from types import SimpleNamespace
    import app  # noqa: F401
    from pages import people as page
    from services import auth
    monkeypatch.setattr(auth, 'current_user', lambda: {'user_id': 'kim', 'name': '김철수'})
    monkeypatch.setattr(auth, 'current_name', lambda: '김철수')
    monkeypatch.setattr(page, 'ctx', SimpleNamespace(triggered_id='pl-view-save'))
    n, vid, msg, _, color = page.manage_view(1, None, '평가 보기', ['attr:겸직'], True, '', 0)
    assert n == 1 and color == 'success' and vid
    opts = page.view_options(1, 0)
    assert opts[0]['value'] == page.DEFAULT_VIEW and opts[1]['label'] == '평가 보기 (1열 · 공유)'
    monkeypatch.setattr(page, 'ctx', SimpleNamespace(triggered_id='pl-view'))
    assert page.apply_view(vid) == (['attr:겸직'], '평가 보기', True)
    assert page.apply_view(page.DEFAULT_VIEW) == ([], '', False)  # 기본 보기를 고르면 기본 열만
    monkeypatch.setattr(page, 'ctx', SimpleNamespace(triggered_id=None))
    assert page.apply_view(page.DEFAULT_VIEW) == (page.no_update,) * 3  # 처음 열 때는 마지막 열을 그대로
    monkeypatch.setattr(page, 'ctx', SimpleNamespace(triggered_id='pl-view-del'))
    assert page.manage_view(None, 1, '', [], False, vid, 1)[1] == page.DEFAULT_VIEW
    assert page.view_options(2, 0) == [{'label': '기본 보기 (기본 열만)', 'value': page.DEFAULT_VIEW}]


def test_fill_missing_employee_id():
    a, b = _seed()  # 김상무: 사번 있음, 이전무: 사번 없음
    keys = people_columns.DEFAULT
    rows = {p['name']: {'id': p['id'], **r} for p, r in zip(
        people_columns.list_people('', True), people_columns.values(people_columns.list_people('', True), keys))}
    rows['이전무']['source_id'] = '4567'
    rows['김상무']['source_id'] = '11111111'  # 이미 있는 사번은 바꾸지 않는다
    res = people_columns.save_edits(list(rows.values()), keys, '담당자')
    assert res == {'people': 1, 'cells': 1}
    assert store.get_person(b['id'])['source_id'] == '00004567'  # 8자리로 맞춤
    assert store.get_person(a['id'])['source_id'] == '00012345'
    log = [h for h in store.search_history('', person_id=b['id'], include_auto=True) if h['title'] == '임원 정보 수정']
    assert '사번: (없음) → 4567' in log[0]['content']
    c = store.create_person('박상무')
    with pytest.raises(ValueError, match='이미 이전무'):
        store.update_person(c['id'], source_id='00004567')  # 같은 사번이 다른 사람에게 있으면


def test_person_forms_fill_sid(monkeypatch):
    from types import SimpleNamespace
    import app  # noqa: F401
    from pages import people as plist, person as pdetail
    _, b = _seed()
    # 임원 화면 수정 창 — 사번이 없으면 열려 있고, 저장하면 채워진다
    monkeypatch.setattr(pdetail, 'ctx', SimpleNamespace(triggered_id='pe-open', triggered=[{'value': 1}]))
    assert pdetail.show_sid(1, b['id'])[:2] == ('', False)
    monkeypatch.setattr(pdetail, 'ctx', SimpleNamespace(triggered_id='pe-save', triggered=[{'value': 1}]))
    monkeypatch.setattr(pdetail.auth, 'current_name', lambda: '담당자')
    out = pdetail.edit_person(None, None, 1, None, None, b['id'], '이전무', '전무', '경영지원', '', '', '', '77777777', 0)
    assert out[0] is False and store.get_person(b['id'])['source_id'] == '77777777'
    monkeypatch.setattr(pdetail, 'ctx', SimpleNamespace(triggered_id='pe-open', triggered=[{'value': 1}]))
    assert pdetail.show_sid(1, b['id'])[:2] == ('77777777', True)  # 채운 뒤에는 잠김
    # 임원 추가 창 — 사번과 함께
    monkeypatch.setattr(plist, 'ctx', SimpleNamespace(triggered_id='pn-save'))
    out = plist.add_person(None, None, 1, '최상무', '상무', '', '', '', '2468')
    new = [p for p in store.list_people(role='all', include_inactive=True) if p['name'] == '최상무'][0]
    assert new['source_id'] == '00002468'
    # 목록에 사번 없는 사람 수
    store.create_person('사번없음')
    count = plist.render('', True, 0, 0, [])[1]
    assert '사번 없음 1명' in str(count)
