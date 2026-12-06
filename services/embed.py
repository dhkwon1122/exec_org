"""의미 검색 — 이력·받은 메일(본문)·메일 첨부 문서·참고자료를 임베딩(벡터)으로 바꿔 두고, 검색어와 뜻이 가까운 것을 찾는다.
글자가 똑같지 않아도("인사 발령" → "보직 변경 통보") 찾을 수 있게 키워드 검색을 보완한다.

임베딩 서버는 Researcher-board(People in SAIT)의 BGE-M3 서버(bge-embed, services/bge_server.py)를 같이 쓴다.
  POST {EMBED_BASE_URL}/api/embed  {"model": "bge-m3", "input": ["…", …]} → {"data": [{"index": 0, "embedding": […]}, …]}

환경변수
  EMBED_BASE_URL   예: http://bge-embed:7138 — 비우면 의미 검색 꺼짐 (키워드 검색은 그대로)
  EMBED_MODEL      기본 bge-m3
  EMBED_API_KEY    bge-embed 서버의 EMBED_API_KEY 와 같은 값 (Bearer)
  EMBED_TIMEOUT    초, 기본 120
  EMBED_MIN_SCORE  이 유사도(코사인, 0~1)보다 낮으면 결과에서 뺀다. 기본 0.45

embeddings 표에 원본의 종류·id·모델·전체 글의 sha256 을, embedding_passages 표에 겹치는 본문 구간과
벡터를 저장한다. 기존 한 벡터 색인도 검색하면서 구간 색인으로 갱신한다. 백그라운드는 빠진 것을 채우고
10분마다 바뀐 것을 찾는다. 긴 원문의 변경도 전체 해시로 감지한다.
"""
import fcntl
import hashlib
import logging
import os
import re
import threading
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timedelta

import numpy as np
import requests
from sqlalchemy import delete, func, or_, select

from services import db
from services.db import Embedding, EmbeddingPassage, HistoryEntry, HistoryPerson, InboundMail, MailAttachment, Reference, Task

log = logging.getLogger(__name__)

KINDS = ('history', 'mail', 'ref', 'inbox')  # inbox = 받은 메일 본문 (mail 은 메일 첨부 문서)
MAX_CHARS = 3000          # 임베딩 API 입력 하나의 한도 (원문은 passages() 로 모두 나눈다)
PASSAGE_CHARS = 1800      # 원문을 모두 읽되 문단 경계를 우선하고 인접 구간을 겹친다
PASSAGE_OVERLAP = 200
INDEX_VERSION = 'passages-v2-context'
MAX_ITEMS = 32            # 한 번에 보내는 개수
MAX_TOTAL_CHARS = 60000   # 한 번에 보내는 글자 (bge-embed 서버 한도 65536 안쪽)
SCAN_SECONDS = 600        # 바뀐 글 찾기 간격
AUTO_TYPES = ('상태변경', '연결', '자료', '할일')  # store.AUTO_ENTRY_TYPES — 시스템이 남긴 기록은 색인하지 않는다


class EmbedError(RuntimeError):
    """임베딩 서버 미설정·연결 실패·응답 오류. 메시지는 화면에 그대로 보여 준다."""


def _cfg() -> tuple[str, str, str, float]:
    return (os.environ.get('EMBED_BASE_URL', '').strip().rstrip('/'),
            os.environ.get('EMBED_MODEL', '').strip() or 'bge-m3',
            os.environ.get('EMBED_API_KEY', '').strip(),
            float(os.environ.get('EMBED_TIMEOUT', '') or 120))


def is_configured() -> bool:
    return bool(_cfg()[0])


def model_name() -> str:
    return _cfg()[1]


def min_score() -> float:
    try:
        return float(os.environ.get('EMBED_MIN_SCORE', '') or 0.45)
    except ValueError:
        return 0.45


def _chunks(texts: list[str]) -> list[list[str]]:
    out, cur, size = [], [], 0
    for t in texts:
        if cur and (len(cur) >= MAX_ITEMS or size + len(t) > MAX_TOTAL_CHARS):
            out.append(cur)
            cur, size = [], 0
        cur.append(t)
        size += len(t)
    if cur:
        out.append(cur)
    return out


def embed(texts: list[str]) -> list[np.ndarray]:
    """글 목록 → 같은 순서의 단위 벡터(float32). 실패하면 EmbedError."""
    base, model, key, timeout = _cfg()
    if not base:
        raise EmbedError('임베딩 서버가 설정되지 않았습니다 (.env 의 EMBED_BASE_URL).')
    headers = {'Content-Type': 'application/json'}
    if key:
        try:
            key.encode('latin-1')
        except UnicodeEncodeError as e:
            raise EmbedError('EMBED_API_KEY 에 영문·숫자·기호가 아닌 글자가 있습니다.') from e
        headers['Authorization'] = f'Bearer {key}'
    texts = [(t or ' ')[:MAX_CHARS] for t in texts]
    out: list[np.ndarray] = []
    for chunk in _chunks(texts):
        try:
            resp = requests.post(f'{base}/api/embed', json={'model': model, 'input': chunk}, headers=headers,
                                 timeout=timeout)
        except requests.exceptions.ConnectionError as e:
            raise EmbedError(f'임베딩 서버에 연결할 수 없습니다 ({base}).') from e
        except requests.exceptions.Timeout as e:
            raise EmbedError('임베딩 서버 응답 시간 초과.') from e
        if resp.status_code != 200:
            raise EmbedError(f'임베딩 HTTP {resp.status_code}: {resp.text[:200]}')
        try:
            data = sorted(resp.json()['data'], key=lambda d: d.get('index', 0))
            vecs = [np.asarray(d['embedding'], dtype=np.float32) for d in data]
        except (KeyError, TypeError, ValueError) as e:
            raise EmbedError(f'임베딩 응답 형식 오류: {resp.text[:200]}') from e
        if len(vecs) != len(chunk):
            raise EmbedError(f'임베딩 개수가 맞지 않습니다 ({len(vecs)}/{len(chunk)}).')
        if any(v.ndim != 1 or not len(v) or not np.isfinite(v).all() or np.linalg.norm(v) == 0 for v in vecs):
            raise EmbedError('임베딩 응답에 유효하지 않은 벡터가 있습니다.')
        if len({v.shape[0] for v in vecs + out}) > 1:
            raise EmbedError('임베딩 응답의 벡터 차원이 서로 다릅니다.')
        out += [v / np.linalg.norm(v) for v in vecs]
    return out


# ── 무엇을 임베딩하나 ───────────────────────────────────────────────

def _join(*parts) -> str:
    return '\n'.join(p.strip() for p in parts if p and p.strip())


def passages(text: str) -> list[tuple[int, str]]:
    """(원문 오프셋, 구간). 앞부분·뒷부분 모두 포함하며 한 구간은 서버 한도보다 작다."""
    out, start = [], 0
    while start < len(text):
        end = min(start + PASSAGE_CHARS, len(text))
        if end < len(text):
            boundary = text.rfind('\n', start + PASSAGE_CHARS // 2, end)
            if boundary >= 0:
                end = boundary + 1
        out.append((start, text[start:end]))
        if end == len(text):
            break
        start = end - PASSAGE_OVERLAP
    return out or [(0, ' ')]


def passage_context(text: str, offset: int, kind: str) -> str:
    """문서 중간의 구간도 문서명·페이지·시트 첫행의 맥락을 유지한다."""
    if kind not in ('mail', 'ref'):
        return ''
    title = text.split('\n', 1)[0][:250]
    marks = [m for m in re.finditer(r'^\[(?:\d+쪽|슬라이드 \d+|시트: [^\]]+)\]', text[:offset+100], re.M)
             if m.start() <= offset]
    context = title
    if marks:
        marker = marks[-1]
        context += '\n' + marker.group()
        if marker.group().startswith('[시트:'):
            following = text[marker.end():].lstrip('\n').split('\n', 1)[0]
            context += '\n시트 첫행: ' + following[:300]
    return context[:600]


def _history_text(h: HistoryEntry, task_title: str) -> str:
    return _join(h.title, h.summary, f"키워드: {h.keywords}" if h.keywords else '',
                 f"업무: {task_title}" if task_title else '', h.content)


def _mail_text(a: MailAttachment) -> str:
    return _join(a.filename, a.doc_type, a.summary, f"태그: {a.tags}" if a.tags else '', a.text)


def _inbox_text(m: InboundMail) -> str:
    """받은 메일 — 제목·보낸 사람이 먼저, 본문 앞부분."""
    return _join(m.subject, f"보낸 사람: {m.sender}" if m.sender else '', m.body)


def _ref_text(r: Reference, task_title: str) -> str:
    return _join(r.title, r.file_name if r.file_name != r.title else '', r.note, r.doc_type, r.summary,
                 f"태그: {r.tags}" if r.tags else '', r.content_summary,
                 f"업무: {task_title}" if task_title else '', r.text or r.content)


def _sources(s, kind: str, ids: list[int] | None = None):
    """(id, 글) — 색인할 항목. ids 를 주면 그 항목만."""
    if kind == 'history':
        q = (select(HistoryEntry, Task.title).outerjoin(Task, Task.id == HistoryEntry.task_id)
             .where(*_hist_cond()))
        if ids is not None:
            q = q.where(HistoryEntry.id.in_(ids))
        return [(h.id, _history_text(h, t or '')) for h, t in s.execute(q)]
    if kind == 'mail':  # 글자를 뽑았거나 요약한 문서만 (사진 등은 이름뿐이라 뺀다)
        q = select(MailAttachment).where(_mail_cond())
        if ids is not None:
            q = q.where(MailAttachment.id.in_(ids))
        return [(a.id, _mail_text(a)) for a in s.scalars(q)]
    if kind == 'inbox':
        q = select(InboundMail).where(*_inbox_cond())
        if ids is not None:
            q = q.where(InboundMail.id.in_(ids))
        return [(m.id, _inbox_text(m)) for m in s.scalars(q)]
    q = select(Reference, Task.title).outerjoin(Task, Task.id == Reference.task_id)
    if ids is not None:
        q = q.where(Reference.id.in_(ids))
    return [(r.id, _ref_text(r, t or '')) for r, t in s.execute(q)]


def _hist_cond():
    return (HistoryEntry.entry_type.notin_(AUTO_TYPES),
            or_(HistoryEntry.ai_status.is_(None), HistoryEntry.ai_status != 'pending'))  # AI 정리가 끝난 뒤에


def _mail_cond():
    return or_(func.coalesce(MailAttachment.text, '') != '', func.coalesce(MailAttachment.summary, '') != '')


def _inbox_cond():
    """오래돼 건너뛴(본문 없음) 메일은 빼고."""
    return (InboundMail.status != 'skipped', func.coalesce(InboundMail.body, '') != '')


def _hash(text: str) -> str:
    return hashlib.sha256((INDEX_VERSION + '\n' + text).encode('utf-8')).hexdigest()


def _missing(s, kind: str, limit: int) -> list[int]:
    """아직 벡터가 없거나 다른 모델로 만든 항목 id — 최근 것부터."""
    have = select(Embedding.item_id).where(Embedding.kind == kind, Embedding.model == model_name(),
                                           select(EmbeddingPassage.id).where(
                                               EmbeddingPassage.embedding_id == Embedding.id).exists())
    model = {'history': HistoryEntry, 'mail': MailAttachment, 'ref': Reference, 'inbox': InboundMail}[kind]
    q = select(model.id).where(model.id.notin_(have))
    if kind == 'history':
        q = q.where(*_hist_cond())
    elif kind == 'mail':
        q = q.where(_mail_cond())
    elif kind == 'inbox':
        q = q.where(*_inbox_cond())
    return list(s.scalars(q.order_by(model.id.desc()).limit(limit)))


_stale: dict[str, set[int]] = {k: set() for k in KINDS}
_last_scan = 0.0


def scan(now: float | None = None) -> int:
    """글이 바뀐 항목을 다시 만들 목록에 올리고, 지워진 항목의 벡터는 지운다. 올린 수."""
    global _last_scan
    _last_scan = time.time() if now is None else now
    n = 0
    with db.SessionLocal() as s:
        for kind in KINDS:
            saved = dict(s.execute(select(Embedding.item_id, Embedding.text_hash)
                                   .where(Embedding.kind == kind)).all())
            current = dict(_sources(s, kind))
            gone = [i for i in saved if i not in current]
            if gone:
                s.execute(delete(Embedding).where(Embedding.kind == kind, Embedding.item_id.in_(gone)))
            changed = {i for i, t in current.items() if i in saved and saved[i] != _hash(t)}
            n += len(changed - _stale[kind])
            _stale[kind].intersection_update(current)
            _stale[kind] |= changed
        s.commit()
    return n


@contextmanager
def _index_lock():
    """웹 백그라운드와 일괄 명령이 같은 원본을 동시에 교체하지 않도록 배치 단위로 잠근다."""
    os.makedirs(db.DATA_DIR, exist_ok=True)
    with open(os.path.join(db.DATA_DIR, '.embed_batch.lock'), 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def index_pending(limit: int = MAX_ITEMS, kinds=KINDS) -> int:
    with _index_lock():
        return _index_pending(limit, kinds)


def _index_pending(limit: int, kinds) -> int:
    """벡터가 없거나 글이 바뀐 항목을 limit 개까지 만든다. 만든 수 (EmbedError 는 그대로 올린다)."""
    with db.SessionLocal() as s:
        todo: list[tuple[str, int, str]] = []
        for kind in kinds:
            room = limit - len(todo)
            if room <= 0:
                break
            ids = list(_stale[kind])[:room]
            ids += [i for i in _missing(s, kind, room - len(ids)) if i not in ids] if room > len(ids) else []
            todo += [(kind, i, t) for i, t in _sources(s, kind, ids)] if ids else []
        if not todo:
            for kind in kinds:
                _stale[kind].intersection_update(i for i, _ in _sources(s, kind))
            return 0
    # API 대기 중 DB 연결을 점유하지 않는다. 실패하면 기존 벡터와 재시도 목록을 그대로 유지한다.
    parts = [passages(t) for _, _, t in todo]
    contexts = [[passage_context(text, offset, kind) for offset, _ in group]
                for (kind, _, text), group in zip(todo, parts)]
    vecs = iter(embed([(context + '\n' if context else '') + text
                      for group, hints in zip(parts, contexts) for (_, text), context in zip(group, hints)]))
    completed = []
    with db.SessionLocal() as s:
        model, now = model_name(), datetime.now()
        for (kind, i, t), group, hints in zip(todo, parts, contexts):
            vectors = [next(vecs) for _ in group]
            current = dict(_sources(s, kind, [i])).get(i)
            if current != t:  # 임베딩 중 바뀌거나 지워진 원문을 예전 벡터로 덮지 않는다
                _stale[kind].add(i)
                continue
            row = s.scalar(select(Embedding).where(Embedding.kind == kind, Embedding.item_id == i).with_for_update())
            v = vectors[0]
            if row is None:
                row = Embedding(kind=kind, item_id=i, vector=v.astype(np.float32).tobytes())
                s.add(row)
                s.flush()
            s.execute(delete(EmbeddingPassage).where(EmbeddingPassage.embedding_id == row.id))
            row.model, row.text_hash, row.dim, row.vector, row.updated_at = (
                model, _hash(t), int(v.shape[0]), v.astype(np.float32).tobytes(), now)
            s.add_all([EmbeddingPassage(embedding_id=row.id, position=position, start_offset=offset,
                                       content=text, context=context, vector=vector.astype(np.float32).tobytes())
                       for position, ((offset, text), context, vector) in enumerate(zip(group, hints, vectors))])
            completed.append((kind, i))
        s.commit()
    for kind, i in completed:
        _stale[kind].discard(i)
    _matrix.clear()
    return len(completed)


def status() -> dict:
    """{'indexed': 벡터가 있는 수, 'total': 색인할 수} — 화면 표시용."""
    with db.SessionLocal() as s:
        indexed = s.scalar(select(func.count()).select_from(Embedding).where(Embedding.model == model_name(),
            select(EmbeddingPassage.id).where(EmbeddingPassage.embedding_id == Embedding.id).exists())) or 0
        total = (s.scalar(select(func.count()).select_from(HistoryEntry).where(*_hist_cond())) or 0) + \
                (s.scalar(select(func.count()).select_from(MailAttachment).where(_mail_cond())) or 0) + \
                (s.scalar(select(func.count()).select_from(Reference)) or 0) + \
                (s.scalar(select(func.count()).select_from(InboundMail).where(*_inbox_cond())) or 0)
    return {'indexed': indexed, 'total': total}


def coverage() -> dict:
    """기존 데이터 일괄 색인 점검: 원본 수와 본문 구간 수, 본문을 읽지 못한 파일 수를 구분한다."""
    out = {}
    with db.SessionLocal() as s:
        for kind in KINDS:
            source_ids = _eligible(kind, {})
            parents = select(Embedding.id).where(Embedding.kind == kind, Embedding.model == model_name(),
                                                  Embedding.item_id.in_(source_ids))
            ready = parents.where(select(EmbeddingPassage.id).where(
                EmbeddingPassage.embedding_id == Embedding.id).exists())
            total = s.scalar(select(func.count()).select_from(source_ids.subquery()))
            current = dict(_sources(s, kind))
            indexed = sum(current.get(i) is not None and _hash(current[i]) == text_hash for i, text_hash in
                          s.execute(select(Embedding.item_id, Embedding.text_hash).where(Embedding.id.in_(ready))))
            count = s.scalar(select(func.count()).select_from(EmbeddingPassage).where(
                EmbeddingPassage.embedding_id.in_(parents)))
            out[kind] = {'total': total, 'indexed': indexed, 'pending': total - indexed, 'passages': count}
        out['files_without_text'] = sum(s.scalar(select(func.count()).select_from(model).where(
            func.coalesce(model.text, '') == '', *([model.kind == 'file'] if model is Reference else []))) or 0
            for model in (Reference, MailAttachment))
    return out


def _state_file() -> str:
    return os.path.join(db.DATA_DIR, '.embed_status.json')


def _save_state(ok: bool, error: str = '') -> None:
    """백그라운드 색인의 마지막 결과 — 여러 워커가 같은 파일을 읽어 화면에 보여 준다."""
    import json
    path = None
    try:
        os.makedirs(db.DATA_DIR, exist_ok=True)
        fd, path = tempfile.mkstemp(prefix='.embed-state-', dir=db.DATA_DIR)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump({'at': datetime.now().strftime('%Y-%m-%d %H:%M'), 'ok': ok, 'error': error[:300],
                       'pending_updates': sum(len(ids) for ids in _stale.values())}, f,
                      ensure_ascii=False)
        os.replace(path, _state_file())
    except OSError:
        pass
    finally:
        if path and os.path.exists(path):
            os.unlink(path)


def last_state() -> dict:
    import json
    try:
        with open(_state_file(), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def summary() -> dict:
    """화면 표시용 — {'configured', 'model', 'indexed', 'total', 'ok', 'error', 'at'}.
    ok: 마지막으로 임베딩 서버에 닿았는지 (아직 모르면 None)."""
    if not is_configured():
        return {'configured': False}
    last = last_state()
    try:
        st = status()
    except Exception:  # noqa: BLE001 — 표시 때문에 화면이 안 뜨면 안 된다
        st = {'indexed': 0, 'total': 0}
    return {'configured': True, 'model': model_name(), **st, 'ok': last.get('ok'), 'error': last.get('error', ''),
            'at': last.get('at', ''), 'pending_updates': last.get('pending_updates', 0)}


# ── 찾기 ──────────────────────────────────────────────────────────

_matrix: dict[str, tuple] = {}   # kind → (판별 열쇠, id 배열, 행렬)
_queries: dict[str, np.ndarray] = {}


def _load(s, kind: str):
    model = model_name()
    cond = (Embedding.kind == kind, Embedding.model == model)
    parents = s.execute(select(func.count(), func.max(Embedding.updated_at), func.max(Embedding.id))
                        .where(*cond)).one()
    children = s.execute(select(func.count(), func.max(EmbeddingPassage.id)).join(
        Embedding, Embedding.id == EmbeddingPassage.embedding_id).where(*cond)).one()
    key = (str(s.get_bind().url), model, *parents, *children)
    cached = _matrix.get(kind)
    if cached and cached[0] == key:
        return cached[1:]
    rows = list(s.execute(select(Embedding.item_id, EmbeddingPassage.vector, EmbeddingPassage.id)
                          .join(EmbeddingPassage, EmbeddingPassage.embedding_id == Embedding.id).where(*cond)))
    # 기존 색인이 남아 있는 동안에도 검색 가능. 백그라운드는 구간 없는 항목부터 재색인한다.
    legacy = s.execute(select(Embedding.item_id, Embedding.vector).where(*cond, ~select(
        EmbeddingPassage.id).where(EmbeddingPassage.embedding_id == Embedding.id).exists()))
    rows += [(i, vector, 0) for i, vector in legacy]
    vecs = [np.frombuffer(v, dtype=np.float32) for _, v, _ in rows]
    dims = {v.shape[0] for v in vecs}
    if len(dims) > 1:  # 섞여 있으면 가장 많은 차원만
        dim = max(dims, key=lambda d: sum(1 for v in vecs if v.shape[0] == d))
        rows, vecs = zip(*[(r, v) for r, v in zip(rows, vecs) if v.shape[0] == dim]) if vecs else ([], [])
    ids = np.asarray([r[0] for r in rows], dtype=np.int64)
    passage_ids = np.asarray([r[2] for r in rows], dtype=np.int64)
    mat = np.vstack(vecs) if len(vecs) else np.zeros((0, 1), dtype=np.float32)
    _matrix[kind] = (key, ids, mat, passage_ids)
    return ids, mat, passage_ids


def _query_vector(query: str) -> np.ndarray:
    q = (_cfg()[0], model_name(), query.strip())
    if q not in _queries:
        if len(_queries) > 200:
            _queries.clear()
        _queries[q] = embed([query.strip()])[0]
    return _queries[q]


def _eligible(kind: str, filters: dict):
    """현재 원본과 검색 조건을 먼저 적용한다. 상위 후보를 자른 뒤 필터링하지 않는다."""
    if kind == 'history':
        from services import store
        q = select(HistoryEntry.id).where(*_hist_cond())
        if filters.get('entry_types'):
            q = q.where(HistoryEntry.entry_type.in_(filters['entry_types']))
        if filters.get('author'):
            q = q.where(HistoryEntry.author == filters['author'])
        if filters.get('person_id') is not None:
            q = q.where(HistoryEntry.id.in_(select(HistoryPerson.history_id).where(
                HistoryPerson.person_id == filters['person_id'])))
        if filters.get('task_id') is not None:
            q = q.where(store._history_of_task(filters['task_id']))
        date_col = HistoryEntry.occurred_at
    elif kind == 'mail':
        q = select(MailAttachment.id).join(InboundMail, InboundMail.id == MailAttachment.mail_id).where(
            _mail_cond(), InboundMail.status != 'skipped')
        date_col = InboundMail.mail_date
    elif kind == 'inbox':
        q = select(InboundMail.id).where(*_inbox_cond())
        date_col = InboundMail.mail_date
        if filters.get('status'):
            q = q.where(InboundMail.status.in_(filters['status']))
    else:
        q = select(Reference.id)
        date_col = Reference.created_at
        if filters.get('reference_kind'):
            q = q.where(Reference.kind == filters['reference_kind'])
    for key, op in (('date_from', 'from'), ('date_to', 'to')):
        value = filters.get(key)
        if not value:
            continue
        if kind in ('mail', 'inbox'):
            q = q.where(date_col >= value) if op == 'from' else q.where(date_col <= value)
        else:
            date = datetime.fromisoformat(value)
            q = q.where(date_col >= date) if op == 'from' else q.where(date_col < date + timedelta(days=1))
    return q


def search(query: str, kinds=KINDS, limit: int = 30, threshold: float | None = None,
           filters: dict | None = None, exclude: dict | None = None, with_passages: bool = False) -> list[dict]:
    """검색어와 뜻이 가까운 항목 — [{'kind', 'id', 'score'}] 높은 순. 설정이 없으면 []. 실패하면 EmbedError."""
    if not is_configured() or not (query or '').strip() or limit <= 0:
        return []
    qv = _query_vector(query)
    cut = min_score() if threshold is None else threshold
    out = []
    with db.SessionLocal() as s:
        for kind in kinds:
            ids, mat, passage_ids = _load(s, kind)
            if not len(ids) or mat.shape[1] != qv.shape[0]:
                continue
            eligible = list(s.scalars(_eligible(kind, filters or {})))
            mask = np.isin(ids, eligible) & ~np.isin(ids, list((exclude or {}).get(kind, ())))
            indices = np.flatnonzero(mask)
            if not len(indices):
                continue
            scores = mat[indices] @ qv
            # 긴 문서의 여러 구간이 상위 결과를 독점하지 않도록 원본별 최고 점수로 먼저 묶는다.
            best = {}
            for pos in np.argsort(-scores, kind='stable'):
                index, score = indices[pos], float(scores[pos])
                if score < cut:
                    break
                item_id = int(ids[index])
                if item_id in best:
                    continue
                hit = {'kind': kind, 'id': item_id, 'score': score}
                if with_passages and passage_ids[index]:
                    part = s.get(EmbeddingPassage, int(passage_ids[index]))
                    hit.update(passage=part.content, passage_offset=part.start_offset, passage_position=part.position)
                best[item_id] = hit
                if len(best) == limit:
                    break
            out += best.values()
    return sorted(out, key=lambda d: -d['score'])[:limit * len(kinds)]


# ── 백그라운드 ──────────────────────────────────────────────────────

_started = False
_lock_holder: list = []


def step(now: float | None = None) -> bool:
    """한 번 돈다 — 무언가 만들었으면 True."""
    from services import search_index
    return search_index.step(now)


def start() -> bool:
    """색인 백그라운드를 시작한다(여러 워커 중 파일 잠금을 잡은 하나만). 시작했으면 True."""
    global _started
    if _started or not is_configured():
        return False
    try:
        os.makedirs(db.DATA_DIR, exist_ok=True)
        lock = open(os.path.join(db.DATA_DIR, '.embed_worker.lock'), 'w')
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    _started = True

    def loop():
        global _last_scan
        from services import search_index
        token = search_index.retry_token()
        search_index.wait_for_retry(20, token)  # 앱이 다 뜬 뒤 (재시도 요청 시 즉시 시작)
        wait = 60
        while True:
            latest = search_index.retry_token()
            if latest != token:
                token = latest
                _last_scan, wait = 0, 60
            try:
                did = step()
                wait = 60
                _save_state(True)
            except EmbedError as e:  # 서버가 꺼져 있으면 점점 덜 자주
                log.warning('의미 검색 색인 실패: %s', e)
                did, wait = False, min(wait * 2, 1800)
                _save_state(False, str(e))
            except Exception:  # noqa: BLE001 — 백그라운드가 죽지 않게
                log.exception('의미 검색 색인 오류')
                _save_state(False, '검색 자료 준비 중 오류가 발생했습니다. 잠시 후 자동으로 다시 시도합니다.')
                did = False
            search_index.wait_for_retry(1 if did else wait, token)

    threading.Thread(target=loop, name='embed-worker', daemon=True).start()
    _lock_holder.append(lock)
    return True
