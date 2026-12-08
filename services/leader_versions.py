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
        row = {c: v for c, v in r.items() if c not in leaders._META}  # 기본 칸 + 더한 칸
        if row.get('보직 수행시작일'):
            row['보직 수행기간'] = leaders.tenure_years(row['보직 수행시작일'], today=day)
        out.append({**row, 'person_id': r['id'], 'role': r['role']})
    return out


def _cols_of(v: LeaderSnapshot) -> list[str]:
    try:
        cols = json.loads(v.columns or '[]')
    except ValueError:
        cols = []
    return leaders.clean_columns(cols) if cols else list(leaders.STATUS_COLUMNS)


def _dict(v: LeaderSnapshot, with_rows: bool = False) -> dict:
    rows = json.loads(v.rows or '[]')
    d = {'id': v.id, 'valid_date': v.valid_date, 'note': v.note or '', 'saved_by': v.saved_by or '',
         'saved_at': v.saved_at.strftime('%Y-%m-%d %H:%M') if v.saved_at else '', 'count': len(rows),
         'columns': _cols_of(v)}
    return {**d, 'rows': rows} if with_rows else d


def save(valid_date: str, by: str = '', note: str = '', rows: list[dict] | None = None,
         columns: list[str] | None = None) -> dict:
    """지금 현황(또는 rows)을 유효일 버전으로 — 같은 유효일이 있으면 그 버전을 바꾼다.
    columns: 이 기준일에 보이는 칸 (안 주면 그 버전의 칸, 새 버전이면 columns_for — 전 버전 또는 오늘 기준 칸)."""
    valid_date = _check_date(valid_date)
    rows = current_rows(valid_date) if rows is None else rows
    cols = leaders.clean_columns(columns) if columns is not None else columns_for(valid_date)
    with db.SessionLocal() as s:
        v = s.scalar(select(LeaderSnapshot).where(LeaderSnapshot.valid_date == valid_date))
        if v is None:
            v = LeaderSnapshot(valid_date=valid_date)
            s.add(v)
        v.rows = json.dumps(rows, ensure_ascii=False)
        v.columns = json.dumps(cols, ensure_ascii=False)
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


# ── 기준일 편집 — 기준일을 먼저 고르고 그날 명단·칸을 고친다 ────────────────────

def rows_for(day: str) -> tuple[list[dict], str]:
    """기준일의 현황 → (줄, 어디서 왔나). 'version' = 그날 버전, 'from:YYYY-MM-DD' = 그 전 버전을 가져옴,
    'live' = 버전이 없어 지금 현황을 가져옴. 그날 버전이 없을 때 고치면 가져온 줄로 그날 버전을 만든다."""
    day = _check_date(day)
    v = get(day)
    if v is not None:
        return v['rows'], 'version'
    base = as_of(day)
    if base is not None:
        return [_with_tenure(r, day) for r in base['rows']], f"from:{base['valid_date']}"
    return current_rows(day), 'live'


def columns_for(day: str) -> list[str]:
    """기준일에 보이는 칸 — 그날 버전의 칸, 없으면 그 전 버전의 칸, 그것도 없으면 오늘 기준 칸.
    오늘은 늘 오늘 기준 칸(leaders.live_columns)."""
    if not day or day == date.today().isoformat():
        return leaders.live_columns()
    v = get(day) or as_of(day)
    return v['columns'] if v else leaders.live_columns()


def set_columns(day: str, columns: list[str], by: str = '') -> list[str]:
    """기준일의 칸을 바꾼다 — 오늘이면 오늘 기준 칸, 다른 날이면 그날 버전에 (버전이 없으면 가져온 명단으로 만든다).
    숨긴 칸의 값은 지우지 않는다 (다시 보이게 하면 그대로)."""
    cols = leaders.clean_columns(columns)
    if not day or day == date.today().isoformat():
        return leaders.set_live_columns(cols)
    rows, _ = rows_for(day)
    prev = get(day)
    save(day, by=by, note=prev['note'] if prev else '칸 바꿈', rows=rows, columns=cols)
    return cols


def rename_in_versions(old: str, new: str) -> None:
    """더한 칸 이름 바꾸기 — 모든 기준일 버전의 줄 값과 칸 목록을 새 이름으로."""
    with db.SessionLocal() as s:
        for v in s.scalars(select(LeaderSnapshot)):
            rows = json.loads(v.rows or '[]')
            hit = False
            for r in rows:
                if old in r:
                    r[new] = r.pop(old)
                    hit = True
            cols = _cols_of(v)
            if old in cols:
                v.columns = json.dumps([new if c == old else c for c in cols], ensure_ascii=False)
                hit = True
            if hit:
                v.rows = json.dumps(rows, ensure_ascii=False)
        s.commit()


def known_columns() -> list[str]:
    """지금까지 쓴 더한 칸 이름 — 오늘 기준 칸과 모든 버전 (칸 고르기에서 다시 고를 수 있게)."""
    names = list(leaders.custom_columns())
    with db.SessionLocal() as s:
        for v in s.scalars(select(LeaderSnapshot).order_by(LeaderSnapshot.valid_date)):
            for c in leaders.custom_columns(_cols_of(v)):
                if c not in names:
                    names.append(c)
    return names


def _with_tenure(r: dict, day: str) -> dict:
    start = r.get('보직 수행시작일') or ''
    return {**r, '보직 수행기간': leaders.tenure_years(start, today=date.fromisoformat(day)) if start else ''}


def _edit(day: str, by: str, change, note: str = '') -> dict:
    rows, src = rows_for(day)
    rows = [dict(r) for r in rows]
    change(rows)
    prev = get(day)
    return save(day, by=by, note=note or (prev['note'] if prev else '화면에서 고침'), rows=rows)


def row_key(r: dict) -> str:
    return str(r.get('person_id') or '') or str(r.get('사원번호') or '') or (f"name:{r.get('성명')}" if r.get('성명') else '')


# ── 줄 순서 ─────────────────────────────────────────────────────────

def move_keys(keys_in_order: list[str], picked, up: bool) -> list[str]:
    """고른 줄을 한 칸 위/아래로 — 고른 줄끼리는 순서를 지키고, 맨 위·맨 아래에서는 멈춘다."""
    out, picked = list(keys_in_order), {str(k) for k in picked or []}
    rng = range(1, len(out)) if up else range(len(out) - 2, -1, -1)
    for i in rng:
        j = i - 1 if up else i + 1
        if out[i] in picked and out[j] not in picked:
            out[i], out[j] = out[j], out[i]
    return out


def move(day: str, keys, up: bool, by: str = '') -> dict:
    """기준일 명단에서 고른 줄을 한 칸 위/아래로 (그날 버전이 없으면 가져온 명단으로 만든다)."""
    def change(rows):
        order = move_keys([row_key(r) for r in rows], keys, up)
        by_key = {row_key(r): r for r in rows}
        rows[:] = [by_key[k] for k in order]
    return _edit(day, by, change)


# ── 엑셀로 기준일 버전 덮어쓰기 ─────────────────────────────────────────

def read_upload(table: dict) -> dict:
    """올린 표(excel_import.parse_upload) → 기준일 버전에 넣을 줄. 사원번호(없으면 성명)로 사람을 찾는다.
    → {'rows', 'columns', 'matched', 'unmatched': [이름], 'ambiguous': [이름], 'skipped': 빈 줄 수}"""
    from services import store
    from services.db import Person
    headers = [leaders.column_of(h) for h in table.get('headers') or []]  # 바꾼 칸 이름으로 올려도 그 칸
    if '성명' not in headers and '사원번호' not in headers:
        raise ValueError('엑셀 첫 줄(제목)에 "성명" 이나 "사원번호" 칸이 있어야 합니다.')
    with db.SessionLocal() as s:
        people = list(s.scalars(select(Person)))
    by_sid = {p.source_id: p for p in people if p.source_id}
    by_name: dict[str, list] = {}
    for p in people:
        by_name.setdefault(p.name, []).append(p)
    rows, unmatched, ambiguous, skipped, matched = [], [], [], 0, 0
    for raw in table.get('rows') or []:
        r = {h: str(v if v is not None else '').strip() for h, v in zip(headers, raw) if h and not h.startswith('(제목 없음')}
        if not any(r.values()):
            skipped += 1
            continue
        if r.get('사원번호'):
            r['사원번호'] = store.norm_sid(r['사원번호'])
        if r.get('보직 수행시작일'):
            r['보직 수행시작일'] = leaders.norm_start_date(r['보직 수행시작일'])
        p = by_sid.get(r.get('사원번호') or '')
        if p is None and r.get('성명') and not r.get('사원번호'):
            cands = by_name.get(r['성명'], [])
            if len(cands) > 1:
                ambiguous.append(r['성명'])
            p = cands[0] if len(cands) == 1 else None
        if p is not None:
            matched += 1
            r.setdefault('성명', p.name)
            if not r.get('성명'):
                r['성명'] = p.name
        else:
            unmatched.append(r.get('성명') or r.get('사원번호') or '(이름 없음)')
        rows.append({**r, 'person_id': p.id if p else None, 'role': (p.role or '') if p else ''})
    cols = leaders.clean_columns([h for h in headers if h not in ('person_id', 'role', '상세')])
    return {'rows': rows, 'columns': cols, 'matched': matched, 'unmatched': unmatched, 'ambiguous': ambiguous,
            'skipped': skipped}


_CELL_SKIP = ('person_id', 'role', '보직 수행기간')


def _summary_of(r: dict) -> str:
    return ' · '.join(str(r.get(c)) for c in ('직책구분', '부서명', 'CL') if r.get(c))


def cell_changes(old_rows: list[dict], new_rows: list[dict], columns: list[str]) -> list[dict]:
    """지금 명단 → 올린 명단의 바뀜을 값 하나하나로 (components/change_review.py). 올린 칸(columns)만 비교한다 —
    엑셀에 없는 칸은 건드리지 않음. key: '<줄>|<칸>', 새 사람 '<줄>|__add', 빠지는 사람 '<줄>|__remove'."""
    from components.change_review import kind_of
    before = {row_key(r): r for r in old_rows or []}
    after = {row_key(r): r for r in new_rows or []}
    cols = [c for c in columns or [] if c not in _CELL_SKIP]
    out = []
    for k, r in after.items():
        if k not in before:
            out.append({'key': f'{k}|__add', 'kind': '새 사람', 'name': r.get('성명') or '', 'column': '(명단에 넣기)',
                        'old': '', 'new': _summary_of(r)})
            continue
        for c in cols:
            a, b = str(before[k].get(c) or '').strip(), str(r.get(c) or '').strip()
            if a != b:
                out.append({'key': f'{k}|{c}', 'kind': kind_of(a, b), 'name': r.get('성명') or before[k].get('성명') or '',
                            'column': c, 'old': a, 'new': b})
    for k, r in before.items():
        if k not in after:
            out.append({'key': f'{k}|__remove', 'kind': '빠지는 사람', 'name': r.get('성명') or '',
                        'column': '(명단에서 빼기)', 'old': _summary_of(r), 'new': ''})
    return out


def apply_changes(old_rows: list[dict], new_rows: list[dict], columns: list[str], skip=None) -> list[dict]:
    """고른 바뀜만 반영한 명단 — 순서는 올린 엑셀대로, 빼지 않기로 한 사람은 그 뒤에 원래 순서로."""
    skip = set(skip or [])
    before = {row_key(r): r for r in old_rows or []}
    cols = [c for c in columns or [] if c not in _CELL_SKIP]
    out, seen = [], set()
    for r in new_rows or []:
        k = row_key(r)
        seen.add(k)
        if k not in before:
            if f'{k}|__add' not in skip:
                out.append(dict(r))
            continue
        row = dict(before[k])
        for c in cols:
            if f'{k}|{c}' not in skip:
                row[c] = r.get(c, '')
        if not row.get('person_id') and r.get('person_id'):
            row['person_id'], row['role'] = r['person_id'], r.get('role', '')
        out.append(row)
    out += [dict(r) for k, r in before.items() if k not in seen and f'{k}|__remove' in skip]
    return out


def replace_from_upload(day: str, upload: dict, by: str = '', note: str = '엑셀 업로드', skip=None) -> dict:
    """기준일 버전을 올린 엑셀 내용으로 덮어쓴다 (명단·칸·순서 엑셀대로). skip: 반영에서 뺄 바뀜 key (cell_changes).
    엑셀에 없는 칸은 지금 값 그대로. 보직 수행기간은 기준일로 다시 계산."""
    day = _check_date(day)
    if not upload.get('rows'):
        raise ValueError('올린 엑셀에 명단이 없습니다.')
    current, _ = rows_for(day)
    rows = [_with_tenure(r, day) for r in apply_changes(current, upload['rows'], upload.get('columns'), skip)]
    if not rows:
        raise ValueError('반영하면 명단이 비게 됩니다 — 빠지는 사람 중 남길 사람을 체크 해제하세요.')
    return save(day, by=by, note=note, rows=rows, columns=upload.get('columns'))


def edit_cell(day: str, key: str, column: str, value: str, by: str = '') -> dict:
    """기준일 버전의 한 칸을 고친다 (그날 버전이 없으면 가져온 줄로 만든 뒤). 보직 수행기간은 시작일로 계산."""
    if column not in columns_for(day) or column in SKIP_COMPARE:
        raise ValueError(f'고칠 수 없는 칸입니다: {column}')
    value = str(value if value is not None else '').strip()
    if column == '보직 수행시작일':
        value = leaders.norm_start_date(value)

    def change(rows):
        for i, r in enumerate(rows):
            if row_key(r) == str(key):
                rows[i] = _with_tenure({**r, column: value}, day)
                return
        raise ValueError('그 사람이 이 기준일 명단에 없습니다.')
    return _edit(day, by, change)


def remove(day: str, keys: list, by: str = '') -> dict:
    """기준일 명단에서 뺀다 — 그날 버전에서만 빠지고 사람·다른 날짜 버전은 그대로."""
    keys = {str(k) for k in keys or []}
    return _edit(day, by, lambda rows: rows.__setitem__(slice(None), [r for r in rows if row_key(r) not in keys]))


def _row_of(person_id: int, day: str) -> dict | None:
    """명단에 넣을 줄 — 그날 이전 버전 중 가장 최근에 이 사람이 있던 줄, 없으면 이후 버전, 그래도 없으면 지금 현황."""
    vs = list_versions()
    before = [v for v in vs if v['valid_date'] <= day]
    after = sorted([v for v in vs if v['valid_date'] > day], key=lambda v: v['valid_date'])
    for v in before + after:
        for r in get(v['valid_date'])['rows']:
            if str(r.get('person_id')) == str(person_id):
                return _with_tenure(r, day)
    r = leaders.status_row(int(person_id))
    return _with_tenure(r, day) if r else None


def add(day: str, person_ids: list, by: str = '') -> dict:
    """기준일 명단에 사람을 넣는다 (이미 있으면 그대로)."""
    def change(rows):
        have = {row_key(r) for r in rows}
        for pid in person_ids or []:
            if str(pid) in have:
                continue
            r = _row_of(int(pid), day)
            if r is None:
                raise ValueError('사람을 찾을 수 없습니다.')
            rows.append(r)
            have.add(str(pid))
    return _edit(day, by, change)


def save_as(src_day: str, target: str, by: str = '', note: str = '') -> dict:
    """보고 있는 기준일(src_day — 비었거나 오늘이면 지금 명단)의 명단·칸을 다른 기준일(target) 버전으로 저장.
    target 에 버전이 있으면 덮어쓴다. 보직 수행기간은 target 날짜로 다시 센다. 원래 기준일 버전은 그대로."""
    target = _check_date(target)
    today = date.today().isoformat()
    src_live = not src_day or src_day[:10] == today
    if target == today and not src_live:
        raise ValueError('오늘 기준은 지금 명단 그대로입니다 — 오늘 명단은 오늘 기준 화면에서 고치세요.')
    if src_live:
        rows, cols = current_rows(target), leaders.live_columns()
    else:
        src, _ = rows_for(src_day)
        rows, cols = [_with_tenure(r, target) for r in src], columns_for(src_day)
    prev = get(target)
    return save(target, by=by, note=note or (prev['note'] if prev else ''), rows=rows, columns=cols)


def keep(day: str, by: str = '', note: str = '') -> dict:
    """보이는 그대로(가져온 줄이면 그 줄로) 기준일 버전을 저장."""
    rows, _ = rows_for(day)
    return save(day, by=by, note=note, rows=rows)


def _key(r: dict) -> str:
    return str(r.get('사원번호') or '') or f"id:{r.get('person_id')}"


def diff(old: list[dict], new: list[dict]) -> dict:
    """{'added': [줄], 'removed': [줄], 'changed': [{'name', 'key', 'cols': [(칸, 이전, 이후)]}]}"""
    before, after = {_key(r): r for r in old or []}, {_key(r): r for r in new or []}
    extra = [c for r in list(before.values()) + list(after.values()) for c in r
             if c not in leaders.STATUS_COLUMNS and c not in leaders._META]
    cols = [c for c in list(leaders.STATUS_COLUMNS) + list(dict.fromkeys(extra)) if c not in SKIP_COMPARE]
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
    if last is not None and not has_changes(diff(last['rows'], rows)) and last['columns'] == leaders.live_columns():
        return None  # 줄도 칸도 그대로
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
    cols = version.get('columns') or leaders.STATUS_COLUMNS  # 그 기준일에 보이던 칸
    ws.append([leaders.label(c) for c in cols])
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill('solid', fgColor='E8EEF7')
    for r in version['rows']:
        ws.append([r.get(c, '') for c in cols])
    for i, c in enumerate(cols, 1):
        ws.column_dimensions[get_column_letter(i)].width = max(8, min(30, len(c) * 2 + 2))
    ws.freeze_panes = 'A2'
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_filename(version: dict) -> str:
    """'(25-0101) 대외비_SAIT 리더급 현황.xlsx' — 날짜는 버전의 기준일 (내려받는 날이 아니라)."""
    return leaders.export_filename(version['valid_date'])
