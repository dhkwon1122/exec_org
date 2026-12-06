"""원본을 이동·복사하지 않고 문서/메일/링크/기록에 안정적인 자료 ID 와 여러 모음을 연결한다."""
import difflib
import fcntl
import os
import re
from datetime import datetime
from urllib.parse import urlencode

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from services import db, doc_versions, store
from services.db import (DocExclusion, DocKeyAlias, HistoryEntry, HistoryPerson, HistoryTask, InboundMail, MailAttachment,
                         MaterialCollection, MaterialIdentity, MaterialMembership, Reference, Task)


def _date(value):
    return value.isoformat(timespec='seconds') if isinstance(value, datetime) else value or ''


def _ids(value):
    return [int(v) for v in (value or '').split(',') if v.strip().isdigit()]


def _identity(s, kind, key):
    row = s.scalar(select(MaterialIdentity).where(MaterialIdentity.kind == kind, MaterialIdentity.source_key == key))
    if row is None:
        try:
            with s.begin_nested():
                row = MaterialIdentity(kind=kind, source_key=key)
                s.add(row)
                s.flush()
        except IntegrityError:  # 여러 웹 워커가 처음 보는 자료를 동시에 등록한 경우
            row = s.scalar(select(MaterialIdentity).where(MaterialIdentity.kind == kind, MaterialIdentity.source_key == key))
    return row


def resolve_id(s, ident):
    seen = set()
    while ident and ident not in seen:
        seen.add(ident)
        row = s.get(MaterialIdentity, ident)
        if row is None:
            return None
        if not row.redirect_to:
            return row.id
        ident = row.redirect_to
    return None


def _version(uid, kind, item_id, title, date, summary='', tags='', task_ids=(), person_ids=(), **extra):
    return {'uid': uid, 'kind': kind, 'item_id': item_id, 'title': title or '(제목 없음)', 'date': date[:10],
            'summary': summary or '', 'tags': tags or '', 'task_ids': sorted(set(task_ids)),
            'person_ids': sorted(set(person_ids)), **extra}


def inventory():
    os.makedirs(db.DATA_DIR, exist_ok=True)
    with open(os.path.join(db.DATA_DIR, '.material_identity.lock'), 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _inventory()


def _inventory():
    """현재 보이는 원본의 메타데이터만 읽는다. 휴지통/제외 문서는 캐시에 남아 있어도 표시하지 않는다."""
    by_key = {}
    with db.SessionLocal() as s:
        aliases = dict(s.execute(select(DocKeyAlias.key, DocKeyAlias.target)).all())
        def canonical(key, name):
            key = key or doc_versions.parse_name(name)['key'][:300]
            seen = set()
            while key in aliases and key not in seen:
                seen.add(key)
                key = aliases[key]
            return key
        tasks = {t.id: {'id': t.id, 'title': t.title, 'parent_id': t.parent_id} for t in s.scalars(select(Task))}
        people = {}
        for hid, pid in s.execute(select(HistoryPerson.history_id, HistoryPerson.person_id).join(
                HistoryEntry, HistoryEntry.id == HistoryPerson.history_id)):
            people.setdefault(hid, set()).add(pid)
        also = {}
        for hid, tid in s.execute(select(HistoryTask.history_id, HistoryTask.task_id).join(
                HistoryEntry, HistoryEntry.id == HistoryTask.history_id)):
            if tid in tasks:
                also.setdefault(hid, set()).add(tid)
        mail_tasks = {}
        for t in s.scalars(select(Task).where(Task.source_mail_id.is_not(None))):
            mail_tasks.setdefault(t.source_mail_id, set()).add(t.id)
        mails = {}
        for mid, subject, sender, date, tids, status in s.execute(select(
                InboundMail.id, InboundMail.subject, InboundMail.sender, InboundMail.mail_date,
                InboundMail.task_ids, InboundMail.status).where(InboundMail.status != 'skipped')):
            tids = set(_ids(tids)) & tasks.keys() | mail_tasks.get(mid, set())
            mails[mid] = {'title': subject, 'date': date or '', 'tasks': tids, 'status': status, 'sender': sender or ''}
            by_key[('inbox', str(mid))] = [_version(f'i{mid}', 'inbox', mid, subject, date or '',
                task_ids=tids, href=f'/inbox?mail={mid}', sender=sender or '', basis='메일 날짜')]
        excluded = set(s.scalars(select(DocExclusion.key)))
        atts = s.execute(select(MailAttachment.id, MailAttachment.mail_id, MailAttachment.filename,
            MailAttachment.doc_key, MailAttachment.summary, MailAttachment.tags, MailAttachment.sha256,
            MailAttachment.changes).where(MailAttachment.excluded.is_not(True)))
        for aid, mid, name, key, summary, tags, digest, changes in atts:
            mail = mails.get(mid)
            if not mail or mail['status'] == 'ignored':
                continue
            key = canonical(key, name)
            if key in excluded:
                continue
            by_key.setdefault(('doc', key), []).append(_version(f'm{aid}', 'mail', aid, name, mail['date'], summary,
                tags, mail['tasks'], href=f'/mail-files/{aid}', mail_id=mid, sha256=digest or '',
                changes=changes or '', basis='메일 날짜'))
        refs = s.execute(select(Reference.id, Reference.kind, Reference.title, Reference.file_name, Reference.doc_key,
            Reference.task_id, Reference.history_id, Reference.created_at, Reference.summary, Reference.tags,
            Reference.sha256, Reference.content_summary, Reference.excluded, Reference.changes))
        for rid, kind, title, name, key, tid, hid, created, summary, tags, digest, page_summary, skip, changes in refs:
            tids = ({tid} if tid in tasks else set()) | also.get(hid, set())
            v = _version(f'r{rid}', 'ref', rid, name or title, _date(created), summary or page_summary, tags,
                tids, people.get(hid, ()), href=f'/files/{rid}' if kind == 'file' else '',
                ref_kind=kind, sha256=digest or '', changes=changes or '', basis='등록일')
            v['history_id'] = hid
            if kind == 'file':
                key = canonical(key, name or title)
                if not skip and key not in excluded:
                    by_key.setdefault(('doc', key), []).append(v)
            else:
                v['title'] = title
                by_key[('ref', str(rid))] = [v]
        for hid, tid, title, occurred, summary, tags in s.execute(select(HistoryEntry.id, HistoryEntry.task_id,
                HistoryEntry.title, HistoryEntry.occurred_at, HistoryEntry.summary, HistoryEntry.keywords).where(
                HistoryEntry.entry_type.notin_(store.AUTO_ENTRY_TYPES))):
            tids = ({tid} if tid in tasks else set()) | also.get(hid, set())
            by_key[('history', str(hid))] = [_version(f'h{hid}', 'history', hid, title or '업무 기록', _date(occurred),
                summary, tags, tids, people.get(hid, ()), href=f'/history/{hid}', basis='실제 일시')]
        saved = {(r.kind, r.source_key): r for r in s.scalars(select(MaterialIdentity))}
        missing = [MaterialIdentity(kind=kind, source_key=key) for kind, key in by_key if (kind, key) not in saved]
        if missing:
            try:
                with s.begin_nested():
                    s.add_all(missing)
                    s.flush()
                saved.update({(r.kind, r.source_key): r for r in missing})
            except IntegrityError:
                for kind, key in by_key:
                    if (kind, key) not in saved:
                        saved[kind, key] = _identity(s, kind, key)
        output = []
        for (kind, key), versions in by_key.items():
            identity = saved.get((kind, key)) or _identity(s, kind, key)
            if identity.redirect_to:
                # 별칭은 documents.merge/split 에서 갱신한다. 원본이 다시 존재하는 이름은 독립 문서다.
                target = s.get(MaterialIdentity, identity.redirect_to)
                if target and (target.kind, target.source_key) in by_key:
                    continue
                identity.redirect_to = None
            def order(v):
                parsed = doc_versions.parse_name(v['title']) if kind == 'doc' else {'date': '', 'version': 0}
                date = parsed['date']
                if len(date) == 5 and v['date']:
                    date = v['date'][:4] + '-' + date
                v['content_date'] = date or v['date']
                if date:
                    v['basis'] = '파일명 날짜'
                return (v['content_date'], parsed['version'], v['date'], v['item_id'])
            versions.sort(key=order)
            seen, number = {}, 0
            for v in versions:
                digest = v.get('sha256')
                if not digest or digest not in seen:
                    number += 1
                v['version'] = seen.get(digest, number)
                if digest:
                    seen[digest] = v['version']
            latest = max(versions, key=lambda v: (v['version'], v['content_date'], v['date'], v['item_id']))
            title = doc_versions.parse_name(latest['title'])['base'] if kind == 'doc' else latest['title']
            tids = sorted({tid for v in versions for tid in v['task_ids']})
            output.append({'id': identity.id, 'kind': kind, 'key': key, 'title': title, 'versions': versions,
                'latest': latest, 'summary': latest['summary'], 'date': latest['content_date'],
                'task_ids': tids, 'tasks': [tasks[t] for t in tids],
                'person_ids': sorted({p for v in versions for p in v['person_ids']}),
                'href': '/library?' + urlencode({'item': identity.id})})
        s.commit()
    return sorted(output, key=lambda m: (m['date'], m['id']), reverse=True)


def visible(ident, rows=None):
    with db.SessionLocal() as s:
        resolved = resolve_id(s, ident)
    return next((m for m in (inventory() if rows is None else rows) if m['id'] == resolved), None)


def raw_text(version):
    """인용과 원문 변경 확인에 쓰는 현재 본문. 삭제된 원본은 반환하지 않는다."""
    model = {'mail': MailAttachment, 'ref': Reference, 'inbox': InboundMail, 'history': HistoryEntry}[version['kind']]
    with db.SessionLocal() as s:
        row = s.get(model, version['item_id'])
        if row is None:
            return ''
        if version['kind'] == 'ref':
            return '\n'.join(x for x in (row.note, row.text or row.content) if x)
        return (row.text if version['kind'] == 'mail' else row.body if version['kind'] == 'inbox' else row.content) or ''


def collections(rows=None):
    rows = inventory() if rows is None else rows
    active = {m['id'] for m in rows}
    with db.SessionLocal() as s:
        memberships = list(s.scalars(select(MaterialMembership)))
        return [{'id': c.id, 'name': c.name, 'description': c.description or '',
                 'count': sum(x.collection_id == c.id and x.state == 'accepted' and x.material_id in active
                              for x in memberships),
                 'suggestions': sum(x.collection_id == c.id and x.state == 'suggested' and x.material_id in active
                                    for x in memberships)}
                for c in s.scalars(select(MaterialCollection).order_by(MaterialCollection.name))]


def save_collection(name, description='', collection_id=None, by=''):
    name, description = (name or '').strip(), (description or '').strip()
    if not name or len(name) > 100 or len(description) > 3000:
        raise ValueError('모음 이름은 1~100자, 설명은 3,000자 이내로 입력하세요.')
    with db.SessionLocal() as s:
        row = s.get(MaterialCollection, collection_id) if collection_id else MaterialCollection(created_by=by)
        if row is None:
            raise ValueError('자료 모음을 찾지 못했습니다.')
        row.name, row.description = name, description
        s.add(row)
        s.commit()
        return row.id


def delete_collection(collection_id):
    with db.SessionLocal() as s:
        row = s.get(MaterialCollection, collection_id)
        if row is None:
            raise ValueError('자료 모음을 찾지 못했습니다.')
        s.delete(row)
        s.commit()


def assign(collection_id, material_ids, state='accepted', source='manual', reason='', by=''):
    if state not in ('accepted', 'suggested', 'rejected'):
        raise ValueError('분류 상태가 잘못되었습니다.')
    active = {m['id'] for m in inventory()}
    with db.SessionLocal() as s:
        if s.get(MaterialCollection, collection_id) is None:
            raise ValueError('자료 모음을 찾지 못했습니다.')
        for ident in set(material_ids):
            ident = resolve_id(s, ident)
            if ident not in active:
                raise ValueError('삭제되었거나 접근할 수 없는 자료입니다.')
            row = s.get(MaterialMembership, (collection_id, ident))
            if state == 'suggested' and row and row.state in ('accepted', 'rejected'):
                continue  # 사용자의 확정/거절을 AI 가 덮지 않는다
            if row is None:
                row = MaterialMembership(collection_id=collection_id, material_id=ident)
                s.add(row)
            row.state, row.source, row.reason = state, source, (reason or row.reason or '')[:500]
            row.updated_by, row.updated_at = by, datetime.now()
        s.commit()


def membership_map():
    with db.SessionLocal() as s:
        return {(m.collection_id, m.material_id): {'state': m.state, 'source': m.source, 'reason': m.reason}
                for m in s.scalars(select(MaterialMembership))}


def scope_rows(rows, scope='all'):
    if not scope or scope == 'all':
        return rows
    memberships = membership_map()
    if scope == 'unclassified':
        classified = {mid for (_, mid), item in memberships.items() if item['state'] == 'accepted'}
        return [m for m in rows if m['id'] not in classified]
    if scope.startswith('c:'):
        cid = scope[2:]
        with db.SessionLocal() as s:
            if s.get(MaterialCollection, cid) is None:
                raise ValueError('자료 모음을 찾지 못했습니다.')
        return [m for m in rows if memberships.get((cid, m['id']), {}).get('state') == 'accepted']
    if scope.startswith('t:') and scope[2:].isdigit():
        return [m for m in rows if int(scope[2:]) in m['task_ids']]
    raise ValueError('검색 범위가 잘못되었습니다.')


def versions(material, as_of=''):
    rows = material['versions']
    if as_of:
        datetime.fromisoformat(as_of)
        rows = [v for v in rows if v['content_date'] and v['content_date'][:10] <= as_of]
    return rows


def merge_in_session(s, src, dst):
    source = s.scalar(select(MaterialIdentity).where(MaterialIdentity.kind == 'doc', MaterialIdentity.source_key == src))
    if not source:
        return
    target = _identity(s, 'doc', dst)
    for membership in s.scalars(select(MaterialMembership).where(MaterialMembership.material_id == source.id)):
        existing = s.get(MaterialMembership, (membership.collection_id, target.id))
        if existing is None:
            s.add(MaterialMembership(collection_id=membership.collection_id, material_id=target.id,
                state=membership.state, source=membership.source, reason=membership.reason,
                updated_by=membership.updated_by))
        elif {'accepted': 3, 'rejected': 2, 'suggested': 1}.get(membership.state, 0) > {'accepted': 3, 'rejected': 2, 'suggested': 1}.get(existing.state, 0):
            existing.state, existing.source, existing.reason = membership.state, membership.source, membership.reason
            existing.updated_by = membership.updated_by
    s.execute(delete(MaterialMembership).where(MaterialMembership.material_id == source.id))
    source.redirect_to = target.id


def split_in_session(s, source_key, new_key):
    source = s.scalar(select(MaterialIdentity).where(MaterialIdentity.kind == 'doc', MaterialIdentity.source_key == source_key))
    if not source:
        return
    target = _identity(s, 'doc', new_key)
    target.redirect_to = None
    for membership in s.scalars(select(MaterialMembership).where(MaterialMembership.material_id == source.id)):
        if s.get(MaterialMembership, (membership.collection_id, target.id)) is None:
            s.add(MaterialMembership(collection_id=membership.collection_id, material_id=target.id,
                state=membership.state, source=membership.source, reason=membership.reason,
                updated_by=membership.updated_by))


def location(text, offset=0):
    marks = [m for m in re.finditer(r'^\[(?:\d+쪽|슬라이드 \d+|시트: [^\]]+)\]', text[:offset + 100], re.M)
             if m.start() <= offset]
    return marks[-1].group().strip('[]') if marks else f'본문 {text[:offset].count(chr(10)) + 1}행 부근'


def difference(older, newer):
    before, after = raw_text(older), raw_text(newer)
    diff = list(difflib.unified_diff(before[:30000].splitlines(), after[:30000].splitlines(),
                                    fromfile=older['title'], tofile=newer['title'], lineterm=''))
    return {'text': '\n'.join(diff[:300]), 'truncated': max(len(before), len(after)) > 30000 or len(diff) > 300}
