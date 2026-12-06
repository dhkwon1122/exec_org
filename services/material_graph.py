"""선택 자료 주변의 등록된 관계와 내용 유사 후보를 서로 다른 선으로 표시한다."""
from services import materials, retrieval


def neighborhood(ident, rows=None, infer=False):
    rows = materials.inventory() if rows is None else rows
    selected = materials.visible(ident, rows)
    if not selected:
        return {'nodes': [], 'edges': []}
    nodes = {selected['id']: {'id': selected['id'], 'title': selected['title'], 'type': 'material', 'center': True}}
    edges = []
    for task in selected['tasks'][:2]:
        key = f"task:{task['id']}"
        nodes[key] = {'id': key, 'title': task['title'], 'type': 'task', 'task_id': task['id']}
        edges.append({'source': selected['id'], 'target': key, 'label': '연결 업무', 'inferred': False})
    direct_sources = set()
    for v in selected['versions']:
        if v.get('mail_id'):
            direct_sources.add(('inbox', str(v['mail_id']), '첨부된 메일'))
        if v.get('history_id'):
            direct_sources.add(('history', str(v['history_id']), '첨부된 기록'))
    memberships = materials.membership_map()
    groups = {cid for (cid, mid), item in memberships.items() if mid == selected['id'] and item['state'] == 'accepted'}
    candidates = []
    for other in rows:
        if other['id'] == selected['id']:
            continue
        direct = next((label for kind, key, label in direct_sources if other['kind'] == kind and other['key'] == key), '')
        if direct:
            score, reason = 4, direct
        elif set(selected['task_ids']) & set(other['task_ids']):
            score, reason = 3, '같은 업무'
        elif set(selected['person_ids']) & set(other['person_ids']):
            score, reason = 2, '같은 대상'
        elif any(memberships.get((cid, other['id']), {}).get('state') == 'accepted' for cid in groups):
            score, reason = 1, '같은 자료 모음'
        else:
            continue
        candidates.append((score, other['date'], other, reason))
    for _, _, other, reason in sorted(candidates, key=lambda c: (c[0], c[1]), reverse=True)[:4]:
        nodes[other['id']] = {'id': other['id'], 'title': other['title'], 'type': 'material'}
        edges.append({'source': selected['id'], 'target': other['id'], 'label': reason, 'inferred': False})
    if infer:
        result = retrieval.search(selected['title'], limit=10)
        for item in result['items']:
            other = item['material']
            if other['id'] not in nodes:
                nodes[other['id']] = {'id': other['id'], 'title': other['title'], 'type': 'material'}
                edges.append({'source': selected['id'], 'target': other['id'], 'label': '내용 유사 · 추정', 'inferred': True})
                if sum(e['inferred'] for e in edges) >= 2:
                    break
    return {'nodes': list(nodes.values()), 'edges': edges}
