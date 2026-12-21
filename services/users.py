"""계정 — 아이디·비밀번호 해시·이름·역할. **업무 기록 DB 안의 app_users 에 따로 둔다.**

예전에는 People in SAIT(Researcher-board)의 app_users 를 함께 읽어서, 그 DB 가 멈추면 이 시스템에
로그인조차 못 했다. 이제 계정은 이 앱 DB 에만 있고 People in SAIT 와 상관없이 로그인한다.

- 처음 옮겨 올 때: 이 앱의 계정이 하나도 없고 People in SAIT DB(DATABASE_URL)가 설정돼 있으면, 첫 로그인 때
  그쪽 계정 중 접속 가능한 역할(EXEC_ORG_ROLES)만 비밀번호 해시째 복사해 온다 (import_from_people).
  그 뒤로는 서로 따로 — 비밀번호를 바꿔도 다른 쪽에 반영되지 않는다. People in SAIT 쪽은 절대 쓰지 않는다.
- 계정 만들기·임시 비밀번호·역할은 설정 > 계정 화면(또는 scripts/create_user.py).

비밀번호 해시는 Researcher-board 와 같은 werkzeug(generate/check_password_hash) — 그래서 복사해 온 계정은
같은 비밀번호로 들어온다.
"""
import os
import secrets
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, MetaData, String, Table, create_engine, func, select, text
from werkzeug.security import check_password_hash, generate_password_hash

from services import db

# 존재하지 않는 아이디로 로그인할 때도 해시 검증 시간을 똑같이 써서, 응답 시간으로
# 아이디 존재 여부를 알아낼 수 없게 한다
_DUMMY_HASH = generate_password_hash('dummy-password-for-timing')
_STATEMENT_TIMEOUT_MS = 8000  # DB 잠금 때문에 화면이 멈추지 않도록 (PostgreSQL)

_local_meta = MetaData()
_local_users = Table(
    'app_users', _local_meta,
    Column('user_id', String, primary_key=True),
    Column('password_hash', String, nullable=False),
    Column('display_name', String, nullable=False),
    Column('role', String, nullable=False, default=''),
    Column('email', String),
    Column('must_change_password', Boolean, nullable=False, default=False),
    Column('is_admin', Boolean, nullable=False, default=False),
    Column('created_at', DateTime(timezone=True), nullable=False, default=datetime.now),
)

_ready = None  # app_users 를 만들어 둔 엔진 (db.configure 로 바뀌면 다시 확인)
MIN_PASSWORD = 8


class UserDBError(RuntimeError):
    """계정 DB 연결/조회 실패."""


def people_db_url() -> str:
    """People in SAIT DB — 임원 정보 동기화(services/people_sync.py)와 처음 계정 옮겨 오기에만 쓴다."""
    return (os.environ.get('PEOPLE_DATABASE_URL') or os.environ.get('DATABASE_URL') or '').strip()


def _get():
    global _ready
    if _ready is not db.engine:
        _local_meta.create_all(db.engine)
        _ready = db.engine
    return db.engine, _local_users


def reset():
    """테스트·설정 변경용: 다음 호출 때 테이블을 다시 확인한다."""
    global _ready
    _ready = None


def _execute(stmt):
    engine, _ = _get()
    try:
        with engine.begin() as conn:
            if engine.dialect.name == 'postgresql':
                conn.execute(text(f'SET LOCAL statement_timeout = {_STATEMENT_TIMEOUT_MS}'))
            return [dict(r._mapping) for r in conn.execute(stmt)]
    except Exception as e:  # noqa: BLE001
        raise UserDBError(f'계정 DB 조회 실패: {type(e).__name__}') from e


def _public(row: dict) -> dict:
    return {
        'user_id': row['user_id'], 'name': row.get('display_name') or row['user_id'],
        'role': row.get('role') or '', 'email': row.get('email') or '',
        'must_change_password': bool(row.get('must_change_password')),
        'is_admin': bool(row.get('is_admin')),
    }


def get_user(user_id: str) -> dict | None:
    _, t = _get()
    rows = _execute(select(t).where(t.c.user_id == user_id))
    return _public(rows[0]) if rows else None


def list_users() -> list[dict]:
    _, t = _get()
    cols = [c for c in (t.c.user_id, t.c.display_name, t.c.role, t.c.email, t.c.must_change_password)]
    return [_public(r) for r in _execute(select(*cols).order_by(t.c.display_name))]


def count() -> int:
    _, t = _get()
    return int(_execute(select(func.count().label('n')).select_from(t))[0]['n'])


def verify(user_id: str, password: str) -> dict | None:
    """아이디·비밀번호가 맞으면 사용자 정보, 아니면 None."""
    user_id = (user_id or '').strip()
    if not user_id or not password:
        return None
    _, t = _get()
    rows = _execute(select(t).where(t.c.user_id == user_id))
    if not rows:
        check_password_hash(_DUMMY_HASH, password)
        return None
    if not check_password_hash(rows[0]['password_hash'], password):
        return None
    return _public(rows[0])


def _check_password(password: str) -> None:
    if len(password or '') < MIN_PASSWORD:
        raise ValueError(f'비밀번호는 {MIN_PASSWORD}자 이상이어야 합니다.')


def create_local_user(user_id: str, password: str, display_name: str, role: str = '', email: str = '',
                      must_change_password: bool = False) -> None:
    _check_password(password)
    user_id = (user_id or '').strip()
    if not user_id:
        raise ValueError('아이디를 적으세요.')
    engine, t = _get()
    if _execute(select(t.c.user_id).where(func.lower(t.c.user_id) == user_id.lower())):
        raise ValueError(f"'{user_id}' 계정이 이미 있습니다.")
    with engine.begin() as conn:
        conn.execute(t.insert().values(user_id=user_id, password_hash=generate_password_hash(password),
                                       display_name=(display_name or '').strip() or user_id, role=role or '',
                                       email=(email or '').strip(), must_change_password=must_change_password,
                                       is_admin=False, created_at=datetime.now()))


def temp_password() -> str:
    """임시 비밀번호 — 헷갈리는 글자(0/O, 1/l) 없이 10자."""
    alphabet = 'abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789'
    return ''.join(secrets.choice(alphabet) for _ in range(10))


def add_user(user_id: str, display_name: str, role: str, email: str = '') -> str:
    """관리 화면에서 계정 만들기 — 임시 비밀번호(첫 로그인 때 바꾸게)를 돌려준다."""
    pw = temp_password()
    create_local_user(user_id, pw, display_name, role=role, email=email, must_change_password=True)
    return pw


def _set(user_id: str, **values) -> None:
    engine, t = _get()
    with engine.begin() as conn:
        r = conn.execute(t.update().where(t.c.user_id == user_id).values(**values))
    if not r.rowcount:
        raise ValueError(f"'{user_id}' 계정이 없습니다.")


def update_user(user_id: str, display_name: str, role: str, email: str = '') -> None:
    _set(user_id, display_name=(display_name or '').strip() or user_id, role=role or '', email=(email or '').strip())


def reset_password(user_id: str) -> str:
    """임시 비밀번호로 바꾼다 — 다음 로그인 때 새 비밀번호를 정하게. → 임시 비밀번호."""
    pw = temp_password()
    _set(user_id, password_hash=generate_password_hash(pw), must_change_password=True)
    return pw


def change_password(user_id: str, current: str, new: str) -> None:
    """본인이 비밀번호 바꾸기 — 지금 비밀번호를 확인한다."""
    if verify(user_id, current) is None:
        raise ValueError('지금 비밀번호가 맞지 않습니다.')
    _check_password(new)
    if new == current:
        raise ValueError('지금과 다른 비밀번호를 정하세요.')
    _set(user_id, password_hash=generate_password_hash(new), must_change_password=False)


def delete_user(user_id: str) -> None:
    engine, t = _get()
    with engine.begin() as conn:
        conn.execute(t.delete().where(t.c.user_id == user_id))


def import_from_people(roles: set[str] | None = None) -> dict:
    """People in SAIT DB 의 계정 중 roles(기본: 접속 가능한 역할)만 비밀번호 해시째 복사 — 이미 있는 아이디는 건너뛴다.
    그쪽 DB 는 읽기만 한다. → {'added': [아이디], 'skipped': 수}."""
    from services import auth
    url = people_db_url()
    if not url:
        raise UserDBError('People in SAIT DB(DATABASE_URL)가 설정되지 않았습니다.')
    roles = roles if roles is not None else auth.allowed_roles()
    connect_args = {'connect_timeout': 5} if url.startswith('postgresql') else {}
    try:
        src = create_engine(url, future=True, connect_args=connect_args)
        try:
            table = Table('app_users', MetaData(), autoload_with=src)
            with src.connect() as conn:
                rows = [dict(r._mapping) for r in conn.execute(select(table).where(table.c.role.in_(sorted(roles))))]
        finally:
            src.dispose()
    except Exception as e:  # noqa: BLE001
        raise UserDBError(f'People in SAIT 계정을 읽지 못했습니다: {type(e).__name__}') from e
    engine, t = _get()
    have = {r['user_id'].lower() for r in _execute(select(t.c.user_id))}
    added = []
    with engine.begin() as conn:
        for r in rows:
            if not r.get('user_id') or r['user_id'].lower() in have:
                continue
            conn.execute(t.insert().values(
                user_id=r['user_id'], password_hash=r['password_hash'], display_name=r.get('display_name') or r['user_id'],
                role=r.get('role') or '', email=r.get('email') or '',
                must_change_password=bool(r.get('must_change_password')), is_admin=bool(r.get('is_admin')),
                created_at=datetime.now()))
            have.add(r['user_id'].lower())
            added.append(r['user_id'])
    return {'added': added, 'skipped': len(rows) - len(added)}


def ensure_accounts() -> None:
    """계정이 하나도 없으면 People in SAIT 에서 한 번 옮겨 온다 (처음 분리할 때). 실패해도 로그인은 계속."""
    try:
        if count() or not people_db_url():
            return
        r = import_from_people()
        print(f"[accounts] People in SAIT 에서 계정 {len(r['added'])}개를 옮겨 왔습니다.", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f'[accounts] People in SAIT 계정 옮겨 오기 실패: {e}', flush=True)


def get_or_create_sso_user(login_id: str, name: str = '') -> dict | None:
    """SSO 로 들어온 로그인 ID 의 사용자. 아이디는 대소문자를 가리지 않고 찾는다(AD 는 대소문자 무시).
    없으면 비밀번호로는 로그인할 수 없는 계정을 만든다. 역할은 SSO_NEW_USER_ROLE
    (기본: 빈 값 → 접속 권한 없음, 설정 > 계정에서 역할을 줘야 들어온다)."""
    login_id = (login_id or '').strip()
    if not login_id:
        return None
    _, t = _get()
    rows = _execute(select(t).where(t.c.user_id == login_id))
    if not rows:
        rows = _execute(select(t).where(func.lower(t.c.user_id) == login_id.lower()))
    if len(rows) == 1:
        return _public(rows[0])
    if rows:
        return None  # 대소문자만 다른 계정이 여럿이면 고르지 않는다
    engine, t = _get()
    role = os.environ.get('SSO_NEW_USER_ROLE', '').strip()
    try:
        with engine.begin() as conn:
            conn.execute(t.insert().values(
                user_id=login_id, password_hash=generate_password_hash(secrets.token_urlsafe(32)),
                display_name=name or login_id, role=role, email='', must_change_password=False, is_admin=False,
                created_at=datetime.now()))
    except Exception as e:  # noqa: BLE001
        raise UserDBError(f'SSO 사용자 생성 실패: {type(e).__name__}') from e
    print(f'[sso] 사용자 생성 user_id={login_id!r} role={role!r}', flush=True)
    return get_user(login_id)
