"""의미 검색 색인을 한꺼번에 만든다 — 처음 켤 때나 모델을 바꾼 뒤. 앱의 백그라운드 색인과 같은 일을 쉬지 않고 한다.

    docker compose exec app python scripts/build_embeddings.py            # 빠진 것·바뀐 것 모두
    docker compose exec app python scripts/build_embeddings.py --status   # 종류별 현황
    docker compose exec app python scripts/build_embeddings.py --kinds inbox mail ref --batch-size 8
    docker compose exec app python scripts/build_embeddings.py --force    # 현재 모델로 전부 다시

.env 의 EMBED_BASE_URL(·EMBED_API_KEY)이 있어야 한다.
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import func, select  # noqa: E402
from services import db, doc_summary, embed  # noqa: E402
from services.db import MailAttachment, Reference  # noqa: E402


def prepare_files(kinds) -> dict:
    """아직 읽지 않은 저장 파일을 AI 호출 없이 읽는다. 실패한 파일은 이유를 DB 에 남긴다."""
    counts = {'read': 0, 'without_text': 0}
    for kind, model, reader in (('mail', MailAttachment, doc_summary.read_text),
                                ('ref', Reference, doc_summary.read_ref_text)):
        if kind not in kinds:
            continue
        cursor = 0
        while True:
            with db.SessionLocal() as s:
                q = select(model.id).where(model.id > cursor, model.text_at.is_(None),
                                           func.coalesce(model.text, '') == '')
                if kind == 'ref':
                    q = q.where(Reference.kind == 'file')
                ids = list(s.scalars(q.order_by(model.id).limit(100)))
            if not ids:
                break
            for item_id in ids:
                result = reader(item_id)
                counts['read'] += 1
                counts['without_text'] += not bool(result['text'])
            cursor = ids[-1]
            print(f"본문 추출 {counts['read']}개 (본문 없음 {counts['without_text']}개)", flush=True)
    return counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--status', action='store_true', help='색인 현황만 출력')
    ap.add_argument('--json', action='store_true', help='현황을 JSON 으로 출력 (--status 와 함께)')
    ap.add_argument('--force', action='store_true', help='기존 벡터를 유지하면서 선택한 종류를 전부 다시 색인')
    ap.add_argument('--skip-files', action='store_true', help='저장 파일 본문 추출을 건너뛰고 DB 에 있는 글만 색인')
    ap.add_argument('--kinds', nargs='+', choices=embed.KINDS, default=list(embed.KINDS), help='색인할 원본 종류')
    ap.add_argument('--batch-size', type=int, default=8, help='한 번에 처리할 원본 수 (1~32, 기본 8)')
    args = ap.parse_args(argv)
    if not 1 <= args.batch_size <= embed.MAX_ITEMS:
        ap.error('--batch-size 는 1~32 이어야 합니다.')
    if args.status:
        print(json.dumps({'configured': embed.is_configured(), 'model': embed.model_name(),
                          **embed.coverage()}, ensure_ascii=False, indent=None if args.json else 2))
        return 0
    st = embed.status()
    print(f"색인 {st['indexed']} / {st['total']}")
    if not embed.is_configured():
        print('EMBED_BASE_URL 이 없습니다 (.env).')
        return 1
    if not args.skip_files:
        prepare_files(args.kinds)
    print(f'바뀐 글 {embed.scan()}개')
    if args.force:
        with db.SessionLocal() as s:
            for kind in args.kinds:
                embed._stale[kind].update(i for i, _ in embed._sources(s, kind))
    done, t0 = 0, time.time()
    try:
        while True:
            n = embed.index_pending(limit=args.batch_size, kinds=args.kinds)
            if not n:
                break
            done += n
            print(f'  {done}개 ({time.time() - t0:.0f}초)', flush=True)
    except embed.EmbedError as e:
        print(f'실패: {e}')
        return 1
    st = embed.status()
    print(f"끝 — 새로 만든 것 {done}개, 색인 {st['indexed']} / {st['total']}")
    coverage = embed.coverage()
    print(json.dumps(coverage, ensure_ascii=False, indent=2))
    if any(coverage[kind]['pending'] for kind in args.kinds):
        print('일부 원본이 변경되어 색인이 남아 있습니다. 같은 명령을 다시 실행하면 이어서 처리합니다.')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
