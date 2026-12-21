"""퇴직·전출(과거) 임원 중 '추적 중지' 상태인 사람을 모두 추적 상태로 돌린다 (한 번만 쓰는 정리 스크립트).

예전에는 'People in SAIT에서 불러오기'의 과거 임원을 추적 중지 상태로 넣었다. 지금은 추적 상태로 넣으므로
(services/people_sync.py), 그 전에 들어온 사람만 이 스크립트로 맞춘다. 화면에서 직접 '추적 중지'한 과거 임원도
함께 바뀌니, 먼저 목록을 보고 반영한다.

    docker compose exec app python scripts/track_former_execs.py           # 대상 목록만 출력 (DB 변경 없음)
    docker compose exec app python scripts/track_former_execs.py --apply   # 추적 상태로 바꾼다

재직 중·직접 등록 임원과 리더는 건드리지 않는다. 다시 멈추려면 임원 화면의 '추적 중지'를 쓴다.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import func, select  # noqa: E402

from services import db  # noqa: E402
from services.db import Person  # noqa: E402


def _targets(s) -> list[Person]:
    return list(s.scalars(select(Person).where(Person.active.is_(False), Person.hr_state == 'former',
                                               func.coalesce(Person.role, '') != 'leader')
                          .order_by(Person.name)))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="추적 중지된 퇴직·전출 임원을 추적 상태로")
    ap.add_argument('--apply', action='store_true', help='추적 상태로 바꾼다 (없으면 목록만)')
    args = ap.parse_args(argv)
    with db.SessionLocal() as s:
        people = _targets(s)
        print(f'추적 중지된 퇴직·전출 임원 {len(people)}명')
        for p in people:
            print('  ' + ' '.join(x for x in (p.name, p.position or '', p.org or '') if x))
        if not people:
            return 0
        if not args.apply:
            print('추적 상태로 바꾸려면 --apply')
            return 0
        for p in people:
            p.active = True
        s.commit()
        print(f'{len(people)}명을 추적 상태로 바꿨습니다.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
