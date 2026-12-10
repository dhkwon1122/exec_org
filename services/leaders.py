"""리더급 — 목록·직접 추가·리더십진단·엑셀 내보내기. 불러오기는 services/leader_sync.py.
리더는 people 표의 role='leader' 라 기록·경력·평가·주요 이력은 임원과 같은 함수(store·profile)를 쓴다."""
import io
import json
import re
import unicodedata
from datetime import date

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy import select

from services import db, profile, store
from services.db import Person, PersonLeadership
from services.leader_codes import EXEC, GENERAL, NO_POST, detail_rank, norm_kind, norm_title, rank
from services.leader_sync import LEADERSHIP_DIMS

OTHERS = '타인평균'  # 리더십진단 요약에 쓰는 평가자 그룹 (동료+상사+부서원 평균)
# 리더급 현황 칸 — 불러온 값(Person.leader_info, services/leader_sync.py)에 화면에서 고친 값(leader_manual)을 덮는다
STATUS_COLUMNS = ['사원번호', 'Platform', '그룹', '부서명', '과제/파트명', '성명', 'CL', 'Knox ID', '구분', '직책구분',
                  '보직구분', '보직상세', '과제구분', '과제명', '보직 수행시작일', '보직 수행기간',
                  '부서원 수', '직책 수행시작일', '직책 수행기간']
# 처음부터 보이지 않는 기본 칸 — 칸 고르기에서 켜면 보인다 (구분: People in SAIT 근무형태, 값은 계속 불러온다)
DEFAULT_HIDDEN = ('구분',)
DEFAULT_COLUMNS = [c for c in STATUS_COLUMNS if c not in DEFAULT_HIDDEN]
# 예전 칸(보직장 O·장 표시 O) → 보직구분·보직상세로 바뀜 — 저장해 둔 칸 목록에 있으면 바꿔 보여 준다
OLD_POST_COLUMNS = ('보직장', '플랫폼장/팀장', '그룹장/PL', 'PM/파트장')
# 사번으로 People in SAIT 에서 읽는 칸 — 표·엑셀 업로드로 고치지 않는다 (고친 값이 있어도 무시)
FROM_DB = ('Platform', '그룹', '부서명', '부서원 수', '보직 수행기간')  # 보직 수행기간은 시작일로 계산
# 비우면 빈칸으로 저장하는 불러온 칸 — 자동 값으로는 ✎ 의 'People in SAIT에서 불러오기'(reset_person_status)
BLANKABLE = ('부서원 수',)
# 계산하는 칸 — 고칠 수 없다 (보직 수행시작일을 고치면 따라 바뀐다)
COMPUTED = ('보직 수행기간', '직책 수행기간')


# ── 보이는 칸 (오늘 기준) — 기본 칸을 숨기거나 칸을 더한다. 기준일 버전은 저마다 칸 목록을 가진다(leader_versions) ──
_COLUMNS_FILE = 'leader_columns.json'
_META = {'id', 'role', 'former', 'edited', '_order', 'person_id'}


def _columns_path() -> str:
    import os
    return os.path.join(db.DATA_DIR, _COLUMNS_FILE)


def clean_columns(cols) -> list[str]:
    """칸 목록 정리 — 이름 앞뒤 공백·중복·빈 이름을 빼고, 성명 칸은 늘 남긴다."""
    out = []
    for c in cols or []:
        c = str(c or '').strip()[:40]
        if c and c not in out and c not in _META and not c.startswith('_') and c != '상세':
            out.append(c)
    if '성명' not in out:
        out.insert(0, '성명')
    return out


_ORDER_FILE = 'leader_order.json'


def _read_order() -> dict:
    import os
    try:
        with open(os.path.join(db.DATA_DIR, _ORDER_FILE), encoding='utf-8') as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def _order_day(day: str | None) -> str:
    return (day or '')[:10] or date.today().isoformat()


def live_order(day: str | None = None) -> list[int]:
    """기준일(비면 오늘) 명단에서 사람이 정한 줄 순서 (사람 id). 없으면 [] — 조직 편제 순.
    순서는 기준일마다 저장하고, 그날 저장한 것이 없으면 그 전에 마지막으로 저장한 기준일의 순서를 쓴다
    (예전 파일의 'order' 는 가장 처음 기준일 순서로)."""
    cfg, d = _read_order(), _order_day(day)
    orders = cfg.get('orders') if isinstance(cfg.get('orders'), dict) else {}
    past = [k for k in orders if k <= d]
    raw = orders[max(past)] if past else cfg.get('order')
    try:
        return [int(x) for x in raw or []]
    except (ValueError, TypeError):
        return []


def order_days() -> list[str]:
    """순서를 저장해 둔 기준일 (오름차순)."""
    orders = _read_order().get('orders')
    return sorted(orders) if isinstance(orders, dict) else []


def set_live_order(ids: list[int], day: str | None = None) -> None:
    """그 기준일(비면 오늘)부터 쓸 순서를 저장 — 다음에 순서를 저장한 기준일 전까지 이어진다. [] 면 편제 순."""
    import os
    cfg = _read_order()
    orders = cfg.get('orders') if isinstance(cfg.get('orders'), dict) else {}
    orders[_order_day(day)] = [int(i) for i in ids]
    cfg['orders'] = orders
    os.makedirs(db.DATA_DIR, exist_ok=True)
    with open(os.path.join(db.DATA_DIR, _ORDER_FILE), 'w', encoding='utf-8') as f:
        json.dump(cfg, f)


def move(person_ids, up: bool, day: str | None = None) -> None:
    """명단에서 고른 사람을 한 칸 위/아래로 — 그 기준일(비면 오늘)에 보이는 순서 전체를 그 기준일 순서로 기억한다
    (새로 들어온 사람은 맨 아래)."""
    from services import leader_terms
    from services.leader_versions import move_keys
    leader_terms.ensure()
    keys = [str(r['id']) for r in leader_terms.roster(day, include_former=True)]
    known = live_order(day)
    keys += [str(i) for i in known if str(i) not in keys]  # 그날 명단에 없는 사람의 자리도 지킨다
    set_live_order([int(k) for k in move_keys(keys, person_ids, up)], day)


def reset_order(day: str | None = None) -> None:
    """그 기준일(비면 오늘)부터 사람이 정한 순서를 풀고 조직 편제 순으로 (다음에 순서를 저장한 기준일 전까지)."""
    set_live_order([], day)


def _read_cfg() -> dict:
    try:
        with open(_columns_path(), encoding='utf-8') as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_cfg(cfg: dict) -> None:
    import os
    os.makedirs(db.DATA_DIR, exist_ok=True)
    with open(_columns_path(), 'w', encoding='utf-8') as f:
        json.dump(cfg, f, ensure_ascii=False)


def live_columns() -> list[str]:
    """오늘 기준 화면의 칸 (저장한 적 없으면 DEFAULT_COLUMNS). 예전 보직장·장 표시 칸은 보직구분·보직상세로.
    예전에 저장한 칸 목록에서는 DEFAULT_HIDDEN 칸을 한 번 뺀다 — 그 뒤 다시 켜면 그대로 둔다."""
    cfg = _read_cfg()
    cols = cfg.get('columns')
    if not (isinstance(cols, list) and cols):
        return list(DEFAULT_COLUMNS)
    if not cfg.get('hidden_defaults'):
        cols = [c for c in cols if c not in DEFAULT_HIDDEN] or list(DEFAULT_COLUMNS)
        cfg.update(columns=cols, hidden_defaults=True)
        _write_cfg(cfg)
    out = []
    for c in cols:
        if c in OLD_POST_COLUMNS:
            out += [x for x in ('보직구분', '보직상세') if x not in cols]
        else:
            out.append(c)
    return clean_columns(out)


def set_live_columns(cols) -> list[str]:
    cols = clean_columns(cols)
    cfg = _read_cfg()
    cfg['columns'], cfg['hidden_defaults'] = cols, True
    _write_cfg(cfg)
    return cols


# ── 칸 이름 — 기본 칸은 보이는 이름만 바꾸고(속은 그대로), 더한 칸은 이름 자체를 바꾼다 ──────────

def labels() -> dict[str, str]:
    """기본 칸의 보이는 이름 {원래 이름: 바꾼 이름}."""
    v = _read_cfg().get('labels')
    return {k: str(x) for k, x in v.items() if k in STATUS_COLUMNS and x} if isinstance(v, dict) else {}


def label(column: str) -> str:
    return labels().get(column, column)


def column_of(name: str) -> str:
    """보이는 이름(또는 원래 이름) → 칸 열쇠 — 엑셀 머리글을 읽을 때."""
    name = str(name or '').strip()
    back = {v: k for k, v in labels().items()}
    return back.get(name, name)


def rename_column(old: str, new: str) -> str:
    """칸 이름 바꾸기 → 바뀐 칸 열쇠. 기본 칸은 보이는 이름만(원래 이름으로 되돌리면 지움), 더한 칸은 오늘 값·모든
    기준일 버전의 값과 칸 목록까지 새 이름으로 옮긴다."""
    old, new = str(old or '').strip(), str(new or '').strip()[:40]
    if not old or not new:
        raise ValueError('바꿀 칸과 새 이름을 적으세요.')
    if new in _META or new.startswith('_') or new == '상세':
        raise ValueError(f'"{new}" 은(는) 칸 이름으로 쓸 수 없습니다.')
    taken = set(STATUS_COLUMNS) | set(labels().values()) | set(_all_custom())
    if old in STATUS_COLUMNS:
        if new != old and new != label(old) and new in taken:
            raise ValueError(f'"{new}" 칸이 이미 있습니다.')
        cfg = _read_cfg()
        lab = dict(labels())
        if new == old:
            lab.pop(old, None)
        else:
            lab[old] = new
        cfg['labels'] = lab
        _write_cfg(cfg)
        return old
    if old not in _all_custom():
        raise ValueError(f'"{old}" 칸을 찾을 수 없습니다.')
    if new == old:
        return old
    if new in taken:
        raise ValueError(f'"{new}" 칸이 이미 있습니다 — 다른 이름을 쓰세요.')
    with db.SessionLocal() as s:  # 오늘 값 (사람마다 고친 값)
        for p in s.scalars(select(Person).where(Person.leader_manual != '')):
            m = _loads(p.leader_manual)
            if old in m:
                m[new] = m.pop(old)
                p.leader_manual = json.dumps(m, ensure_ascii=False)
        s.commit()
    set_live_columns([new if c == old else c for c in live_columns()])
    from services import leader_terms, leader_versions
    leader_versions.rename_in_versions(old, new)
    leader_terms.rename_value(old, new)
    return new


def _all_custom() -> list[str]:
    from services import leader_versions
    return leader_versions.known_columns()


def custom_columns(cols=None) -> list[str]:
    """더한 칸 (기본 칸이 아닌 것)."""
    return [c for c in (live_columns() if cols is None else cols) if c not in STATUS_COLUMNS]


def norm_start_date(v) -> str:
    """보직 수행시작일 → 'YYYY-MM-DD' (2023.3.1 · 20230301 · 2023/3/1 · 2023-03 → 2023-03-01). 못 읽으면 그대로."""
    s = str(v if v is not None else '').strip()
    m = re.fullmatch(r'(\d{4})(\d{2})(\d{2})', s) or \
        re.fullmatch(r'(\d{4})\s*[.\-/년]\s*(\d{1,2})\s*(?:[.\-/월]\s*(\d{1,2})?\s*일?)?\.?', s)
    if not m:
        return s
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return s


def tenure_years(start: str, today: date | None = None) -> str:
    """보직 수행기간 — 시작일부터 오늘까지 '3.2년' (소수 첫째 자리). 시작일을 못 읽으면 빈 칸."""
    try:
        d = date.fromisoformat(norm_start_date(start))
    except ValueError:
        return ''
    days = ((today or date.today()) - d).days
    return f'{max(days, 0) / 365:.1f}년'


def _loads(raw) -> dict:
    try:
        v = json.loads(raw or '{}')
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def _status_of(p: Person, hide_count: bool = True) -> tuple[dict, set]:
    """→ (현황 칸 값, 화면에서 고친 칸 이름). hide_count=False 면 보직이 없어도 부서원 수를 남긴다 (기간으로 보직을
    정하는 leader_terms.row_for 가 그 보직으로 다시 판단)."""
    info, manual = _loads(p.leader_info), _loads(p.leader_manual)
    base = {'사원번호': p.source_id or '', '성명': p.name, 'CL': p.position or '', '부서명': p.org or '',
            '직책구분': EXEC if p.role != 'leader' else GENERAL, '보직구분': NO_POST}
    def pick(c):
        if c in manual and c not in COMPUTED:  # 고친 값이 앞선다 — People in SAIT 에서 읽는 칸도
            return manual[c]
        return info.get(c) or base.get(c, '')
    row = {c: str(pick(c) or '') for c in STATUS_COLUMNS}
    for c, v in manual.items():  # 더한 칸 (화면에서 적은 값 — 숨겨도 남는다)
        if c not in STATUS_COLUMNS and c not in _META and not c.startswith('_'):
            row[c] = str(v or '')
    if p.role != 'leader' and p.exec_manual and '직책구분' not in manual:  # 직접 임원으로 올림 — 원천은 아직 리더
        row['직책구분'] = EXEC
    row['직책구분'] = norm_title(row['직책구분']) or GENERAL
    row['보직구분'] = norm_kind(row['보직구분']) or NO_POST  # 예전 이름으로 저장한 코드 값도 지금 이름으로
    if hide_count and row['보직구분'] == NO_POST:  # 보직이 없으면(해제 포함) 부서원 수를 보이지 않는다
        row['부서원 수'] = ''
    row['보직 수행시작일'] = norm_start_date(row['보직 수행시작일'])
    row['보직 수행기간'] = tenure_years(row['보직 수행시작일']) if row['보직 수행시작일'] else ''
    return row, {c for c in manual if c not in COMPUTED and not c.startswith('_')}


_ORDER_CACHE: dict = {}


def _list(raw) -> list:
    try:
        v = json.loads(raw or '[]')
    except ValueError:
        return []
    return v if isinstance(v, list) else []



def org_order_map() -> dict[str, list]:
    """조직 건제 순 열쇠 (마지막으로 불러온 People in SAIT 조직코드) — 'dep:'·'name:'·'sid:' → 열쇠.
    DB 마다 한 번 읽어 두고, 불러오면(clear_org_order) 다시 읽는다."""
    from services.db import LeaderOrgOrder
    key = id(db.engine)
    if key not in _ORDER_CACHE:
        with db.SessionLocal() as s:
            _ORDER_CACHE.clear()
            _ORDER_CACHE[key] = {r.key: _list(r.order) for r in s.scalars(select(LeaderOrgOrder))}
    return _ORDER_CACHE[key]


def clear_org_order() -> None:
    _ORDER_CACHE.clear()


def org_order(dep_id: str = '', org: str = '', sid: str = '', fallback=None) -> list:
    """조직 건제 순 열쇠 — 맡은 조직(dep_id → 조직 이름), 없으면 그 사람 소속 조직(사번). 불러온 적이 없으면 fallback
    (예전에 남긴 열쇠)."""
    m = org_order_map()
    if not m:
        return fallback or []
    for k in (f'dep:{dep_id}' if dep_id else '', f'name:{org}' if org else '', f'sid:{sid}' if sid else ''):
        if k and m.get(k):
            return m[k]
    return []


def org_members(levels) -> str | None:
    """조직 부서원 전체 수(하위 조직·조직장 포함, 마지막으로 불러온 People in SAIT 기준) — levels 는 리더 DB 의
    [Platform, 그룹, 과제/파트명]. 적힌 가장 아래 단계 조직의 수(경로로, 못 찾으면 이름이 하나뿐인 조직으로).
    모르면 None."""
    lv = [str(x or '').strip() for x in levels]
    while lv and not lv[-1]:
        lv.pop()
    if not lv:
        return None
    m = org_order_map()
    hit = m.get('count:' + '>'.join(lv)) or m.get(f'count:name:{lv[-1]}')
    return str(hit[0]) if hit else None


def sort_key(r: dict) -> tuple:
    """명단 정렬 — 조직 건제 순(People in SAIT 팀/리더 참조의 조직코드 오름차순 — 보직이면 맡은 조직, 아니면 소속 조직;
    조직을 모르는 임원은 맨 위, 그 밖은 맨 아래), 한 조직 안에서는 보직상세 순(10 원장 … 61 PM(비공식), 보직 없으면 뒤)
    → 직책구분 → 성명."""
    order = r.get('_order') or []
    group = 0 if order else (-1 if r.get('직책구분') == EXEC else 1)
    return (r.get('former', False), group, order, detail_rank(r.get('보직상세'), r.get('보직구분')),
            rank(r.get('직책구분'), 3.5), r.get('성명', ''))


def list_status(query: str = '', include_former: bool = False, raw: bool = False) -> list[dict]:
    """리더급 현황 — 리더 + 지금 임원. 행마다 STATUS_COLUMNS 칸과 id·role·former·edited(고친 칸).
    오늘 맡은 보직·직책 기간이 있는 사람은 그 기간으로 계산한 칸(leader_terms.roster_row)으로 — raw 면 사람에게 붙은 값만.
    조직코드 순(맡은 조직, 없으면 소속 조직의 팀/리더 참조 조직코드), 한 조직 안에서는 보직상세 → 직책구분 → 성명 (sort_key).
    조직을 모르는 임원은 맨 위, 그 밖의 사람은 맨 아래."""
    words = [w.lower() for w in store.search_terms(query or '')]
    with db.SessionLocal() as s:
        people = list(s.scalars(select(Person).where(Person.active.is_(True) | (Person.role == 'leader'))))
    today = {}
    if not raw:
        from services import leader_terms
        today = {r['id']: r for r in leader_terms.roster(date.today().isoformat())}
    out = []
    for p in people:
        leader = p.role == 'leader'
        former = (p.hr_state or '') == 'former'
        if not leader and (former or not p.active):  # 임원은 지금 재직 중인 사람만
            continue
        if leader and former and not include_former:
            continue
        row, edited = _status_of(p)
        if p.id in today:
            row = {c: v for c, v in today[p.id].items() if c not in _META and not c.startswith('_')}
            edited = set(today[p.id]['edited'])
        if words and not all(any(w in str(v).lower() for v in row.values()) or w in (p.note or '').lower()
                             for w in words):
            continue
        out.append({**row, 'id': p.id, 'role': p.role or '', 'former': former, 'edited': sorted(edited),
                    '_order': (today[p.id]['_order'] if p.id in today else
                               org_order(sid=p.source_id or '', fallback=_loads(p.leader_info).get('_order')))})

    out = sorted(out, key=sort_key)
    pos = {pid: i for i, pid in enumerate(live_order())}
    if pos:  # 사람이 정한 순서가 있으면 그대로, 그 뒤에 새로 들어온 사람(편제 순)
        out = sorted(out, key=lambda r: (r['former'], r['id'] not in pos, pos.get(r['id'], 0)))
    return out


def save_status(person_id: int, column: str, value: str) -> None:
    """현황 칸 하나를 고친다 (오늘 기준) — 그 사람이 오늘 맡은 보직·직책 기간이 있으면 사람 칸(사번·성명·CL 등) 말고는
    그 기간에 (services/leader_terms.set_cell), 없으면 사람에게. 엑셀 올리기 등 오늘 명단을 고치는 곳이 모두 이리로."""
    from services import leader_terms
    if column not in leader_terms.PERSON_COLS and leader_terms.covering(person_id):
        if column not in STATUS_COLUMNS and column not in custom_columns():
            raise ValueError(f'없는 칸입니다: {column}')
        leader_terms.set_cell(None, person_id, column, value)
        return
    save_person_status(person_id, column, value)


def save_person_status(person_id: int, column: str, value: str) -> None:
    """현황 칸 하나를 사람에게 — 불러온 값과 같아지면 고친 표시를 지운다. 불러오기를 다시 해도 고친 값이 앞선다."""
    if column not in STATUS_COLUMNS and column not in custom_columns():
        raise ValueError(f'없는 칸입니다: {column}')
    if column in COMPUTED:
        raise ValueError(f'{column} 은(는) 보직 수행시작일로 계산하는 칸이라 고칠 수 없습니다.')
    value = str(value if value is not None else '').strip()
    if column == '보직 수행시작일':
        value = norm_start_date(value)
    with db.SessionLocal() as s:
        p = s.get(Person, person_id)
        if p is None:
            raise ValueError('사람을 찾을 수 없습니다.')
        manual = _loads(p.leader_manual)
        synced = str(_loads(p.leader_info).get(column, '') or '')
        if value == synced and (value or column not in BLANKABLE) or \
                (column in FROM_DB and column not in BLANKABLE and not value):  # People in SAIT 칸을 비우면 SAIT 값으로
            manual.pop(column, None)
        else:
            manual[column] = value
        p.leader_manual = json.dumps(manual, ensure_ascii=False) if manual else ''
        s.commit()


def reset_person_status(person_id: int, column: str) -> None:
    """고친 값(비운 것 포함)을 지워 자동 값으로 — 부서원 수는 리더 DB 의 과제/파트명 조직 인원(People in SAIT 기준)."""
    with db.SessionLocal() as s:
        p = s.get(Person, person_id)
        if p is None:
            raise ValueError('사람을 찾을 수 없습니다.')
        manual = _loads(p.leader_manual)
        manual.pop(column, None)
        p.leader_manual = json.dumps(manual, ensure_ascii=False) if manual else ''
        s.commit()


def list_leaders(query: str = '', include_former: bool = False) -> list[dict]:
    """리더 목록 + 최근 평가·리더십진단 요약. 지난 리더(직책자 목록에서 빠짐)·추적 중지는 include_former 일 때만."""
    rows = store.list_people(query, include_inactive=include_former, role='leader', order='recent')
    if not include_former:
        rows = [r for r in rows if r['hr_state'] != 'former']
    ids = [r['id'] for r in rows]
    evals, lead = _latest_evals(ids), _latest_leadership(ids)
    for r in rows:
        r['eval'] = evals.get(r['id'], '')
        r['leadership'] = lead.get(r['id'], '')
        r['former'] = r['hr_state'] == 'former'
    return sorted(rows, key=lambda r: (r['former'], r['org_path'] or r['org'], r['name']))


def _latest_evals(ids: list[int]) -> dict[int, str]:
    """사람별 가장 최근 연도의 평가 — '2026 연봉등급 가 · 2025 하반기업적 EM' 처럼 종류마다 최근 것."""
    if not ids:
        return {}
    from services.db import PersonEvaluation
    best: dict[int, dict[str, tuple]] = {}
    with db.SessionLocal() as s:
        for e in s.scalars(select(PersonEvaluation).where(PersonEvaluation.person_id.in_(ids))):
            cur = best.setdefault(e.person_id, {}).get(e.kind)
            if (e.grade or '').strip() and (cur is None or e.year > cur[0]):
                best[e.person_id][e.kind] = (e.year, e.grade)
    return {pid: ' · '.join(f'{y} {k} {g}' for k, (y, g) in sorted(kinds.items(), key=lambda x: -x[1][0]))
            for pid, kinds in best.items()}


def _avg(scores: dict) -> float | None:
    vals = [v for k, v in scores.items() if k != '저해행동' and isinstance(v, (int, float))]
    return round(sum(vals) / len(vals), 2) if vals else None


def _latest_leadership(ids: list[int]) -> dict[int, str]:
    """사람별 가장 최근 리더십진단의 타인평균(저해행동 뺀 역량 평균) — '2025 3.85'."""
    out: dict[int, tuple] = {}
    for pid, year, group, scores in _leadership_rows(ids):
        if group == OTHERS and (pid not in out or year > out[pid][0]):
            avg = _avg(scores)
            if avg is not None:
                out[pid] = (year, avg)
    return {pid: f'{y} {a:.2f}' for pid, (y, a) in out.items()}


def _leadership_rows(ids: list[int]):
    if not ids:
        return []
    with db.SessionLocal() as s:
        rows = s.execute(select(PersonLeadership.person_id, PersonLeadership.year, PersonLeadership.evaluator_group,
                                PersonLeadership.scores).where(PersonLeadership.person_id.in_(ids))).all()
    out = []
    for pid, year, group, raw in rows:
        try:
            scores = json.loads(raw or '{}')
        except ValueError:
            scores = {}
        out.append((pid, year, group or '', scores if isinstance(scores, dict) else {}))
    return out


GROUP_ORDER = ['본인', '상사', '동료', '부서원', OTHERS]


def leadership(person_id: int) -> list[dict]:
    """이 사람의 리더십진단 — 최근 연도 먼저, 연도 안에서는 평가자 그룹 순. [{'year','group','scores','avg'}]"""
    rows = [{'year': y, 'group': g, 'scores': sc, 'avg': _avg(sc)} for _, y, g, sc in _leadership_rows([person_id])]
    order = {g: i for i, g in enumerate(GROUP_ORDER)}
    return sorted(rows, key=lambda r: (-r['year'], order.get(r['group'], len(order)), r['group']))


def add_leader(name: str, assignment: str = '', org: str = '', source_id: str = '', position: str = '') -> dict:
    """직접 추가 — 사번을 넣으면 다음 불러오기 때 인사 정보 빈 칸·경력·평가·리더십진단이 채워진다."""
    p = store.create_person(name, position=position, org=org, role='leader', assignment=assignment,
                            source_id=source_id)
    if p['source_id']:  # 지웠던 사번을 다시 넣으면 제외를 푼다
        from services.db import LeaderExclusion
        with db.SessionLocal() as s:
            x = s.get(LeaderExclusion, p['source_id'])
            if x is not None:
                s.delete(x)
                s.commit()
    if p['source_id']:  # 사번이 있으면 Platform·그룹·부서명 등 현황 칸을 바로 (8자리로 맞춘 사번)
        from services import leader_sync
        leader_sync.refresh_status([p['source_id']])
    return p


def delete_leaders(person_ids: list[int], by: str = '', trash_orphans: bool = False) -> dict:
    """리더 명단에서 지운다 → {'deleted': [이름], 'blocked': [(이름, 이유)], 'execs': [이름]}.
    임원은 지우지 않는다(임원 화면에서). People in SAIT 사번이 있는 리더는 다음 불러오기에서 다시 생기지 않게
    사번을 제외 목록에 남긴다. 그 사람에게만 걸린 동향이 있으면 지우지 않는다(store.delete_person)."""
    from services.db import LeaderExclusion
    out = {'deleted': [], 'blocked': [], 'execs': []}
    for pid in person_ids or []:
        p = store.get_person(int(pid))
        if p is None:
            continue
        if p['role'] != 'leader':
            out['execs'].append(p['name'])
            continue
        try:
            store.delete_person(p['id'], trash_orphans=trash_orphans, by=by)
        except ValueError as e:
            out['blocked'].append((p['name'], str(e).replace('이 임원에게만', '이 사람에게만')))
            continue
        if p['source_id']:
            with db.SessionLocal() as s:
                if s.get(LeaderExclusion, p['source_id']) is None:
                    s.add(LeaderExclusion(source_id=p['source_id'], name=p['name'], excluded_by=by or ''))
                    s.commit()
        out['deleted'].append(p['name'])
    return out


def remove_from_roster(person_ids: list[int], by: str = '') -> dict:
    """리더 명단(오늘 기준)에서 뺀다 — 사람은 지우지 않고 '지난 리더'로 둔다(기록·경력·평가·지난 버전 그대로).
    다시 불러와도 명단에 돌아오지 않게 사번을 제외 목록에 남긴다. 되돌리기는 restore_to_roster.
    → {'removed': [이름], 'execs': [이름]} (임원은 임원 화면에서)"""
    from services.db import LeaderExclusion
    out = {'removed': [], 'execs': []}
    with db.SessionLocal() as s:
        for pid in person_ids or []:
            p = s.get(Person, int(pid))
            if p is None:
                continue
            if p.role != 'leader':
                out['execs'].append(p.name)
                continue
            p.hr_state = 'former'
            if p.source_id and s.get(LeaderExclusion, p.source_id) is None:
                s.add(LeaderExclusion(source_id=p.source_id, name=p.name, excluded_by=by or ''))
            out['removed'].append(p.name)
        s.commit()
    return out


def restore_to_roster(person_ids: list[int]) -> list[str]:
    """명단에서 뺀(지난) 리더를 다시 명단으로 — 제외 목록에서도 푼다. 되돌린 이름."""
    from services.db import LeaderExclusion
    done = []
    with db.SessionLocal() as s:
        for pid in person_ids or []:
            p = s.get(Person, int(pid))
            if p is None or p.role != 'leader' or p.hr_state != 'former':
                continue
            p.hr_state, p.active = ('current' if p.source_id else ''), True
            if p.source_id:
                x = s.get(LeaderExclusion, p.source_id)
                if x is not None:
                    s.delete(x)
            done.append(p.name)
        s.commit()
    return done


def status_row(person_id: int) -> dict | None:
    """한 사람의 지금 현황 줄 (명단에서 빠졌어도)."""
    with db.SessionLocal() as s:
        p = s.get(Person, person_id)
        if p is None:
            return None
        row, _ = _status_of(p)
        return {**row, 'person_id': p.id, 'role': p.role or ''}


def sait_values(person_id: int) -> dict:
    """People in SAIT 에서 읽은 칸 값 (고친 값과 상관없이) — 고치기 칸에 'SAIT 값' 으로 보여 준다."""
    with db.SessionLocal() as s:
        p = s.get(Person, person_id)
        info = _loads(p.leader_info) if p else {}
    return {c: str(info.get(c) or '') for c in FROM_DB if c not in COMPUTED}


def person_for_sait(sid: str, name: str, position: str = '', org: str = '', on_roster: bool = True) -> tuple[int, str]:
    """People in SAIT 에서 고른 사람 → (사람 id, 한 일). 이미 있으면 그 사람 (지난 리더면 on_roster 일 때 명단으로 되돌림),
    없으면 리더로 새로 넣는다 — on_roster=False(지난·앞 기준일에만 넣을 때)면 오늘 명단에는 넣지 않고 '지난 리더'로."""
    from services import store
    sid = store.norm_sid(sid)
    with db.SessionLocal() as s:
        p = s.scalar(select(Person).where(Person.source_id == sid))
        pid, role, state = (p.id, p.role, p.hr_state) if p else (None, '', '')
    if pid is not None:
        if role == 'leader' and state == 'former' and on_roster:
            restore_to_roster([pid])
            return pid, '명단으로 되돌림'
        return pid, '이미 있음'
    p = add_leader(name or sid, org=org, source_id=sid, position=position)  # 현황 칸도 사번으로 바로 채운다
    if not on_roster:
        with db.SessionLocal() as s:
            s.get(Person, p['id']).hr_state = 'former'
            s.commit()
    return p['id'], '새로 넣음'


def people_choices() -> list[dict]:
    """명단에 넣을 수 있는 사람 — 리더(지난 리더 포함)와 임원. [{'id', 'label'}]"""
    with db.SessionLocal() as s:
        people = list(s.scalars(select(Person).where((Person.role == 'leader') | Person.active.is_(True))))
    out = []
    for p in sorted(people, key=lambda x: x.name):
        kind = ('지난 리더' if p.hr_state == 'former' else '리더') if p.role == 'leader' else '임원'
        out.append({'id': p.id, 'label': f"{p.name} {p.position or ''} · {kind}".replace('  ', ' ')
                    + (f' · {p.source_id}' if p.source_id else '')})
    return out


def excluded_sids() -> set[str]:
    from services.db import LeaderExclusion
    with db.SessionLocal() as s:
        return set(s.scalars(select(LeaderExclusion.source_id)))


def is_leader(person_id: int) -> bool:
    with db.SessionLocal() as s:
        return s.scalar(select(Person.role).where(Person.id == person_id)) == 'leader'


# ── 엑셀 내보내기 ──────────────────────────────────────────────────────

_HEAD_FILL = PatternFill('solid', fgColor='E8EEF7')


def _text_width(v) -> float:
    """엑셀 열 너비 단위로 본 글자 폭 — 한글·한자는 2칸, 나머지는 1.1칸. 여러 줄이면 가장 긴 줄."""
    if v is None or v == '':
        return 0
    return max(sum(2 if unicodedata.east_asian_width(ch) in 'WF' else 1.1 for ch in line)
               for line in str(v).splitlines() or [''])


_THIN = Side(style='thin', color='C9D1DE')
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)


_FONT_SIZE = 10
_FONT_NAME = '맑은 고딕'
_NARROW = 0.75  # 10pt 글자 폭 — 열 너비를 이만큼 좁힌다 (넘치면 셀에 맞춤으로 글자를 줄인다)
_CAP = 0.5  # 열 최대 너비 = caps 의 이만큼 (긴 칸은 셀에 맞춤으로)


def _font(bold: bool = False) -> Font:
    return Font(name=_FONT_NAME, size=_FONT_SIZE, bold=bold)


def _base_font(wb) -> None:
    """통합 문서 기본(표준) 스타일도 10pt — 엑셀이 빈 칸·새로 적는 칸을 11pt 로 보이지 않게."""
    from openpyxl.utils.indexed_list import IndexedList
    fonts = list(wb._fonts)
    if fonts and fonts[0] != _font():  # 0번 글꼴 = 표준 스타일 글꼴 (다른 칸이 쓰는 번호는 그대로)
        fonts[0] = _font()
        wb._fonts = IndexedList(fonts)


def style_sheet(ws, header_row: int = 1, caps: list[int] | None = None, default_cap: int = 30,
                text_cols=('사원번호', '사번')) -> None:
    """엑셀 표를 보기 좋게 — 글자 10pt(맑은 고딕, 문서 기본 스타일도), 열 너비는 내용에 맞추되 좁게(caps 의 0.5배까지,
    머리글은 줄바꿈),
    모든 칸은 '셀에 맞춤'(넘치면 글자를 줄여 한 칸에). 짧은 값 칸은 가운데, 얇은 테두리·머리글 색·필터·틀 고정·
    가로 인쇄."""
    _base_font(ws.parent)
    header = [c.value for c in ws[header_row]]
    rows = list(ws.iter_rows(min_row=header_row + 1))
    for i, h in enumerate(header):
        col = get_column_letter(i + 1)
        data_w = max([_text_width(r[i].value) for r in rows if i < len(r)] or [0])
        cap = (caps[i] if caps and i < len(caps) and caps[i] else default_cap) * _CAP
        head_w = min(_text_width(h) * _NARROW, 9)  # 긴 머리글은 두 줄로
        natural = max(data_w * _NARROW, head_w, 4) + 1
        ws.column_dimensions[col].width = round(min(natural, cap), 1)
        center = data_w <= 12
        for r in rows:
            if i >= len(r):
                continue
            c = r[i]
            c.border, c.font = _BORDER, _font()
            c.alignment = Alignment(vertical='center', horizontal='center' if center else 'left', shrink_to_fit=True)
            if h in text_cols:
                c.number_format = '@'  # 텍스트 — 엑셀에서 열어 고쳐도 앞자리 0 이 지워지지 않게
    for c in ws[header_row]:
        c.font, c.fill, c.border = _font(bold=True), _HEAD_FILL, _BORDER
        c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
    ws.row_dimensions[header_row].height = 30
    if header and rows:
        ws.auto_filter.ref = f'A{header_row}:{get_column_letter(len(header))}{header_row + len(rows)}'
    ws.page_setup.orientation = 'landscape'
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = f'{header_row}:{header_row}'


def _sheet(wb: Workbook, title: str, header: list[str], rows: list[list], caps: list[int] | None = None):
    """시트 하나 — caps: 열마다 최대 너비 기준 (안 주면 30 — 실제로는 0.5배, 넘치면 셀에 맞춤)."""
    ws = wb.create_sheet(title)
    ws.append(header)
    for r in rows:
        ws.append(['' if v is None else v for v in r])
    style_sheet(ws, caps=caps)
    ws.freeze_panes = 'B2'
    return ws


# 내보내기 — 늘 전체 명단. 기본은 화면의 칸(STATUS_COLUMNS), 고르면 칸·시트를 더한다
EXTRA_COLUMNS = {
    'hr': ('기본 인사정보 (재직상태·나이·입사일·근속·승격일·연차·최종학력)',
           [('재직상태', 'employment_status'), ('나이', 'age'), ('입사일', 'hire_date'), ('근속(년)', 'tenure'),
            ('승격일', 'promotion_date'), ('연차', 'grade_years'), ('최종학력', 'education')]),
    'eval': ('최근 평가', [('최근 평가', '_eval')]),
    'lead': ('리더십진단 (타인평균)', [('리더십진단(타인평균)', '_lead')]),
    'note': ('메모', [('메모', 'note')]),
    'records': ('기록 수', [('기록 수', 'count')]),
}
EXTRA_SHEETS = {'career': '경력·발령 (시트)', 'evals': '평가 이력 (시트)', 'leadership': '리더십진단 상세 (시트)',
                'history': '최근 기록 (시트, 사람마다 20건)'}


def export_filename(today: date | str | None = None) -> str:
    """'(26-1110) 대외비_SAIT 리더급 현황.xlsx' — 날짜는 명단의 기준일 (안 주면 오늘 = 지금 명단)."""
    d = date.fromisoformat(today[:10]) if isinstance(today, str) and today else (today or date.today())
    return f"({d:%y}-{d:%m%d}) 대외비_SAIT 리더급 현황.xlsx"


def _is_past_day(day: str | None) -> bool:
    return bool(day) and day[:10] != date.today().isoformat()


def export_rows(day: str | None = None, include_former: bool = False) -> tuple[list[dict], list[str]]:
    """내보낼 (줄, 칸) — 그 기준일(비면 오늘) 명단(보직·직책 기간으로 계산)과 그날 칸."""
    from services import leader_terms, leader_versions  # 두 모듈이 이 모듈을 가져다 쓴다
    leader_terms.ensure()
    rows = leader_terms.roster(day, include_former=include_former)
    return rows, (live_columns() if not _is_past_day(day) else leader_versions.columns_for(day))


def export_xlsx(options: list[str] | None = None, include_former: bool = False, records: int = 20,
                day: str | None = None) -> bytes:
    """리더급 현황 명단을 엑셀로 — 기준일(day, 안 주면 오늘) 명단의 순서·칸 그대로, options 로 고른 칸(EXTRA_COLUMNS)과
    시트(EXTRA_SHEETS)를 더한다. 지난 기준일 명단은 그날 명단 그대로 (지난 리더 포함은 오늘 기준에만)."""
    options = [o for o in (options or []) if o in EXTRA_COLUMNS or o in EXTRA_SHEETS]
    include_former = include_former and not _is_past_day(day)
    rows, shown = export_rows(day, include_former)
    if not rows:
        raise ValueError('내보낼 리더가 없습니다.')
    ids = [r['id'] for r in rows if r.get('id')]
    wanted = set(ids)
    people = {p['id']: p for p in store.list_people(include_inactive=True, role='all') if p['id'] in wanted}
    evals = _latest_evals(ids) if 'eval' in options else {}
    lead = _latest_leadership(ids) if 'lead' in options else {}
    extra = [col for k, (_, cols) in EXTRA_COLUMNS.items() if k in options for col in cols]
    header = [label(c) for c in shown] + [h for h, _ in extra] + (['상태'] if include_former else [])

    def extra_value(r, key):
        if key == '_eval':
            return evals.get(r['id'], '')
        if key == '_lead':
            return lead.get(r['id'], '')
        v = people.get(r['id'], {}).get(key)
        return '' if v is None else v
    wb = Workbook()
    wb.remove(wb.active)
    _sheet(wb, '리더급 현황', header,
           [[r.get(c, '') for c in shown] + [extra_value(r, k) for _, k in extra]
            + (['지난 리더' if r['former'] else ''] if include_former else []) for r in rows],
           [40 if c in ('과제명', '과제/파트명') else 30 for c in shown] + [30] * (len(header) - len(shown)))
    if 'career' in options:
        _sheet(wb, '경력·발령', ['성명', '사원번호', '구분', '날짜', '직급', '조직', '발령', '직책'],
               [[r['성명'], r['사원번호'], c['kind'], c['date'], c['position'], c['org'], c['title'], c['assignment']]
                for r in rows if r.get('id') for c in store.list_career(r['id'])], [14, 12, 10, 12, 12, 36, 30, 20])
    if 'evals' in options:
        _sheet(wb, '평가 이력', ['성명', '사원번호', '연도', '종류', '등급', '메모'],
               [[r['성명'], r['사원번호'], e['year'], e['kind'], e['grade'], e['note']]
                for r in rows if r.get('id') for e in profile.list_evaluations(r['id'])], [14, 12, 8, 16, 10, 50])
    if 'leadership' in options:
        _sheet(wb, '리더십진단', ['성명', '사원번호', '연도', '평가자', *LEADERSHIP_DIMS, '평균(저해행동 제외)'],
               [[r['성명'], r['사원번호'], x['year'], x['group'], *[x['scores'].get(d) for d in LEADERSHIP_DIMS], x['avg']]
                for r in rows if r.get('id') for x in leadership(r['id'])], None)
    if 'history' in options:
        hist = []
        for r in rows:
            for h in (store.search_history('', person_id=r['id'], limit=records) if r.get('id') else []):
                hist.append([r['성명'], r['사원번호'], h['occurred_at'][:10], h['entry_type'], h['title'] or '',
                             h['summary'] or h['content'][:500], h.get('task_title') or ''])
        _sheet(wb, '최근 기록', ['성명', '사원번호', '날짜', '유형', '제목', '요약·내용', '업무'], hist,
               [14, 12, 12, 10, 36, 60, 30])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def attachment_key(options: list[str] | None = None, include_former: bool = False, day: str | None = None) -> str:
    """메일 보내기 창(components/mail_ui.py)의 첨부 값 — 보낼 때 services/outbox.py 가 엑셀을 새로 만든다.
    'leaders:<F 면 지난 리더 포함>:<고른 항목,…>[:<기준일 — 지난 기준일 명단일 때만>]'"""
    key = f"leaders:{'F' if include_former else ''}:{','.join(options or [])}"
    return key + (f':{day[:10]}' if _is_past_day(day) else '')


def from_attachment_key(rest: str) -> tuple[str, bytes]:
    """attachment_key 의 'leaders:' 뒤 → (파일 이름, 엑셀). 파일 이름 날짜는 기준일 (기준일이 없으면 보내는 날 = 지금 명단)."""
    flag, _, opts = (rest or '').partition(':')
    opts, _, day = opts.partition(':')
    return export_filename(day or None), export_xlsx([o for o in opts.split(',') if o], include_former=flag == 'F',
                                                     day=day or None)


def draft_mail(options: list[str] | None = None, include_former: bool = False, day: str | None = None) -> dict:
    """메일 초안 — 본문은 짧은 안내, 리더급 현황 엑셀(기준일 명단)은 첨부(미리 체크)."""
    include_former = include_former and not _is_past_day(day)
    n = len(export_rows(day, include_former)[0])
    if not n:
        raise ValueError('내보낼 리더가 없습니다.')
    key = attachment_key(options, include_former, day)
    added = [EXTRA_COLUMNS[o][0] if o in EXTRA_COLUMNS else EXTRA_SHEETS[o] for o in options or []
             if o in EXTRA_COLUMNS or o in EXTRA_SHEETS]
    when = (day or date.today().isoformat())[:10]
    return {'subject': '[대외비] SAIT 리더급 현황' + (f' ({when} 기준)' if _is_past_day(day) else ''), 'to': '',
            'text': f'SAIT 리더급 현황({when} 기준, {n}명)을 엑셀로 첨부합니다.'
                    + (f"\n\n더한 항목: {', '.join(added)}" if added else '')
                    + '\n\n대외비 자료이니 외부로 전달하지 말아 주세요.',
            'table_html': '', 'attachments': [{'value': key, 'label': export_filename(day or None)}],
            'attach_value': [key], 'related_kind': 'leaders', 'related_id': ''}
