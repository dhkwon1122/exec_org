"""기존 자료도 자동으로 읽고 검색에 준비한다. 화면 요청은 조회·재시도 예약만 수행한다."""
import logging
import os
import tempfile
import time
import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, func, or_, select, update

from services import db, doc_summary, doc_text, embed
from services.db import InboundMail, MailAttachment, Reference, SearchIndexIssue

log = logging.getLogger(__name__)
FILES = {'mail': (MailAttachment, doc_summary.read_text), 'ref': (Reference, doc_summary.read_ref_text)}


def _file_query(kind):
    model = FILES[kind][0]
    q = select(model)
    if kind == 'ref':
        return q.where(Reference.kind == 'file')
    return q.join(InboundMail, InboundMail.id == MailAttachment.mail_id).where(InboundMail.status != 'skipped')


def _issue(s, kind, item_id):
    return s.scalar(select(SearchIndexIssue).where(SearchIndexIssue.kind == kind, SearchIndexIssue.item_id == item_id))


def _failed(kind, item_id, title, error, now, retryable=True):
    with db.SessionLocal() as s:
        row = _issue(s, kind, item_id)
        if row is None:
            row = SearchIndexIssue(kind=kind, item_id=item_id, attempts=0)
            s.add(row)
        row.attempts += 1
        row.title, row.error, row.updated_at = title[:300], str(error)[:500], now
        row.retry_at = now + timedelta(seconds=min(60 * 5 ** (row.attempts - 1), 1800)) \
            if retryable and row.attempts < 4 else None
        s.commit()


def _clear(kind, item_id=0):
    with db.SessionLocal() as s:
        s.execute(delete(SearchIndexIssue).where(SearchIndexIssue.kind == kind, SearchIndexIssue.item_id == item_id))
        s.commit()


def _prune_issues(s):
    for kind, (model, _) in FILES.items():
        current = _file_query(kind).with_only_columns(model.id)
        # 이미 다른 처리 경로가 본문을 채웠거나, 원본이 삭제된 오류도 정리한다.
        unreadable = current.where(func.coalesce(model.text, '') == '')
        gone = list(s.scalars(select(SearchIndexIssue.id).where(SearchIndexIssue.kind == kind,
                                                               SearchIndexIssue.item_id.notin_(unreadable))))
        if gone:
            s.execute(delete(SearchIndexIssue).where(SearchIndexIssue.id.in_(gone)))


def prepare_texts(limit=8, kinds=('mail', 'ref'), now=None):
    """LLM 없이 소량씩 추출. 영구 실패는 자동 반복하지 않고 일시 실패는 최대 3회 재시도한다."""
    now = now or datetime.now()
    result = {'read': 0, 'without_text': 0}
    selected = [kind for kind in kinds if kind in FILES]
    if not selected or limit <= 0:
        return result
    with embed._index_lock():
        with db.SessionLocal() as s:
            _prune_issues(s)
            s.commit()
        per_kind = max(1, limit // len(selected))
        for kind in selected:
            model, _ = FILES[kind]
            with db.SessionLocal() as s:
                issue = SearchIndexIssue
                q = _file_query(kind).outerjoin(issue, (issue.kind == kind) & (issue.item_id == model.id)).where(
                    func.coalesce(model.text, '') == '',
                    or_(issue.id.is_(None), issue.retry_at <= now)).order_by(model.id).limit(per_kind)
                rows = list(s.scalars(q))
            for row in rows:
                name = row.filename if kind == 'mail' else row.file_name or row.title
                try:
                    reader = doc_summary.read_text if kind == 'mail' else doc_summary.read_ref_text
                    data = reader(row.id, force=True)
                except ValueError:  # 처리 중 원본이 삭제되었을 때
                    _clear(kind, row.id)
                    continue
                except Exception as error:  # noqa: BLE001 — 파일 하나의 실패로 전체 준비를 멈추지 않는다
                    log.exception('검색 본문 준비 실패: %s %s', kind, row.id)
                    data = {'text': '', 'note': f'본문 준비 중 오류 ({type(error).__name__})'}
                result['read'] += 1
                if data['text']:
                    _clear(kind, row.id)
                else:
                    result['without_text'] += 1
                    note = data['note'] or '본문을 읽지 못했습니다.'
                    retryable = doc_text.supported(name) and not note.startswith('글자가 없습니다')
                    _failed(kind, row.id, name, note, now, retryable=retryable)
    return result


def _retry_file():
    return os.path.join(db.DATA_DIR, '.embed_retry')


def retry_token():
    try:
        with open(_retry_file(), encoding='utf-8') as f:
            return f.read()
    except OSError:
        return ''


def request_retry():
    """다른 웹 워커에서도 요청 가능. HTTP 요청 안에서 파일 읽기나 임베딩 API 를 실행하지 않는다."""
    if not embed.is_configured():
        return False
    with db.SessionLocal() as s:
        s.execute(update(SearchIndexIssue).values(retry_at=datetime.now(), attempts=0))
        s.commit()
    os.makedirs(db.DATA_DIR, exist_ok=True)
    fd, path = tempfile.mkstemp(prefix='.embed-retry-', dir=db.DATA_DIR)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(uuid.uuid4().hex)
        os.replace(path, _retry_file())
    finally:
        if os.path.exists(path):
            os.unlink(path)
    return True


def wait_for_retry(seconds, token):
    """서버 장애로 오래 쉬는 중에도 다른 웹 워커의 재시도 요청을 2초 이내에 확인한다."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if retry_token() != token:
            return
        time.sleep(min(2, max(0, end - time.monotonic())))


def step(now=None):
    now = time.time() if now is None else now
    if not embed.is_configured():
        return False
    prepared = prepare_texts(limit=4, now=datetime.fromtimestamp(now))
    if now - embed._last_scan >= embed.SCAN_SECONDS:
        embed.scan(now)
    try:
        indexed = embed.index_pending(limit=8)
    except embed.EmbedError as error:
        _failed('server', 0, '의미 검색 서버', str(error), datetime.fromtimestamp(now))
        raise
    _clear('server')
    return bool(prepared['read'] or indexed)


def overview():
    """화면은 집계만 조회한다. 원문 전체를 읽거나 임베딩 서버를 호출하지 않는다."""
    state = embed.summary()
    files_total = files_ready = pending_files = 0
    with db.SessionLocal() as s:
        for kind, (model, _) in FILES.items():
            q = _file_query(kind).with_only_columns(model.id)
            files_total += s.scalar(select(func.count()).select_from(q.subquery())) or 0
            files_ready += s.scalar(select(func.count()).select_from(q.where(
                func.coalesce(model.text, '') != '').subquery())) or 0
            issues = select(SearchIndexIssue.item_id).where(SearchIndexIssue.kind == kind)
            pending_files += s.scalar(select(func.count()).select_from(q.where(
                func.coalesce(model.text, '') == '', model.id.notin_(issues)).subquery())) or 0
        # 삭제/본문 복구된 원본의 오래된 오류는 다음 백그라운드 정리 전에도 화면에서 숨긴다.
        valid = [SearchIndexIssue.kind == 'server']
        for kind, (model, _) in FILES.items():
            current = _file_query(kind).with_only_columns(model.id).where(func.coalesce(model.text, '') == '')
            valid.append((SearchIndexIssue.kind == kind) & SearchIndexIssue.item_id.in_(current))
        query = select(SearchIndexIssue).where(or_(*valid))
        failed = s.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = s.scalars(query.order_by(SearchIndexIssue.updated_at.desc()).limit(10))
        issues = [{'kind': r.kind, 'id': r.item_id, 'title': r.title, 'error': r.error,
                   'attempts': r.attempts, 'retry_at': r.retry_at.isoformat(timespec='minutes') if r.retry_at else ''}
                  for r in rows]
    return {**state, 'files_total': files_total, 'files_ready': files_ready,
            'pending_files': pending_files, 'failed': failed, 'issues': issues}
