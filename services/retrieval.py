"""문서·메일·링크·기록의 공통 후보 검색, 구간별 근거, 선택적 교차 인코더 재정렬."""
import hashlib
import math
import os
import re
from datetime import date, timedelta

import numpy as np
import requests
from sqlalchemy import case, or_, select

from services import db, embed, glossary, materials, store
from services.db import Embedding, EmbeddingPassage, HistoryEntry, InboundMail, MailAttachment, Reference

MODELS = {'mail': MailAttachment, 'ref': Reference, 'inbox': InboundMail, 'history': HistoryEntry}
FIELDS = {'mail': ('filename', 'summary', 'tags', 'text'), 'ref': ('title', 'file_name', 'note', 'text', 'content', 'summary'),
          'inbox': ('subject', 'sender', 'body'), 'history': ('title', 'summary', 'keywords', 'content')}
STOP = {'왜', '이유', '무엇', '어떻게', '알려줘', '알려주세요', '찾아줘', '찾아주세요', '관련', '내용', '자료', '문서', '있나', '있나요'}


def plan(query, date_from='', date_to='', today=None):
    today = today or date.today()
    text = (query or '').strip()[:1000]
    inferred = []
    if not date_from and not date_to:
        if '지난달' in text:
            last = today.replace(day=1) - timedelta(days=1)
            date_from, date_to = last.replace(day=1).isoformat(), last.isoformat()
            inferred = ['지난달']
        elif '올해' in text:
            date_from, date_to = today.replace(month=1, day=1).isoformat(), today.isoformat()
            inferred = ['올해']
        else:
            match = re.search(r'최근\s*(\d{1,3})\s*일', text)
            if match:
                days = max(1, int(match[1]))
                date_from, date_to = (today - timedelta(days=days - 1)).isoformat(), today.isoformat()
                inferred = [match[0]]
    for period in inferred:
        text = text.replace(period, '')
    terms = []
    for term in store.search_terms(text):
        term = term.strip('?!.,？')
        if len(term) >= 4:
            term = re.sub(r'(에서|으로|은|는|을|를|이|가|의|에|로)$', '', term)
            term = re.sub(r'(됐\S*|되었\S*|했\S*)$', '', term)
        if len(term) >= 3:
            term = re.sub(r'(된|됐\S*|되었\S*)$', '', term)
        if term and term not in STOP:
            terms.append(term)
    for value in (date_from, date_to):
        if value:
            date.fromisoformat(value)
    if date_from and date_to and date_from > date_to:
        raise ValueError('검색 시작일은 종료일보다 늦을 수 없습니다.')
    return {'query': (query or '').strip()[:1000], 'terms': terms[:12], 'date_from': date_from,
            'date_to': date_to, 'inferred': inferred}


def _groups(terms):
    return [[w.casefold() for w in glossary.expand(term)] for term in terms]


def _matches(text, groups):
    text = text.casefold()
    return all(any(w in text for w in group) for group in groups)


def _evidence(material, version, raw, start=0, length=1800):
    start = max(0, start)
    text = raw[start:start + length]
    boundary = re.search(r'(?im)^\s*(?:-{2,}\s*(?:Original Message|Forwarded Message|원본\s*메시지)|On .+wrote:|Begin forwarded message|보낸\s*사람\s*[:：])', raw) if version['kind'] == 'inbox' else None
    return {'material_id': material['id'], 'version_uid': version['uid'], 'kind': version['kind'],
            'item_id': version['item_id'], 'title': material['title'], 'version': version['version'],
            'date': version['content_date'], 'basis': version['basis'], 'text': text,
            'offset': start, 'location': materials.location(raw, start),
            'context': embed.passage_context(raw, start, version['kind'])[:500],
            'quoted': bool(boundary and start + length > boundary.start()),
            'hash': hashlib.sha256(raw.encode()).hexdigest(),
            'href': version['href'] or material['href'], 'page_href': material['href'] + '&version=' + version['uid']}


def _snippets(material, version, raw, groups):
    if not raw:
        return []
    ranked = []
    for offset, text in embed.passages(raw):
        low = text.casefold()
        score = sum(any(w in low for w in group) for group in groups)
        ranked.append((score, offset))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return [_evidence(material, version, raw, offset) for _, offset in ranked[:3]]


def _allowed(rows, as_of='', history=False, date_from='', date_to='', kind='', person_id=None):
    allowed = {}
    for material in rows:
        if kind and material['kind'] != kind:
            continue
        if person_id and int(person_id) not in material['person_ids']:
            continue
        versions = materials.versions(material, as_of)
        versions = [v for v in versions if (not (date_from or date_to) or v['content_date'])
                    and (not date_from or v['content_date'] >= date_from)
                    and (not date_to or v['content_date'] <= date_to)]
        if not history:
            versions = [max(versions, key=lambda v: (v['version'], v['content_date'], v['item_id']))] if versions else []
        for v in versions:
            if date_from and v['content_date'] < date_from or date_to and v['content_date'] > date_to:
                continue
            if person_id and int(person_id) not in v['person_ids']:
                continue
            allowed[v['kind'], v['item_id']] = (material, v)
    return allowed


def _lexical(allowed, groups, limit=120):
    hits = {}
    with db.SessionLocal() as s:
        for kind, model in MODELS.items():
            ids = [item_id for (k, item_id) in allowed if k == kind]
            if not ids:
                continue
            columns = [getattr(model, f) for f in FIELDS[kind]]
            conditions = [or_(*(c.ilike(store.search_pattern(w), escape='\\') for c in columns for w in group))
                          for group in groups]
            title = columns[0]
            rank = sum(case((or_(*(title.ilike(store.search_pattern(w), escape='\\') for w in group)), 8), else_=0)
                       for group in groups)
            query = select(model.id).where(model.id.in_(ids), *conditions).order_by(rank.desc(), model.id.desc()).limit(limit)
            for item_id in s.scalars(query):
                material, v = allowed[kind, item_id]
                raw = materials.raw_text(v)
                name = material['title'].casefold()
                score = sum(8 if any(w in name for w in g) else 3 for g in groups)
                hit = hits.setdefault(material['id'], {'material': material, 'lexical': 0, 'evidence': []})
                hit['lexical'] = max(hit['lexical'], score)
                hit['evidence'] += _snippets(material, v, raw, groups)
    # 업무/문서 요약은 약한 보조 신호로만 사용한다.
    for material, v in allowed.values():
        meta = ' '.join([material['title'], v['summary'], *(t['title'] for t in material['tasks'])])
        if _matches(meta, groups) and material['id'] not in hits:
            raw = materials.raw_text(v)
            hits[material['id']] = {'material': material, 'lexical': 1, 'evidence': _snippets(material, v, raw, groups)}
    return sorted(hits.values(), key=lambda h: (h['lexical'], h['material']['date'], h['material']['id']), reverse=True)[:limit]


def _semantic(query, allowed, limit=100):
    if not embed.is_configured():
        return []
    vector = embed._query_vector(query)
    found = {}
    with db.SessionLocal() as s:
        for kind in MODELS:
            ids, matrix, passage_ids = embed._load(s, kind)
            candidates = [item for k, item in allowed if k == kind]
            if not len(ids) or matrix.shape[1] != len(vector) or not candidates:
                continue
            indices = np.flatnonzero(np.isin(ids, candidates))
            scores = matrix[indices] @ vector
            chosen, per_source = [], {}
            for pos in np.argsort(-scores, kind='stable'):
                index, score = indices[pos], float(scores[pos])
                if score < embed.min_score():
                    break
                item_id = int(ids[index])
                if per_source.get(item_id, 0) >= 3 or not passage_ids[index]:
                    continue
                chosen.append((item_id, int(passage_ids[index]), score))
                per_source[item_id] = per_source.get(item_id, 0) + 1
                if len(chosen) >= limit:
                    break
            parts = {p.id: (p, parent.text_hash) for p, parent in s.execute(select(EmbeddingPassage, Embedding).join(
                Embedding, Embedding.id == EmbeddingPassage.embedding_id).where(
                EmbeddingPassage.id.in_([c[1] for c in chosen] or [0])))}
            texts = dict(embed._sources(s, kind, list(per_source)))
            raw_cache = {}
            for item_id, part_id, score in chosen:
                if part_id not in parts:
                    continue
                part, saved_hash = parts[part_id]
                if item_id not in texts or embed._hash(texts[item_id]) != saved_hash:
                    continue  # 수정 후 아직 갱신되지 않은 벡터의 예전 문장을 근거로 쓰지 않는다
                material, v = allowed[kind, item_id]
                if item_id not in raw_cache:
                    raw_cache[item_id] = materials.raw_text(v)
                raw = raw_cache[item_id]
                # 임베딩에는 제목/요약 접두부가 있다. 근거는 그 접두부가 아닌 현재 원문에서만 만든다.
                offset = raw.find(part.content)
                if offset < 0:
                    tail = part.content.split('\n')[-1]
                    offset = raw.find(tail) if len(tail) >= 15 else -1
                if offset < 0:
                    full_offset = texts[item_id].find(raw)
                    offset = max(0, part.start_offset - max(0, full_offset))
                hit = found.setdefault(material['id'], {'material': material, 'semantic': score, 'evidence': []})
                hit['semantic'] = max(hit['semantic'], score)
                if raw:
                    hit['evidence'].append({**_evidence(material, v, raw, offset), 'semantic_score': score})
    return sorted(found.values(), key=lambda h: -h['semantic'])


def _rerank_int(name, default, low, high):
    try:
        return max(low, min(high, int(os.environ.get(name, default))))
    except (ValueError, TypeError):
        return default


def _rerank(query, items):
    url = os.environ.get('RERANK_API_URL', '').strip()
    if not url or not items:
        return items, ''
    headers = {'Content-Type': 'application/json'}
    key = os.environ.get('RERANK_API_KEY', '').strip()
    if key:
        headers['Authorization'] = 'Bearer ' + key
    # CPU에서도 요청량을 제한하고, 재평가하지 않은 나머지 후보는 RRF 순서로 유지한다.
    candidates = items[:_rerank_int('RERANK_CANDIDATES', 20, 1, 60)]
    chars = _rerank_int('RERANK_DOCUMENT_CHARS', 1800, 256, 5000)
    documents = [(h['material']['title'] + '\n' + '\n'.join(e['text'][:1500] for e in h['evidence'][:3]))[:chars]
                 for h in candidates]
    try:
        response = requests.post(url, json={'model': os.environ.get('RERANK_MODEL', 'bge-reranker-v2-m3'),
            'query': query, 'documents': documents, 'top_n': len(documents)}, headers=headers, timeout=(5, 25))
        response.raise_for_status()
        data = response.json()
        results = data.get('results', []) if isinstance(data, dict) else data
        ranked, used = [], set()
        for result in results:
            index, score = result['index'], float(result.get('relevance_score', result.get('score')))
            if type(index) is not int or index < 0 or index >= len(candidates) or index in used or not math.isfinite(score):
                raise ValueError('invalid rank')
            used.add(index)
            ranked.append({**items[index], 'rerank_score': score})
        if not ranked:
            raise ValueError('empty rank')
        ranked.sort(key=lambda row: -row['rerank_score'])
        return ranked + [row for i, row in enumerate(items) if i not in used], ''
    except (requests.RequestException, ValueError, TypeError, KeyError, IndexError):
        return items, '관련도 재검토를 이용할 수 없어 기본 순서로 표시합니다.'


def search(query='', scope='all', as_of='', include_history=False, date_from='', date_to='', kind='',
           person_id=None, semantic=True, rerank=True, limit=60, material_ids=None):
    parsed = plan(query, date_from, date_to)
    all_rows = materials.inventory()
    scoped = materials.scope_rows(all_rows, scope)
    if material_ids is not None:
        scoped = [m for m in scoped if m['id'] in set(material_ids)]
    allowed = _allowed(scoped, as_of, include_history, parsed['date_from'], parsed['date_to'], kind, person_id)
    notices = []
    if not query.strip():
        selected = {m['id']: m for m, _ in allowed.values()}
        display = {}
        for material, version in allowed.values():
            if material['id'] not in display or version['version'] >= display[material['id']]['version']:
                display[material['id']] = version
        return {'items': [{'material': m, 'evidence': [], 'reasons': [], 'display_version': display[m['id']]}
                          for m in scoped if m['id'] in selected][:limit],
                'total': len(selected), 'plan': parsed, 'notices': [], 'inventory': all_rows}
    if not parsed['terms']:
        return {'items': [], 'total': 0, 'plan': parsed, 'notices': ['찾을 주제를 함께 입력하세요.'], 'inventory': all_rows}
    lexical = _lexical(allowed, _groups(parsed['terms']))
    similar = []
    if semantic:
        try:
            similar = _semantic(query, allowed)
        except embed.EmbedError:
            notices.append('의미 검색을 이용할 수 없어 키워드 결과를 표시합니다.')
    merged = {}
    for results, reason in ((lexical, '키워드 일치'), (similar, '의미가 가까움')):
        for rank, hit in enumerate(results, 1):
            ident = hit['material']['id']
            row = merged.setdefault(ident, {'material': hit['material'], 'score': 0, 'evidence': [], 'reasons': []})
            row['score'] += 1 / (20 + rank)
            row['evidence'] += hit['evidence']
            row['reasons'].append(reason)
    items = sorted(merged.values(), key=lambda h: -h['score'])[:60]
    for item in items:
        evidence = {}
        for e in item['evidence']:
            key = (e['version_uid'], e['offset'])
            if key not in evidence or e.get('semantic_score', 0) > evidence[key].get('semantic_score', 0):
                evidence[key] = e
        term_groups = _groups(parsed['terms'])
        item['evidence'] = sorted(evidence.values(), key=lambda e: (
            sum(any(w in e['text'].casefold() for w in g) for g in term_groups), e.get('semantic_score', 0)), reverse=True)[:6]
    if rerank:
        items, notice = _rerank(query, items)
        if notice:
            notices.append(notice)
    return {'items': items[:limit], 'total': len(merged), 'plan': parsed, 'notices': notices, 'inventory': all_rows}
