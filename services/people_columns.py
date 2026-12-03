"""임원 목록의 열 고르기·엑셀 내보내기 — 기본 정보 + 엑셀로 올린 추가 항목·평가·주요 이력을 열로.

열 열쇠(key)
  기본 칸        'name', 'source_id', 'position', … (BASE)
  추가 항목      'attr:<항목 이름>'       (person_attributes)
  평가           'eval:<연도>:<종류>'      (person_evaluations — 등급)
  주요 이력      'highlights'             (person_highlights 를 줄마다 '날짜 내용')
"""
import io
from collections import defaultdict
from datetime import date

from sqlalchemy import select

from services import db, store
from services.db import PersonAttribute, PersonEvaluation, PersonHighlight

# (열쇠, 제목) — 앞의 DEFAULT 는 목록에 늘 보이는 열
BASE = [
    ('name', '성명'), ('source_id', '사번'), ('position', 'CL'), ('status', '재직상태'), ('grade_years', '연차'),
    ('age', '나이'), ('education', '최종학력'), ('hire_date', '입사일'), ('tenure', '근속'), ('org', '소속'),
    ('count', '기록'),
    ('assignment', '보직'), ('org_path', '조직 경로'), ('aliases', '별칭'), ('note', '메모'),
    ('birth_year', '출생연도'), ('promotion_date', '승격일'), ('employment_status', '재직상태(인사)'),
    ('last_at', '마지막 기록'), ('active', '추적'),
]
LABELS = dict(BASE)
DEFAULT = ['name', 'source_id', 'position', 'status', 'grade_years', 'age', 'education', 'hire_date', 'tenure',
           'org', 'count']


def catalog() -> list[dict]:
    """고를 수 있는 열 [{'label', 'value'}] — 기본 칸, 추가 항목, 평가(최근 연도 먼저), 주요 이력."""
    with db.SessionLocal() as s:
        attrs = sorted(set(s.scalars(select(PersonAttribute.name))))
        evals = sorted(set(s.execute(select(PersonEvaluation.year, PersonEvaluation.kind)).all()),
                       key=lambda x: (-x[0], x[1]))
        has_hl = s.scalar(select(PersonHighlight.id).limit(1)) is not None
    out = [{'label': label, 'value': key} for key, label in BASE if key not in DEFAULT]
    out += [{'label': f'[추가 항목] {a}', 'value': f'attr:{a}'} for a in attrs]
    out += [{'label': f'[평가] {y} {k}', 'value': f'eval:{y}:{k}'} for y, k in evals]
    if has_hl:
        out.append({'label': '[주요 이력]', 'value': 'highlights'})
    return out


def label(key: str) -> str:
    if key.startswith('attr:'):
        return key[5:]
    if key.startswith('eval:'):
        _, y, k = key.split(':', 2)
        return f'{y} {k}'
    if key == 'highlights':
        return '주요 이력'
    return LABELS.get(key, key)


def _extra(person_ids: list[int]) -> tuple[dict, dict, dict]:
    """사람별 (추가 항목 {이름: 값}, 평가 {(연도, 종류): 등급}, 주요 이력 [줄])."""
    attrs, evals, hls = defaultdict(dict), defaultdict(dict), defaultdict(list)
    if not person_ids:
        return attrs, evals, hls
    with db.SessionLocal() as s:
        for pid, name, value in s.execute(select(PersonAttribute.person_id, PersonAttribute.name, PersonAttribute.value)
                                          .where(PersonAttribute.person_id.in_(person_ids))):
            attrs[pid][name] = value or ''
        for pid, year, kind, grade in s.execute(select(PersonEvaluation.person_id, PersonEvaluation.year,
                                                       PersonEvaluation.kind, PersonEvaluation.grade)
                                                .where(PersonEvaluation.person_id.in_(person_ids))):
            evals[pid][(year, kind)] = grade or ''
        for pid, d, text in s.execute(select(PersonHighlight.person_id, PersonHighlight.date, PersonHighlight.text)
                                      .where(PersonHighlight.person_id.in_(person_ids))
                                      .order_by(PersonHighlight.person_id, PersonHighlight.sort, PersonHighlight.id)):
            hls[pid].append(f'{d} {text}'.strip())
    return attrs, evals, hls


def _status(p: dict) -> str:
    if p.get('status_manual'):  # 화면에서 직접 정한 재직상태 (People in SAIT 반영 전)
        return p['status_manual']
    if p['hr_state'] == 'former':
        return '퇴직·전출'
    return p['employment_status'] or ('재직' if p['hr_state'] == 'current' else '')


def values(people: list[dict], keys: list[str]) -> list[dict]:
    """사람마다 {열쇠: 보일 값(글자·숫자)}."""
    attrs, evals, hls = _extra([p['id'] for p in people])
    out = []
    for p in people:
        row = {}
        for k in keys:
            if k.startswith('attr:'):
                v = attrs[p['id']].get(k[5:], '')
            elif k.startswith('eval:'):
                _, y, kind = k.split(':', 2)
                v = evals[p['id']].get((int(y), kind), '') if y.isdigit() else ''
            elif k == 'highlights':
                v = '\n'.join(hls[p['id']])
            elif k == 'status':
                v = _status(p)
            elif k == 'aliases':
                v = ', '.join(p['aliases'])
            elif k == 'active':
                v = '추적' if p['active'] else '추적 중지'
            elif k == 'last_at':
                v = (p.get('last_at') or '')[:10]
            else:
                v = p.get(k, '')
            row[k] = '' if v is None else v
        out.append(row)
    return out


def export_filename(today: date | None = None) -> str:
    d = today or date.today()
    return f"({d:%y}-{d:%m%d}) 대외비_SAIT 임원 현황.xlsx"


def export_xlsx(people: list[dict], keys: list[str], detail_sheets: bool = False) -> bytes:
    """임원 목록 → 엑셀. keys 열 순서대로 '임원' 시트. detail_sheets 면 '평가'·'주요 이력' 시트도 (한 줄에 하나씩 —
    다시 엑셀 업로드로 고쳐 올리기 쉽게)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    wb = Workbook()
    ws = wb.active
    ws.title = '임원'
    ws.append([label(k) for k in keys])
    for row in values(people, keys):
        ws.append([row[k] for k in keys])
    for c in ws[1]:
        c.font = Font(bold=True)
    for i, k in enumerate(keys, 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = 40 if k in ('highlights', 'note', 'org_path') else 14
    for r in ws.iter_rows(min_row=2):
        for c in r:
            c.alignment = Alignment(wrap_text=True, vertical='top')
    ws.freeze_panes = 'B2'
    if detail_sheets:
        _, evals, _ = _extra([p['id'] for p in people])
        ev = wb.create_sheet('평가')
        ev.append(['사번', '성명', '연도', '평가 종류', '등급'])
        hl = wb.create_sheet('주요 이력')
        hl.append(['사번', '성명', '날짜', '내용'])
        with db.SessionLocal() as s:
            dates = defaultdict(list)
            for pid, d, text in s.execute(select(PersonHighlight.person_id, PersonHighlight.date, PersonHighlight.text)
                                          .where(PersonHighlight.person_id.in_([p['id'] for p in people] or [0]))
                                          .order_by(PersonHighlight.person_id, PersonHighlight.sort, PersonHighlight.id)):
                dates[pid].append((d or '', text))
        for p in people:
            for (y, k), g in sorted(evals[p['id']].items(), key=lambda x: (-x[0][0], x[0][1])):
                ev.append([p['source_id'], p['name'], y, k, g])
            for d, text in dates[p['id']]:
                hl.append([p['source_id'], p['name'], d, text])
        for sheet in (ev, hl):
            for c in sheet[1]:
                c.font = Font(bold=True)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def all_keys() -> list[str]:
    """내보내기 '모든 항목' — 기본 열 + 고를 수 있는 모든 열."""
    return DEFAULT + [o['value'] for o in catalog()]


def list_people(q: str = '', show_all: bool = False) -> list[dict]:
    """임원 목록 화면과 같은 사람들 (검색어·재직만/전체)."""
    return store.list_people(q or '', include_inactive=True, employed_only=not show_all, order='rank')


# ── 표에서 바로 고치기 ──────────────────────────────────────────────
# People in SAIT 에서 불러오는 칸(사번·재직상태·입사일·승격일·출생연도)과 계산값(나이·연차·근속)은 고치지 않는다 —
# 다음 불러오기 때 덮어써지기 때문. 고칠 수 있는 칸: 아래 기본 칸 + 추가 항목 + 평가 등급.
EDITABLE_BASE = ('position', 'org', 'assignment', 'aliases', 'note')


def editable(key: str) -> bool:
    """사번(source_id)은 비어 있는 사람만 채울 수 있다 — 칸은 열어 두고 저장할 때 이미 있는 사번은 건드리지 않는다."""
    return key in EDITABLE_BASE or key == 'source_id' or key.startswith(('attr:', 'eval:'))


def _norm(v) -> str:
    return str('' if v is None else v).strip()


def save_edits(rows: list[dict], keys: list[str], by: str = '') -> dict:
    """표에서 고친 행들 [{'id': 임원 id, 열쇠: 값}] → 지금 DB 값과 다른 칸만 반영. 임원마다 바뀐 내용을
    임원 기록(상태변경 — 기본 목록에는 안 보임)에 남긴다. → {'people': 바뀐 사람 수, 'cells': 바뀐 칸 수}"""
    from services import profile
    from services.db import PersonEvaluation
    keys = [k for k in keys if editable(k)]
    by_id = {int(r['id']): r for r in rows or [] if str(r.get('id') or '').isdigit()}
    people = [p for p in (store.get_person(i) for i in by_id) if p]
    current = dict(zip([p['id'] for p in people], values(people, keys)))
    n_people = n_cells = 0
    for p in people:
        row, now = by_id[p['id']], current[p['id']]
        diffs = [(k, _norm(now.get(k)), _norm(row.get(k))) for k in keys if k in row
                 and _norm(row.get(k)) != _norm(now.get(k))
                 and not (k == 'source_id' and _norm(now.get(k)))]  # 이미 있는 사번은 바꾸지 않는다
        if not diffs:
            continue
        base = {k: new for k, _, new in diffs if k in EDITABLE_BASE or (k == 'source_id' and new)}
        diffs = [d for d in diffs if d[0] != 'source_id' or d[2]]
        if base:
            store.update_person(p['id'], **base)
        with db.transaction() as s:
            for k, _, new in diffs:
                if k.startswith('attr:'):
                    name = k[5:]
                    if new:
                        profile.upsert_attribute(s, p['id'], name, new)
                    else:
                        for a in s.scalars(select(PersonAttribute).where(PersonAttribute.person_id == p['id'],
                                                                         PersonAttribute.name == name)):
                            s.delete(a)
                elif k.startswith('eval:'):
                    _, y, kind = k.split(':', 2)
                    if not y.isdigit():
                        continue
                    if new:
                        profile.upsert_evaluation(s, p['id'], int(y), kind, new[:50])
                    else:  # 등급을 지우면 메모가 없을 때만 평가 줄을 지운다
                        for e in s.scalars(select(PersonEvaluation).where(
                                PersonEvaluation.person_id == p['id'], PersonEvaluation.year == int(y),
                                PersonEvaluation.kind == kind)):
                            if e.note:
                                e.grade = ''
                            else:
                                s.delete(e)
        lines = [f"{label(k)}: {old or '(없음)'} → {new or '(없음)'}" for k, old, new in diffs]
        store.add_history(None, '임원 목록 표에서 수정\n' + '\n'.join(lines), '상태변경', author=by,
                          person_ids=[p['id']], title='임원 정보 수정')
        n_people += 1
        n_cells += len(diffs)
    return {'people': n_people, 'cells': n_cells}


# ── 저장한 보기 (열 조합에 이름을 붙여 두고 다시 쓰기) ───────────────

def _view_dict(v) -> dict:
    import json
    try:
        cols = json.loads(v.columns or '[]')
    except ValueError:
        cols = []
    return {'id': v.id, 'name': v.name, 'columns': [c for c in cols if isinstance(c, str)], 'owner_id': v.owner_id or '',
            'owner_name': v.owner_name or '', 'shared': bool(v.shared)}


def list_views(user_id: str) -> list[dict]:
    """내가 만든 보기 + 모두에게 공유된 보기 (이름 순)."""
    from sqlalchemy import or_
    from services.db import PeopleView
    with db.SessionLocal() as s:
        rows = s.scalars(select(PeopleView).where(or_(PeopleView.owner_id == (user_id or ''), PeopleView.shared.is_(True)))
                         .order_by(PeopleView.name, PeopleView.id))
        return [_view_dict(v) for v in rows]


def save_view(name: str, columns: list[str], user_id: str, user_name: str = '', shared: bool = False) -> dict:
    """현재 열로 보기 저장 — 내가 만든 같은 이름의 보기가 있으면 덮어쓴다."""
    import json
    from services.db import PeopleView
    name = (name or '').strip()[:100]
    if not name:
        raise ValueError('보기 이름을 적으세요.')
    cols = list(dict.fromkeys(c for c in columns or [] if isinstance(c, str) and c not in DEFAULT))
    if not cols:
        raise ValueError('추가한 열이 없습니다 — 열을 고른 뒤 저장하세요.')
    with db.transaction() as s:
        v = s.scalar(select(PeopleView).where(PeopleView.owner_id == (user_id or ''), PeopleView.name == name))
        if v is None:
            v = PeopleView(name=name, owner_id=user_id or '', owner_name=user_name or '')
            s.add(v)
        v.columns, v.shared = json.dumps(cols, ensure_ascii=False), bool(shared)
        s.flush()
        return _view_dict(v)


def delete_view(view_id: int, user_id: str) -> None:
    """내가 만든 보기만 지울 수 있다."""
    from services.db import PeopleView
    with db.transaction() as s:
        v = s.get(PeopleView, int(view_id))
        if v is None:
            return
        if (v.owner_id or '') != (user_id or ''):
            raise ValueError('다른 사람이 만든 보기는 지울 수 없습니다.')
        s.delete(v)
