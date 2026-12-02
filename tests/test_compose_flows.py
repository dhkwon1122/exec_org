"""공통 업무 창의 중단·복원·저장과 다른 창의 초안 보호."""
import copy
from types import SimpleNamespace

import pytest

from services import auth, db, drafts, store, users


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    for name in ('DATABASE_URL', 'USER_DATABASE_URL', 'SSO_HOST'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(db, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    db.configure('sqlite:///' + str(tmp_path / 'compose.db'))
    users.reset()
    users.create_local_user('kim', 'password123', '김담당', role='executive_org')
    monkeypatch.setattr(auth, 'current_user', lambda: {'user_id': 'kim', 'name': '김담당'})
    monkeypatch.setattr(auth, 'current_name', lambda: '김담당')
    import app  # noqa: F401 — 페이지·공통 창 등록
    yield
    users.reset()


def components():
    from components import drafts as draft_ui, task_compose
    return draft_ui, task_compose


def blank():
    return ['', '', '진행중', ['u:kim'], '', None, None, '', None, '']


def trigger(monkeypatch, module, name):
    monkeypatch.setattr(module, 'ctx', SimpleNamespace(triggered=[{'value': 1}], triggered_id=name))


def sync(compose, values, meta=None, opened=True):
    return compose.sync_draft(1, None, None, opened, 'global-task', meta, *values)


def test_close_saves_immediately_then_reload_restores_all_task_fields(monkeypatch):
    draft_ui, compose = components()
    parent = store.create_task('상위 업무')
    trigger(monkeypatch, draft_ui, 'tc-modal')
    meta = sync(compose, blank())[0]
    values = ['보고 초안', '상세 설명', '보류', ['u:kim'], '외부 담당', '2026-12-01',
              '2026-12-10', '인사,운영', parent['id'], '대표이사']
    saved = sync(compose, values, meta, opened=False)
    row = drafts.get('kim', 'global-task')
    assert row['payload'] == dict(zip(('tc-'+field for field in compose.FIELDS), values))
    assert row['token'] == saved[0]['token']
    pending = sync(compose, blank())
    assert pending[0]['paused'] and '저장된 초안' in pending[1]
    assert drafts.get('other', 'global-task') is None
    trigger(monkeypatch, draft_ui, 'tc-draft-load')
    restored = sync(compose, blank(), pending[0])
    assert list(restored[3:]) == values
    assert not restored[0]['paused']


def test_first_save_also_works_before_initial_tick_and_without_title(monkeypatch):
    draft_ui, compose = components()
    trigger(monkeypatch, draft_ui, 'tc-modal')
    values = blank(); values[1] = '제목보다 먼저 적은 설명'
    result = sync(compose, values, opened=False)
    assert result[0]['token'] and drafts.get('kim', 'global-task')['payload']['tc-desc'] == values[1]


def test_reopening_from_another_page_keeps_parent_status_and_report(monkeypatch):
    _, compose = components()
    parent = store.create_task('기존 초안의 상위 업무')
    other = store.create_task('현재 보고 있는 업무')
    values = ['초안', '', '보류', ['u:kim'], '외부 담당', None, '2026-12-10', '', parent['id'], '원장']
    trigger(monkeypatch, compose, {'type': 'task-compose', 'context': 'home'})
    result = compose.act([1], None, None, f"/task/{other['id']}", *values, 0)
    assert result[0] is True
    for index in (2, 4, 5, 6, 8, 10, 16, 17):
        assert result[index] is compose.no_update
    trigger(monkeypatch, compose, 'tc-cancel')
    closed = compose.act([], 1, None, '/', *values, 0)
    assert closed[0] is False and all(value is compose.no_update for value in closed[1:])


def test_success_clears_fields_and_owned_draft_but_validation_preserves_it(monkeypatch):
    draft_ui, compose = components()
    trigger(monkeypatch, draft_ui, 'tc-modal')
    values = ['보고 업무', '내용', '보류', ['u:kim'], '이름 담당', None, '2026-12-10', '보고', None, '대표이사']
    meta = sync(compose, values)[0]
    trigger(monkeypatch, compose, 'tc-save')
    invalid = list(values); invalid[0] = ''
    result = compose.act([], None, 1, '/', *invalid, 0)
    assert result[12] is True and drafts.get('kim', 'global-task')
    assert not store.list_tasks()
    result = compose.act([], None, 2, '/', *values, 0)
    assert result[0] is False and result[15] == 1
    assert result[5] == '' and result[16] == '진행중' and result[17] == ''
    task = store.list_tasks()[0]
    assert task['report_target'] == '대표이사' and task['status'] == '보류'
    assert {'김담당', '이름 담당'} == {row['name'] for row in task['assignees']}
    empty = ['', '', '진행중', [], '', None, None, '', None, '']
    trigger(monkeypatch, draft_ui, 'tc-modal')
    sync(compose, empty, meta, opened=False)
    assert drafts.get('kim', 'global-task') is None
    trigger(monkeypatch, compose, {'type': 'task-compose', 'context': 'home'})
    opened = compose.act([1], None, None, '/', *empty, 1)
    assert opened[5] == '' and opened[16] == '진행중' and opened[17] == ''


def test_other_tab_changes_are_not_overwritten_or_deleted(monkeypatch):
    draft_ui, compose = components()
    trigger(monkeypatch, draft_ui, 'tc-modal')
    values = blank(); values[0] = '첫 창'
    first = copy.deepcopy(sync(compose, values)[0])
    second = copy.deepcopy(first)
    values[0] = '첫 창에서 최신 내용 저장'
    sync(compose, values, first)
    values[0] = '다른 창의 오래된 수정'
    conflict = sync(compose, values, second, opened=False)
    assert conflict[0]['paused'] and '다른 창' in conflict[1]
    assert drafts.get('kim', 'global-task')['payload']['tc-title'] == '첫 창에서 최신 내용 저장'
    empty = blank()
    sync(compose, empty, conflict[0], opened=False)
    assert drafts.get('kim', 'global-task')['payload']['tc-title'] == '첫 창에서 최신 내용 저장'


def test_invalid_report_does_not_create_a_partial_task(monkeypatch):
    _, compose = components()
    trigger(monkeypatch, compose, 'tc-save')
    values = blank(); values[0] = '보고'; values[-1] = '없는 단계'
    result = compose.act([], None, 1, '/', *values, 0)
    assert result[12] is True and not store.list_tasks()
