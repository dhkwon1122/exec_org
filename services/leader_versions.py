"""리더급 현황 버전 — 유효일마다 현황 표(services/leaders.py STATUS_COLUMNS)를 통째로 남겨 과거 현황을 다시 보고 비교한다.

- save(유효일): 지금 현황을 그 유효일 버전으로 저장 (같은 유효일이 있으면 바꾼다). 보직 수행기간은 유효일 기준으로 계산.
- 불러오기(SAIT)·엑셀 업로드로 현황이 바뀌면 save_if_changed() 가 오늘 날짜 버전을 남긴다 (바뀐 게 없으면 그대로).
- as_of(날짜): 그날 유효했던 버전 = 유효일이 그날 이하인 가장 최근 버전.
- diff(이전, 이후): 새로 들어온 사람·빠진 사람·칸이 바뀐 사람.
"""
import io
import json
from datetime import date, datetime

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import select

from services import db, leaders
from services.db import LeaderSnapshot

# 비교에서 빼는 칸 — 보직 수행기간은 날마다 늘어난다
SKIP_COMPARE = ('보직 수행기간',)


def _check_date(v: str) -> str:
    v = (v or '').strip()[:10]
    try:
        return date.fromisoformat(v).isoformat()
    except ValueError:
        raise ValueError('유효일을 YYYY-MM-DD 로 고르세요.') from None


def current_rows(valid_date: str = '') -> list[dict]:
    """지금 현황 (지난 리더 빼고) → 버전에 넣을 줄. 보직 수행기간은 유효일 기준."""
    day = date.fromisoformat(valid_date) if valid_date else date.today()
    out = []
    for r in leaders.list_status():
        row = {c: r[c] for c in leaders.STATUS_COLUMNS}
        if row.get('보직 수행시작일'):
            row['보직 수행기간'] = leaders.tenure_years(row['보직 수행시작일'], today=day)
        out.append({**row, 'person_id': r['id'], 'role': r['role']})
    return out


def _dict(v: LeaderSnapshot, with_rows: bool = False) -> dict:
    rows = json.loads(v.rows or '[]')
    d = {'id': v.id, 'valid_date': v.valid_date, 'note': v.note or '', 'saved_by': v.saved_by or '',
         'saved_at': v.saved_at.strftime('%Y-%m-%d %H:%M') if v.saved_at else '', 'count': len(rows)}
    return {**d, 'rows': rows} if with_rows else d


def save(valid_date: str, by: str = '', note: str = '', rows: list[dict] | None = None) -> dict:
    """지금 현황(또는 rows)을 유효일 버전으로 — 같은 유효일이 있으면 그 버전을 바꾼다."""
    valid_date = _check_date(valid_date)
    rows = current_rows(valid_date) if rows is None else rows
    with db.SessionLocal() as s:
        v = s.scalar(select(LeaderSnapshot).where(LeaderSnapshot.valid_date == valid_date))
        if v is None:
            v = LeaderSnapshot(valid_date=valid_date)
            s.add(v)
        v.rows = json.dumps(rows, ensure_ascii=False)
        v.note = (note or '').strip()[:300]
        v.saved_by = (by or '')[:100]
        v.saved_at = datetime.now().replace(microsecond=0)
        s.commit()
        return _dict(v)


def list_versions() -> list[dict]:
    """버전 목록 — 최근 유효일이 위로."""
    with db.SessionLocal() as s:
        return [_dict(v) for v in s.scalars(select(LeaderSnapshot).order_by(LeaderSnapshot.valid_date.desc()))]


def get(valid_date: str) -> dict | None:
    with db.SessionLocal() as s:
        v = s.scalar(select(LeaderSnapshot).where(LeaderSnapshot.valid_date == (valid_date or '')[:10]))
        return _dict(v, with_rows=True) if v else None


def as_of(day: str) -> dict | None:
    """그날 유효했던 버전 — 유효일이 그날 이하인 가장 최근 것."""
    with db.SessionLocal() as s:
        v = s.scalar(select(LeaderSnapshot).where(LeaderSnapshot.valid_date <= (day or '')[:10])
                     .order_by(LeaderSnapshot.valid_date.desc()).limit(1))
        return _dict(v, with_rows=True) if v else None


def previous(valid_date: str) -> dict | None:
    """이 유효일 바로 전 버전."""
    with db.SessionLocal() as s:
        v = s.scalar(select(LeaderSnapshot).where(LeaderSnapshot.valid_date < (valid_date or '')[:10])
                     .order_by(LeaderSnapshot.valid_date.desc()).limit(1))
        return _dict(v, with_rows=True) if v else None


def delete(valid_date: str) -> None:
    with db.SessionLocal() as s:
        v = s.scalar(select(LeaderSnapshot).where(LeaderSnapshot.valid_date == (valid_date or '')[:10]))
        if v is not None:
            s.delete(v)
            s.commit()


def _key(r: dict) -> str:
    return str(r.get('사원번호') or '') or f"id:{r.get('person_id')}"


def diff(old: list[dict], new: list[dict]) -> dict:
    """{'added': [줄], 'removed': [줄], 'changed': [{'name', 'key', 'cols': [(칸, 이전, 이후)]}]}"""
    before, after = {_key(r): r for r in old or []}, {_key(r): r for r in new or []}
    cols = [c for c in leaders.STATUS_COLUMNS if c not in SKIP_COMPARE]
    changed = []
    for k in after.keys() & before.keys():
        d = [(c, str(before[k].get(c) or ''), str(after[k].get(c) or '')) for c in cols
             if str(before[k].get(c) or '') != str(after[k].get(c) or '')]
        if d:
            changed.append({'name': after[k].get('성명') or '', 'key': k, 'cols': d})
    return {'added': [after[k] for k in after.keys() - before.keys()],
            'removed': [before[k] for k in before.keys() - after.keys()],
            'changed': sorted(changed, key=lambda x: x['name'])}


def has_changes(d: dict) -> bool:
    return bool(d['added'] or d['removed'] or d['changed'])


def save_if_changed(by: str = '', note: str = '') -> dict | None:
    """지금 현황이 가장 최근 버전과 다르면 오늘 유효일 버전으로 저장 (불러오기·엑셀 업로드 뒤). 저장했으면 그 버전."""
    today = date.today().isoformat()
    rows = current_rows(today)
    last = as_of(today)
    if last is not None and not has_changes(diff(last['rows'], rows)):
        return None
    return save(today, by=by, note=note, rows=rows)


def summary(d: dict) -> str:
    parts = []
    if d['added']:
        parts.append(f"새로 {len(d['added'])}명")
    if d['removed']:
        parts.append(f"빠짐 {len(d['removed'])}명")
    if d['changed']:
        parts.append(f"바뀜 {len(d['changed'])}명")
    return ' · '.join(parts) or '바뀐 것 없음'


def export_xlsx(version: dict) -> bytes:
    """버전 하나를 엑셀로 — 현황 칸 그대로."""
    wb = Workbook()
    ws = wb.active
    ws.title = f"리더급 현황 {version['valid_date']}"[:31]
    ws.append(leaders.STATUS_COLUMNS)
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill('solid', fgColor='E8EEF7')
    for r in version['rows']:
        ws.append([r.get(c, '') for c in leaders.STATUS_COLUMNS])
    for i, c in enumerate(leaders.STATUS_COLUMNS, 1):
        ws.column_dimensions[get_column_letter(i)].width = max(8, min(30, len(c) * 2 + 2))
    ws.freeze_panes = 'A2'
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_filename(version: dict) -> str:
    return f"리더급현황_{version['valid_date'].replace('-', '')}.xlsx"
