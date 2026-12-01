"""이미 받은 메일의 원문을 메일 서버(POP3)에서 다시 받아 본문을 새로 읽는다 — 표 읽기 같은 본문 변환이 나아진 뒤
예전 메일에도 적용할 때. 서버에 남아 있는 메일만 다시 읽을 수 있다 (MAIL_DELETE_FROM_SERVER=1 로 지웠으면 못 읽음).

    docker compose exec app python scripts/reread_mails.py --days 30          # 바뀔 수만 세기
    docker compose exec app python scripts/reread_mails.py --days 30 --apply  # 본문 바꾸기

분석 결과(추천)는 그대로 둔다. 바뀐 본문으로 부재·일정을 다시 뽑으려면 받은 메일 화면의 'AI 에게 맡기기'에서 다시 분석한다.
"""
import argparse
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services import mailbox  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--days', type=int, default=30, help='최근 며칠의 메일 (메일 날짜 기준, 0 이면 전부)')
    ap.add_argument('--apply', action='store_true', help='실제로 본문을 바꾼다 (없으면 셈만)')
    a = ap.parse_args(argv)
    if not mailbox.is_configured():
        print('✗ POP3 가 설정되지 않았습니다 — .env 의 MAIL_POP3_HOST, MAIL_POP3_USER, MAIL_POP3_PASSWORD')
        return 1
    since = (date.today() - timedelta(days=a.days)).isoformat() if a.days > 0 else ''
    r = mailbox.reread(since=since, dry_run=not a.apply)
    print(f"확인 {r['checked']}통 — 본문이 {'바뀐' if a.apply else '바뀔'} 메일 {r['updated']}통, 그대로 {r['same']}통, "
          f"서버에 원문 없음 {r['missing']}통")
    if r['updated'] and not a.apply:
        print('  --apply 를 붙이면 본문을 바꿉니다.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
