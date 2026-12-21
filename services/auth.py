"""로그인 세션과 접근 권한.

민감한 업무 기록이 있으므로 계정(이 앱 DB 의 app_users — services/users.py)의 역할(role)이
**임원조직 담당자(executive_org)** 인 계정만 들어올 수 있다. 허용할 역할은 EXEC_ORG_ROLES 환경변수(쉼표
구분)로 바꿀 수 있다.

역할은 매 요청마다 계정 DB 에서 다시 확인하므로, 설정 > 계정에서 역할을 바꾸면
이미 로그인해 있던 사람도 다음 클릭부터 바로 막힌다. 계정은 People in SAIT 와 분리돼 있어서
그쪽 DB 가 멈춰도 로그인·사용에는 영향이 없다.

임시 비밀번호 계정은 비밀번호가 맞으면 로그인 세션 대신 '비밀번호 바꾸기 대기'(PW_CHANGE)만 남기고,
새 비밀번호를 정해야(finish_password_change) 세션을 만든다.

로그인 방법은 두 가지이고 세션은 똑같이 만든다(start_session): 아이디·비밀번호(login) 와
AD SSO(sso_login — services/sso.py 가 ADFS id_token 을 검증한 뒤 호출).
"""
import os
import time

import flask

from services import users

# ── 로그인 시도 제한 (워커 프로세스별 메모리) ──
_FAIL_LIMIT, _FAIL_WINDOW, _LOCK_SECONDS = 5, 600, 600
_failures: dict[str, list[float]] = {}
PW_CHANGE = 'pw_change'  # 세션 키 — 비밀번호는 맞았고 새 비밀번호를 정해야 하는 아이디


def allowed_roles() -> set[str]:
    return {r.strip() for r in os.environ.get('EXEC_ORG_ROLES', 'executive_org').split(',') if r.strip()}


def is_allowed(user: dict | None) -> bool:
    return bool(user) and user['role'] in allowed_roles()


def list_members() -> list[dict]:
    """접속 가능한 사용자(허용 역할) 목록 — 할 일 담당자 선택 등에 쓴다."""
    try:
        return [u for u in users.list_users() if is_allowed(u)]
    except users.UserDBError:
        return []


# ── 로그인 ──

def _locked(key: str) -> bool:
    now = time.time()
    recent = [t for t in _failures.get(key, []) if now - t < max(_FAIL_WINDOW, _LOCK_SECONDS)]
    _failures[key] = recent
    return len(recent) >= _FAIL_LIMIT and now - recent[-1] < _LOCK_SECONDS


def login(user_id: str, password: str, client: str = '') -> tuple[dict | None, str]:
    """성공하면 (사용자, ''), 실패하면 (None, 사유 코드). 세션에 저장까지 한다.
    사유 코드: invalid / locked / must_change_password / role / userdb (app.py 의 _LOGIN_ERRORS)"""
    user_id = (user_id or '').strip()
    key = f'{client}|{user_id.lower()}'
    if _locked(key):
        return None, 'locked'
    users.ensure_accounts()  # 처음 분리할 때만 — People in SAIT 계정을 옮겨 온다
    try:
        user = users.verify(user_id, password)
    except users.UserDBError as e:
        print(f'[login] 계정 DB 오류: {e}', flush=True)
        return None, 'userdb'
    if user is None:
        _failures.setdefault(key, []).append(time.time())
        return None, 'invalid'
    _failures.pop(key, None)
    if not is_allowed(user):
        print(f"[login] 역할 불일치 user_id={user_id!r} role={user['role']!r} 허용={sorted(allowed_roles())}",
              flush=True)
        return None, 'role'
    if user['must_change_password']:
        flask.session.clear()
        flask.session[PW_CHANGE] = user['user_id']
        return None, 'must_change_password'
    start_session(user)
    return user, ''


def password_change_user() -> str:
    """비밀번호를 바꿀 사람 — 로그인한 사람, 또는 임시 비밀번호로 막 로그인한 사람. 없으면 ''."""
    if not flask.has_request_context():
        return ''
    u = current_user()
    return u['user_id'] if u else (flask.session.get(PW_CHANGE) or '')


def finish_password_change(current: str, new: str) -> None:
    """비밀번호 바꾸기 — 임시 비밀번호로 들어온 사람이면 그 뒤 로그인 세션을 만든다. 틀리면 ValueError."""
    uid = password_change_user()
    if not uid:
        raise ValueError('다시 로그인하세요.')
    users.change_password(uid, current, new)
    if flask.session.get(PW_CHANGE):
        user = users.get_user(uid)
        if not is_allowed(user):
            raise ValueError('임원조직 담당자만 사용할 수 있는 시스템입니다.')
        start_session(user)


def start_session(user: dict, **extra) -> None:
    """로그인 세션 만들기 — 비밀번호 로그인과 SSO 로그인이 같이 쓴다."""
    flask.session.clear()
    flask.session.permanent = True
    flask.session['user'] = {'user_id': user['user_id'], 'name': user['name'], **extra}


def sso_login(identity: dict) -> tuple[dict | None, str]:
    """검증된 SSO 신원(services/sso.extract_identity)으로 로그인. 반환은 login() 과 같다.
    사유 코드: sso_unknown / role / userdb"""
    login_id = identity['login_id']
    users.ensure_accounts()
    try:
        user = users.get_or_create_sso_user(login_id, identity.get('name', ''))
    except users.UserDBError as e:
        print(f'[sso] 계정 DB 오류: {e}', flush=True)
        return None, 'userdb'
    if user is None:
        print(f'[sso] 계정 없음 login_id={login_id!r}', flush=True)
        return None, 'sso_unknown'
    if not is_allowed(user):
        print(f"[sso] 역할 불일치 user_id={user['user_id']!r} role={user['role']!r} 허용={sorted(allowed_roles())}",
              flush=True)
        return None, 'role'
    start_session(user, dept=identity.get('dept', ''), via='sso')
    return user, ''


def logout() -> None:
    flask.session.clear()


def current_user() -> dict | None:
    """로그인했고 지금도 허용 역할인 사용자. 요청 안에서만 호출."""
    if not flask.has_request_context():
        return None
    u = flask.session.get('user')
    if not u:
        return None
    if 'db_user' not in flask.g:  # 요청당 한 번만 사용자 DB 조회
        try:
            flask.g.db_user = users.get_user(u['user_id'])
        except users.UserDBError:
            flask.g.db_user = None
    if not is_allowed(flask.g.db_user):
        return None
    return {**u, 'name': flask.g.db_user['name']}


def current_name() -> str:
    u = current_user()
    return u['name'] if u else ''
