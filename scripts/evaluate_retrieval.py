"""정답 자료를 지정한 JSON 질문으로 통합 검색을 평가한다. 운영 정확도 목표를 가정하지 않는다.

python scripts/evaluate_retrieval.py questions.json --lexical-only
questions.json: [{"query":"예산 보류", "expected":["r3", "m7"], "scope":"all"}]
expected 는 원본 버전 uid(r 참고자료 / m 첨부 / i 메일 / h 기록) 또는 자료 고유 ID.
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services import retrieval  # noqa: E402


def evaluate(questions, semantic=True):
    results = []
    for question in questions:
        expected = set(question['expected'])
        if not expected:
            raise ValueError('질문마다 정답 자료를 하나 이상 지정하세요.')
        started = time.monotonic()
        found = retrieval.search(question['query'], scope=question.get('scope', 'all'),
                                 as_of=question.get('as_of', ''), semantic=semantic)
        positions = []
        matched = set()
        for rank, row in enumerate(found['items'][:20], 1):
            keys = {row['material']['id']} | {e['version_uid'] for e in row['evidence']}
            if row.get('display_version'):
                keys.add(row['display_version']['uid'])
            if expected & keys:
                positions.append(rank)
                matched |= expected & keys
        results.append({'query': question['query'], 'recall_at_20': len(matched)/len(expected),
                        'hit_at_5': bool(positions and min(positions) <= 5),
                        'reciprocal_rank': 1/min(positions) if positions else 0,
                        'seconds': round(time.monotonic()-started, 3)})
    if not results:
        raise ValueError('평가할 질문이 없습니다.')
    return {'queries': len(results), 'recall_at_20': sum(r['recall_at_20'] for r in results)/len(results),
            'hit_at_5': sum(r['hit_at_5'] for r in results)/len(results),
            'mrr_at_20': sum(r['reciprocal_rank'] for r in results)/len(results), 'results': results}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('questions')
    ap.add_argument('--lexical-only', action='store_true')
    args = ap.parse_args()
    with open(args.questions, encoding='utf-8') as f:
        questions = json.load(f)
    print(json.dumps(evaluate(questions, not args.lexical_only), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
