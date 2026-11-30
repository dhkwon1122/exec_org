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
