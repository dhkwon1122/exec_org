"""리더급 기간 — 보직(조직장)·직책(임원/Master·R.Master 등)을 맡은 기간으로 기준일 명단을 만든다.

- 보직: 조직과 연동 — 맡은 조직(dep_id·이름·조직 경로 Platform/그룹/과제·파트)과 직책명(플랫폼장·그룹장·PL·PM·파트장…),
  시작일~종료일. 기준일 표의 Platform·그룹·과제/파트명, 보직장·플랫폼장/팀장·그룹장/PL·PM/파트장 O, 보직 수행시작일·기간.
- 직책: 임원/Master(People in SAIT 의 직급 CL 로) · R.Master · DE(직접 지정) — 직책구분, 직책 수행시작일·기간.
- 기준일 명단 = 그날(시작일 ≤ 기준일 ≤ 종료일) 걸친 보직이나 직책이 있는 사람.
- 과제구분·과제명·구분·더한 칸처럼 손으로 넣는 칸은 기간마다(values) — 같은 사람도 보직이 바뀌면 값이 따로.
  기간에 값이 없으면 사람 칸(leader_manual → 불러온 leader_info)을 쓴다.
- 사람 칸(사원번호·성명·CL·Knox ID·부서명·부서원 수)은 사람마다 하나 (services/leaders.py save_status).

People in SAIT 이력으로 만든 기간(source='sait')은 불러올 때마다 다시 만들고, 사람이 고친 기간(edited)과
직접 넣은 기간(source='manual')은 그대로 둔다 (services/leader_sync.py sync_terms).
"""
import json
import re
import threading
from datetime import date, timedelta

from sqlalchemy import select

from services import db, leaders
from services.db import LeaderTerm, Person

POST, TITLE = '보직', '직책'
KINDS = (POST, TITLE)
TITLE_ORDER = ['임원/Master', 'R.Master', 'DE']  # 직책구분 (앞이 우선)
GENERAL = '일반'  # 직책 없이 명단에 남는 사람 — 직책은 임원/Master·R.Master·DE 뿐, 그 밖의 이름은 모두 '일반'
TITLES = TITLE_ORDER + [GENERAL]
_TITLE_ALIASES = {'임원master': '임원/Master', '임원': '임원/Master', 'rmaster': 'R.Master', 'de': 'DE'}


def norm_title(v: str) -> str:
    """직책 이름 → 임원/Master · R.Master · DE · 일반 (띄어쓰기·점·빗금·대소문자 무시, 그 밖은 '일반'). 빈 값은 그대로."""
    v = str(v or '').strip()
    if not v:
        return ''
    return _TITLE_ALIASES.get(re.sub(r'[\s./]', '', v).lower(), GENERAL)
HEAD_COLS = {1: '플랫폼장/팀장', 2: '그룹장/PL', 3: 'PM/파트장'}
ORG_COLS = ('Platform', '그룹', '과제/파트명')  # 보직의 조직 경로 1·2·3단계
PERSON_COLS = ('사원번호', '성명', 'CL', 'Knox ID', '부서명', '부서원 수')  # 사람마다 하나
TERM_COMPUTED = ('직책구분', '보직장', *HEAD_COLS.values(), '보직 수행기간', '직책 수행기간')  # 기간으로 계산하는 칸
TERM_DATE_COLS = ('보직 수행시작일', '직책 수행시작일')
EXTRA_STATUS = ['직책 수행시작일', '직책 수행기간']  # 기간으로 생긴 칸 — 칸 고르기에서 보이게 할 수 있다


def _check_date(v: str, blank_ok: bool = True) -> str:
    v = leaders.norm_start_date(v or '')
    if not v:
        if blank_ok:
            return ''
        raise ValueError('날짜를 YYYY-MM-DD 로 적으세요.')
    try:
        return date.fromisoformat(v).isoformat()
    except ValueError:
        raise ValueError(f'날짜를 알아볼 수 없습니다: {v}') from None


def _day(day: str | None) -> str:
    return (day or date.today().isoformat())[:10]


def _loads(raw, default=None):
    default = {} if default is None else default
    if not isinstance(raw, str):
        return raw if isinstance(raw, type(default)) else default
    try:
        v = json.loads(raw or '')
    except ValueError:
        return default
    return v if isinstance(v, type(default)) else default


def _dict(t: LeaderTerm) -> dict:
    return {'id': t.id, 'person_id': t.person_id, 'kind': t.kind, 'title': t.title or '', 'dep_id': t.dep_id or '',
            'org': t.org or '', 'org_levels': {int(k): v for k, v in _loads(t.org_levels).items() if str(k).isdigit()},
            'layer': t.layer or 0, 'start': t.start or '', 'end': t.end or '', 'source': t.source or 'manual',
            'edited': bool(t.edited), 'values': _loads(t.values), 'note': t.note or ''}


def covers(t: dict, day: str) -> bool:
    return (not t['start'] or t['start'] <= day) and (not t['end'] or t['end'] >= day)


def head_col(t: dict) -> str:
    """보직 → 어느 장 칸(플랫폼장/팀장·그룹장/PL·PM/파트장)에 O — 직책명이 먼저, 없으면 조직 단계."""
    from services.leader_sync import head_layer
    return HEAD_COLS.get(head_layer(t['title'], t['layer'] or 0), '')


def _title_rank(title: str) -> tuple:
    return (TITLE_ORDER.index(title) if title in TITLE_ORDER else len(TITLE_ORDER), title)


# ── 기간 읽고 쓰기 ──────────────────────────────────────────────────

def terms_of(person_id: int) -> list[dict]:
    """이 사람의 기간 — 보직 먼저, 최근 시작 먼저."""
    with db.SessionLocal() as s:
        rows = [_dict(t) for t in s.scalars(select(LeaderTerm).where(LeaderTerm.person_id == person_id))]
    return sorted(rows, key=lambda t: (t['kind'] != POST, -(int(t['start'].replace('-', '')) if t['start'] else 0),
                                       t['title']))


def all_terms() -> dict[int, list[dict]]:
    with db.SessionLocal() as s:
        out: dict[int, list[dict]] = {}
        for t in s.scalars(select(LeaderTerm)):
            out.setdefault(t.person_id, []).append(_dict(t))
    return out


_SEED_LOCK = threading.Lock()


def ensure() -> None:
    """기간이 하나도 없으면 지금 명단으로 처음 한 번 만든다 (기간으로 명단을 보기 전에).
    그 뒤로는 지금 명단에 새로 들어온 사람(기간이 하나도 없는 사람)만 오늘부터 기간을 만든다.
    화면의 여러 콜백이 한꺼번에 불러도 두 번 만들지 않게 잠근다."""
    with _SEED_LOCK:
        _ensure()


def _ensure() -> None:
    with db.SessionLocal() as s:  # 예전에 적은 직책 이름(Master·수석 등)은 임원/Master · R.Master · 일반으로
        odd = list(s.scalars(select(LeaderTerm).where(LeaderTerm.kind == TITLE, LeaderTerm.title.not_in(TITLES))))
        for t in odd:
            t.title = norm_title(t.title) or GENERAL
        if odd:
            s.commit()
    if not has_terms():
        seed_from_current()
        return
    with db.SessionLocal() as s:
        have = set(s.scalars(select(LeaderTerm.person_id).distinct()))
    new = {r['id'] for r in leaders.list_status(include_former=False, raw=True)} - have
    if new:
        seed_from_current(merge=True, only=new, default_start=date.today().isoformat())


def has_terms() -> bool:
    with db.SessionLocal() as s:
        return s.scalar(select(LeaderTerm.id).limit(1)) is not None


def _apply(t: LeaderTerm, fields: dict) -> None:
    if 'kind' in fields:
        if fields['kind'] not in KINDS:
            raise ValueError("구분은 '보직' 또는 '직책'입니다.")
        t.kind = fields['kind']
    for k in ('title', 'dep_id', 'org', 'note'):
        if k in fields:
            setattr(t, k, str(fields[k] or '').strip())
    if t.kind == TITLE and t.title:
        t.title = norm_title(t.title)
    if 'org_levels' in fields:
        lv = {str(k): str(v or '').strip() for k, v in (fields['org_levels'] or {}).items() if str(v or '').strip()}
        t.org_levels = json.dumps(lv, ensure_ascii=False) if lv else ''
        if not t.org and lv:
            t.org = lv[max(lv, key=int)]
    if 'layer' in fields:
        t.layer = int(fields['layer'] or 0)
    for k in ('start', 'end'):
        if k in fields:
            setattr(t, k, _check_date(fields[k]))
    if t.start and t.end and t.end < t.start:
        raise ValueError(f'종료일({t.end})이 시작일({t.start})보다 앞입니다.')
    if 'values' in fields:
        vals = {k: (v.strip() if isinstance(v, str) else v) for k, v in (fields['values'] or {}).items()
                if (v.strip() if isinstance(v, str) else v not in (None, [], {}))}
        t.values = json.dumps(vals, ensure_ascii=False) if vals else ''


def add_term(person_id: int, kind: str, title: str = '', start: str = '', end: str = '', **fields) -> dict:
    """기간 하나를 넣는다 (직접 — source='manual')."""
    with db.SessionLocal() as s:
        if s.get(Person, person_id) is None:
            raise ValueError('사람을 찾을 수 없습니다.')
        t = LeaderTerm(person_id=person_id, source=fields.pop('source', 'manual'), edited=False)
        _apply(t, {'kind': kind, 'title': title, 'start': start, 'end': end, **fields})
        if t.kind == TITLE and not t.title:
            raise ValueError('직책 이름을 적으세요 (예: R.Master).')
        s.add(t)
        s.commit()
        return _dict(t)


def update_term(term_id: int, **fields) -> dict:
    """기간을 고친다 — 불러온 기간의 날짜·조직·직책을 고치면 '고침' 표시(다시 불러와도 그대로).
    값(과제구분 등)만 고친 불러온 기간은 다시 불러올 때 같은 기간에 값을 옮긴다."""
    with db.SessionLocal() as s:
        t = s.get(LeaderTerm, term_id)
        if t is None:
            raise ValueError('기간을 찾을 수 없습니다.')
        _apply(t, fields)
        if t.source == 'sait' and set(fields) - {'values', 'note'}:  # 값만 고치면 기간은 그대로 불러온 것
            t.edited = True
        s.commit()
        return _dict(t)


def rename_value(old: str, new: str) -> None:
    """더한 칸 이름을 바꿀 때 — 기간마다 적은 값도 새 이름으로."""
    with db.SessionLocal() as s:
        for t in s.scalars(select(LeaderTerm).where(LeaderTerm.values.contains(json.dumps(old, ensure_ascii=False)))):
            vals = _loads(t.values)
            if old in vals:
                vals[new] = vals.pop(old)
                t.values = json.dumps(vals, ensure_ascii=False)
        s.commit()


def delete_term(term_id: int) -> None:
    with db.SessionLocal() as s:
        t = s.get(LeaderTerm, term_id)
        if t is not None:
            s.delete(t)
            s.commit()


def covering(person_id: int, day: str | None = None) -> list[dict]:
    """그날 걸친 기간 — 보직(큰 조직 먼저) 다음 직책(임원/Master → R.Master → …)."""
    d = _day(day)
    ts = [t for t in terms_of(person_id) if covers(t, d)]
    posts = sorted((t for t in ts if t['kind'] == POST), key=lambda t: (t['layer'] or 9, t['org']))
    titles = sorted((t for t in ts if t['kind'] == TITLE and not (posts and t['title'] == GENERAL)),
                    key=lambda t: _title_rank(t['title']))  # 보직이 있으면 '일반' 직책은 보지 않는다
    return posts + titles


def leave(person_ids, day: str | None = None) -> list[str]:
    """기준일부터 명단에서 빠짐 — 그날 걸친 기간을 전날로 끝낸다 (그날 시작한 기간은 지운다). 사람·기록은 그대로.
    → 뺀 사람 이름."""
    d = _day(day)
    prev = (date.fromisoformat(d) - timedelta(days=1)).isoformat()
    names = []
    with db.SessionLocal() as s:
        for pid in person_ids or []:
            hit = False
            for t in s.scalars(select(LeaderTerm).where(LeaderTerm.person_id == int(pid))):
                if not covers(_dict(t), d):
                    continue
                hit = True
                if t.start and t.start >= d:
                    s.delete(t)
                else:
                    t.end = prev
                    if t.source == 'sait':
                        t.edited = True
            p = s.get(Person, int(pid))
            if hit and p is not None:
                names.append(p.name)
        s.commit()
    return names


def join(person_ids, day: str | None = None) -> list[str]:
    """기준일부터 명단에 넣는다 — 그날 걸친 기간이 없는 사람만. 지난 기간이 있으면 가장 최근 것(같은 보직·직책·값)을
    그날부터 이어서, 없으면 지금 소속 조직으로 보직 기간을 새로 (✎ 에서 고친다). → 넣은 사람 이름."""
    d = _day(day)
    names = []
    for pid in person_ids or []:
        pid = int(pid)
        if covering(pid, d):
            continue
        past = [t for t in terms_of(pid) if t['start'] <= d or not t['start']]
        later = [t for t in terms_of(pid) if t['start'] and t['start'] > d]
        end = (date.fromisoformat(min(t['start'] for t in later)) - timedelta(days=1)).isoformat() if later else ''
        if past:
            last = max(past, key=lambda t: (t['end'] or '9999', t['start']))
            add_term(pid, last['kind'], last['title'], d, end, dep_id=last['dep_id'], org=last['org'],
                     org_levels=last['org_levels'], layer=last['layer'], values=last['values'])
        else:
            row = leaders.status_row(pid) or {}
            lv = {i: row.get(c, '') for i, c in enumerate(ORG_COLS, start=1) if row.get(c)}
            kind = TITLE if row.get('직책구분') in TITLE_ORDER else POST
            add_term(pid, kind, row.get('직책구분', '') if kind == TITLE else '', d, end,
                     org_levels=lv if kind == POST else {}, layer=max(lv) if lv and kind == POST else 0)
        with db.SessionLocal() as s:
            p = s.get(Person, pid)
            names.append(p.name if p else str(pid))
    return names


# ── 기준일 명단 ─────────────────────────────────────────────────────

def _value_cols(row: dict) -> list[str]:
    return [c for c in row if c not in PERSON_COLS and c not in TERM_COMPUTED and c not in TERM_DATE_COLS
            and c not in leaders._META and not c.startswith('_')]


def row_for(p: Person, terms: list[dict], day: str) -> dict | None:
    """그날 이 사람의 현황 줄 — 걸친 기간이 없으면 None."""
    ts = [t for t in terms if covers(t, day)]
    if not ts:
        return None
    posts = sorted((t for t in ts if t['kind'] == POST), key=lambda t: (t['layer'] or 9, t['org']))
    titles = sorted((t for t in ts if t['kind'] == TITLE and not (posts and t['title'] == GENERAL)),
                    key=lambda t: _title_rank(t['title']))  # 보직이 있으면 '일반' 직책은 보지 않는다
    row, edited = leaders._status_of(p)  # 사람 칸 + 사람에게 붙은 값(기간에 값이 없을 때)
    when = date.fromisoformat(day)
    for c in HEAD_COLS.values():
        row[c] = ''
    if posts:
        main = posts[0]
        for i, c in enumerate(ORG_COLS, start=1):
            if main['org_levels'] or main['org']:
                row[c] = main['org_levels'].get(i, '')
        if not any(row[c] for c in ORG_COLS) and main['org']:
            row['과제/파트명'] = main['org']
        row['보직장'] = 'O'
        for t in posts:
            h = head_col(t)
            if h:
                row[h] = 'O'
        row['보직 수행시작일'] = main['start']
        row['보직 수행기간'] = leaders.tenure_years(main['start'], today=when) if main['start'] else ''
    else:
        row['보직장'] = ''
        row['보직 수행시작일'] = row['보직 수행기간'] = ''
    if titles:
        row['직책구분'] = titles[0]['title']
        row['직책 수행시작일'] = titles[0]['start']
        row['직책 수행기간'] = leaders.tenure_years(titles[0]['start'], today=when) if titles[0]['start'] else ''
    else:
        row['직책구분'] = '보직장'
        row['직책 수행시작일'] = row['직책 수행기간'] = ''
    general = [t for t in ts if t['kind'] == TITLE and t not in titles]  # 가린 '일반' 직책의 값도 (가장 뒤로)
    for t in general + list(reversed(titles)) + list(reversed(posts)):  # 맨 앞 보직의 값이 마지막에 — 가장 앞선다
        sait = t['values'].get('_sait') or {}
        for c, v in list(sait.items()) + list(t['values'].items()):  # 불러온 값(_sait) 위에 고친 값
            if c in TERM_COMPUTED or c in TERM_DATE_COLS or c in PERSON_COLS or c.startswith('_'):
                continue
            row[c] = v
            if c in t['values'] and str(v) != str(sait.get(c, '')):
                edited.add(c)
    if posts and posts[0]['source'] == 'sait' and posts[0]['edited']:
        edited.add('보직 수행시작일')
    order = next((t['values'].get('_order') for t in posts if t['values'].get('_order')), None)
    return {**row, 'id': p.id, 'role': p.role or '', 'former': False, 'edited': sorted(edited),
            '_order': _loads(order, []) or _loads(p.leader_info).get('_order') or [],
            '_terms': [t['id'] for t in posts + titles]}


def roster(day: str | None = None, query: str = '', include_former: bool = False) -> list[dict]:
    """기준일 명단 — 그날 걸친 기간이 있는 사람. include_former 면 기간은 있지만 그날 걸친 것이 없는 사람도(지난 리더).
    정렬은 지금 명단과 같다 (사람이 정한 순서 → 조직코드 순 → 보직장 먼저 → 직책구분 → 성명)."""
    d = _day(day)
    words = [w.lower() for w in (query or '').split()]
    terms = all_terms()
    with db.SessionLocal() as s:
        people = {p.id: p for p in s.scalars(select(Person).where(Person.id.in_(list(terms))))} if terms else {}
    out = []
    for pid, ts in terms.items():
        p = people.get(pid)
        if p is None:
            continue
        row = row_for(p, ts, d)
        if row is None:
            if not include_former:
                continue
            last = max(ts, key=lambda t: (t['end'] or '9999', t['start']))
            row = row_for(p, [{**last, 'start': '', 'end': ''}], d) or {}
            row['former'] = True
        if words and not all(any(w in str(v).lower() for v in row.values()) for w in words):
            continue
        out.append(row)

    def key(r):
        order = r['_order']
        group = 0 if order else (-1 if r['직책구분'] == '임원/Master' else 1)
        return (r['former'], group, order, r['보직장'] != 'O', leaders.KIND_ORDER.get(r['직책구분'], 9), r['성명'])
    out.sort(key=key)
    pos = {pid: i for i, pid in enumerate(leaders.live_order())}
    if pos:
        out.sort(key=lambda r: (r['former'], r['id'] not in pos, pos.get(r['id'], 0)))
    return out


def roster_row(person_id: int, day: str | None = None) -> dict | None:
    with db.SessionLocal() as s:
        p = s.get(Person, person_id)
        if p is None:
            return None
        return row_for(p, terms_of(person_id), _day(day))


def set_cell(day: str | None, person_id: int, column: str, value: str) -> None:
    """기준일 표의 칸 하나를 고친다.
    - 사람 칸(사원번호·성명·CL·Knox ID·부서명·부서원 수) → 사람에게 (leaders.save_person_status)
    - 보직 수행시작일 → 그날 맡은 (맨 앞) 보직의 시작일 / 직책 수행시작일 → 그날 (맨 앞) 직책의 시작일
    - 직책구분 → 그날 직책의 이름 (직책이 없으면 그날부터 새 직책)
    - 그 밖(Platform·그룹·과제/파트명·과제구분·과제명·구분·더한 칸) → 그날 맡은 (맨 앞) 기간의 값
    보직장·장 표시·수행기간은 기간으로 계산하는 칸이라 ✎(기간)에서 고친다."""
    d = _day(day)
    value = str(value if value is not None else '').strip()
    if column not in leaders.STATUS_COLUMNS and column not in leaders.custom_columns():
        raise ValueError(f'없는 칸입니다: {column}')
    if column in PERSON_COLS:
        leaders.save_person_status(person_id, column, value)
        return
    if column in TERM_COMPUTED and column != '직책구분':
        raise ValueError(f'{column} 은(는) 보직·직책 기간으로 계산하는 칸입니다 — 줄 맨 앞 ✎ 의 기간에서 고치세요.')
    ts = covering(person_id, d)
    posts = [t for t in ts if t['kind'] == POST]
    titles = [t for t in ts if t['kind'] == TITLE]
    if column == '보직 수행시작일':
        if not posts:
            raise ValueError('그날 맡은 보직이 없습니다 — ✎ 에서 보직 기간을 넣으세요.')
        update_term(posts[0]['id'], start=value)
        return
    if column == '직책 수행시작일':
        if not titles:
            raise ValueError('그날 맡은 직책이 없습니다 — ✎ 에서 직책 기간을 넣으세요.')
        update_term(titles[0]['id'], start=value)
        return
    if column == '직책구분':  # 직책은 임원/Master · R.Master 둘뿐 (그 밖의 이름은 '일반')
        value = '' if value == '보직장' else norm_title(value)
        real = [t for t in titles if t['title'] != GENERAL]
        if value in ('', GENERAL):
            if real:
                raise ValueError('직책(임원/Master·R.Master·DE)을 없애려면 ✎ 에서 그 직책 기간을 끝내세요.')
            return
        if real:
            update_term(real[0]['id'], title=value)
        else:
            add_term(person_id, TITLE, value, d)
        return
    if not ts:
        leaders.save_person_status(person_id, column, value)
        return
    main = ts[0]
    vals = dict(main['values'])
    if value:
        vals[column] = value
    else:
        vals.pop(column, None)
    update_term(main['id'], values=vals)


# ── 처음 한 번 — 지금 명단에서 기간 만들기 ─────────────────────────────

def seed_from_current(merge: bool = False, only: set | None = None, default_start: str = '') -> int:
    """처음 한 번 — 지금 명단(사람마다 붙은 현황 칸)으로 기간을 만든다. 기간이 이미 있으면 하지 않는다
    (merge=True 면 People in SAIT 로 만든 기간이 있어도, 오늘 걸친 같은 종류의 기간이 없는 사람·직책만 더하고
    손으로 넣은 칸 값은 오늘 걸친 기간에 옮긴다 — 처음 불러올 때).
    시작일은 보직 수행시작일, 없으면 그 사람이 들어 있는 가장 이른 기준일 버전, 그것도 없으면 비움(언제부터인지 모름
    — 어느 기준일에도 걸친다). → 만든 기간 수."""
    if has_terms() and not merge:
        return 0
    # only: 이 사람들만, default_start: 시작일을 모를 때 (처음엔 비움, 새로 들어온 사람은 오늘)
    from services import leader_versions
    first_seen: dict[int, str] = {}
    for v in sorted(leader_versions.list_versions(), key=lambda v: v['valid_date']):
        for r in (leader_versions.get(v['valid_date']) or {'rows': []})['rows']:
            pid = r.get('person_id')
            if pid and int(pid) not in first_seen:
                first_seen[int(pid)] = v['valid_date']
    today = date.today().isoformat()
    n = 0
    for r in leaders.list_status(include_former=False, raw=True):
        pid = r['id']
        if only is not None and pid not in only:
            continue
        with db.SessionLocal() as s:
            p = s.get(Person, pid)
            manual, info = _loads(p.leader_manual), _loads(p.leader_info)
            assignment = (p.assignment or '').split(',')[0].strip()
        vals = {c: str(v) for c, v in manual.items()
                if c not in PERSON_COLS and c not in TERM_COMPUTED and c not in TERM_DATE_COLS
                and not c.startswith('_') and str(v or '').strip()}
        seen = first_seen.get(pid, default_start)
        now = covering(pid, today)
        post = next((t for t in now if t['kind'] == POST), None)
        title_kind = r['직책구분'] if r['직책구분'] not in ('보직장', '') else ''
        if (r['보직장'] == 'O' or r['직책구분'] == '보직장') and post is None:  # 직책구분에 '보직장'만 적은 사람도
            lv = {i: r.get(c, '') for i, c in enumerate(ORG_COLS, start=1) if r.get(c)}
            layer = 3 if r.get('PM/파트장') == 'O' else 2 if r.get('그룹장/PL') == 'O' else \
                1 if r.get('플랫폼장/팀장') == 'O' else (max(lv) if lv else 0)
            post = add_term(pid, POST, assignment, r['보직 수행시작일'] or seen, '', org_levels=lv, layer=layer,
                            values={**vals, **({'_order': info['_order']} if info.get('_order') else {})})
            n += 1
        elif post is not None and vals:
            update_term(post['id'], values={**vals, **post['values']})  # 기간에 이미 있는 값이 앞선다
        if title_kind and not any(t['kind'] == TITLE and t['title'] == title_kind for t in now) \
                and (title_kind != '일반' or post is None):
            add_term(pid, TITLE, title_kind, seen, '', values=vals if post is None else {})
            n += 1
        if not terms_of(pid):  # 무엇으로도 기간이 안 생긴 사람 — 명단에서 사라지지 않게 '일반'으로
            add_term(pid, TITLE, '일반', seen, '', values=vals)
            n += 1
    return n
