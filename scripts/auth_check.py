"""로그인이 안 될 때 어느 단계에서 막히는지 확인하는 진단 스크립트.

    docker compose exec app python scripts/auth_check.py <아이디> <비밀번호>

앱과 같은 환경(.env 포함)에서 실행해야 의미가 있다. 계정 DB(이 앱 DB 의 app_users) → 계정 → 비밀번호 →
임시 비밀번호 → 역할(임원조직 담당자) → 세션 키 순서로 확인해 각 단계의 결과를 출력한다.
계정은 People in SAIT 와 분리돼 있다 — 그쪽 DB 가 멈춰도 로그인에는 영향이 없다.
로그인 화면은 보안상 사유를 자세히 보여주지 않으므로 실제 원인 추적은 이 스크립트와
`docker compose logs app` 의 [login] 줄로 한다.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select, text  # noqa: E402
from werkzeug.security import check_password_hash  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    user_id, password = argv
    from services import auth, db, users  # noqa: E402  — 여기서 import 해야 .env 가 먼저 읽힌다

    try:
        with db.engine.connect() as conn:
            conn.execute(text('SELECT 1'))
    except Exception as e:  # noqa: BLE001
        print(f'✗ 업무 기록 DB 연결 실패: {e}')
        print('  → docker compose ps 로 exec-db 가 떠 있는지, .env 의 EXEC_DB_PASSWORD·EXEC_ORG_DATABASE_URL 을 확인하세요.')
        return 1
    print(f'✓ 업무 기록 DB 연결 성공 ({db.engine.dialect.name})')

    try:
        engine, table = users._get()
    except users.UserDBError as e:
        print(f'✗ {e}')
        return 1
    print(f'✓ 계정 테이블 확인 — 계정 {users.count()}개')

    with engine.connect() as conn:
        row = conn.execute(select(table).where(table.c.user_id == user_id)).mappings().first()
    if row is None:
        print(f"✗ user_id='{user_id}' 계정이 없습니다 (대소문자·오타 확인). 설정 > 계정에서 만들거나 "
              "python scripts/create_user.py 로 만드세요.")
        return 1
    print(f"✓ 계정 찾음 (이름={row.get('display_name')!r}, 역할={row.get('role')!r})")

    if not check_password_hash(row['password_hash'], password):
        print('✗ 비밀번호가 일치하지 않습니다. → python scripts/create_user.py --reset <아이디> 로 임시 비밀번호를 받을 수 있습니다.')
        return 1
    print('✓ 비밀번호 일치')

    if row.get('must_change_password'):
        print('△ 임시 비밀번호 상태 → 로그인하면 새 비밀번호를 정하는 화면이 먼저 나옵니다.')

    allowed = sorted(auth.allowed_roles())
    if row.get('role') not in allowed:
        print(f"✗ 역할 {row.get('role')!r} 은 접속 허용 역할 {allowed} 에 없습니다.")
        print('  → 설정 > 계정에서 역할을 임원조직 담당자(executive_org)로 바꾸거나, '
              '.env 의 EXEC_ORG_ROLES 에 이 역할을 추가하세요.')
        return 1
    print(f'✓ 역할 허용됨 ({allowed})')

    if os.environ.get('SESSION_SECRET') or os.environ.get('FLASK_SECRET_KEY'):
        print('✓ 세션 키: 환경변수(SESSION_SECRET/FLASK_SECRET_KEY)')
    else:
        from services.db import DATA_DIR
        path = os.path.join(DATA_DIR, '.flask_secret_key')
        ok = os.path.exists(path) and os.access(path, os.R_OK)
        print(('✓' if ok else '✗') + f' 세션 키 파일: {path}' + ('' if ok else ' 없음/읽기 불가 → '
              'sudo scripts/fix_data_ownership.sh 실행 또는 .env 에 SESSION_SECRET 지정'))
        if not ok:
            return 1
    print('✓ 로그인 조건을 모두 만족합니다. 그래도 화면에서 안 되면 브라우저 주소·쿠키 문제 — '
          'docker compose logs app 의 [login] 줄을 확인하세요.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
