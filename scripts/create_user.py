"""계정 만들기·임시 비밀번호 발급 (설정 > 계정 화면에 들어갈 수 없을 때 — 첫 계정, 모두 잠겼을 때).

    python scripts/create_user.py <아이디> <이름> [--role executive_org]   # 비밀번호는 입력 프롬프트로
    python scripts/create_user.py --reset <아이디>                          # 임시 비밀번호 발급
    python scripts/create_user.py --import-people                         # People in SAIT 계정 옮겨 오기

Docker: docker compose exec app python scripts/create_user.py ...
기본 역할은 executive_org(임원조직 담당자)로, 이 역할이어야 로그인할 수 있다.
계정은 이 앱 DB 에만 있다 (People in SAIT 와 분리).
"""
import argparse
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services import users  # noqa: E402


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument('user_id', nargs='?')
    p.add_argument('name', nargs='?')
    p.add_argument('--role', default='executive_org')
    p.add_argument('--reset', action='store_true', help='임시 비밀번호 발급 (다음 로그인 때 바꾸게)')
    p.add_argument('--import-people', action='store_true', help='People in SAIT 의 접속 가능 계정을 옮겨 온다')
    a = p.parse_args(argv)
    if a.import_people:
        r = users.import_from_people()
        print(f"옮겨 온 계정 {len(r['added'])}개 ({', '.join(r['added']) or '없음'}), 이미 있어 건너뜀 {r['skipped']}개.")
        return
    if not a.user_id:
        p.error('아이디를 적으세요.')
    if a.reset:
        print(f'{a.user_id} 임시 비밀번호: {users.reset_password(a.user_id)}  (로그인하면 새 비밀번호를 정합니다)')
        return
    if not a.name:
        p.error('이름을 적으세요.')
    pw = getpass.getpass('비밀번호(8자 이상): ')
    if pw != getpass.getpass('비밀번호 확인: '):
        sys.exit('비밀번호가 서로 다릅니다.')
    users.create_local_user(a.user_id, pw, a.name, role=a.role)
    print(f'{a.user_id} 계정을 만들었습니다 (역할: {a.role}).')


if __name__ == '__main__':
    main()
