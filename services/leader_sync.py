"""People in SAIT(Researcher-board)에서 리더급 불러오기 — 리더급 현황(services/leaders.py STATUS_COLUMNS)을 채운다.

리더급 = 지금 조직 직책자(team_refer 의 조직장급 행 — 보직장) + R.Master(CL 이 LEADER_RMASTER_POSITIONS) 중
임원이 아닌 사람. 임원(services/people_sync.py)은 따로 불러오지만 리더급 현황에는 직책구분 '임원/Master' 로 함께 나오므로
현황 칸은 임원에게도 채운다. 현재 조직 = dep_id 별 가장 최근 스냅샷(valid_year·month·day), 그 행이 deleted='Y' 면 그
조직은 없음 (Researcher-board pipeline/rd_specialist_markdown.py _latest_current_rows 와 같은 기준). People in SAIT 표는
**읽기만**.

현황 칸
- Platform·그룹·과제/파트명 = 조직 1·2·3단계 이름 (보직장은 맡은 조직, 아니면 자기 소속 org_code 의 조직 — upper_dep_id 로
  올라가며), 구분 = 그 조직의 구분(work_type), 부서명·CL·Knox ID = researchers
- 직책구분 = 1. 임원/Master(EXEC_ORG_POSITIONS) → 3. Research Master(R.Master 직급) → 9. 일반 순으로 처음 맞는 것
  (2. Distinguished Engineer 는 직접 지정)
- 보직구분·보직상세 = 맡은 조직의 직책명(assignment_name)과 단계로 (services/leader_codes.py)
- 과제명 = 지금 투입 중인 과제(tasks — 시작일 ≤ 오늘 ≤ 해제일, 투입률 높은 순)
- 보직 수행시작일 = 맡은 조직의 스냅샷 이력에서 지금까지 이어서 직책자였던 첫 날짜
- 과제구분 등 불러올 수 없는 칸은 화면에서 고친다 (leader_manual — 불러오기를 다시 해도 유지)

임원과 같은 people 표에 role='leader' 로 넣어 같은 화면(/people/<id>)·기록·경력·평가를 쓴다.
- 불러오기는 제안 없이 바로 반영한다. 새 리더는 추가, 있던 리더는 이름·직급·직책·조직·인사 정보를 원천 값으로 맞춘다.
- 리더급에서 빠진 (불러온) 리더는 지우지 않고 '지난 리더'(hr_state='former')로 — 기록은 그대로 남는다.
- 직접 추가한 리더(hr_state='')는 그대로 두고, 사번이 있으면 인사 정보 빈 칸과 현황 칸을 채운다.
- 사번이 있는 리더의 경력·발령(임원과 같은 방식으로 누적), 평가(evaluations — 연봉등급·상/하반기업적),
  리더십진단(leadership — 연도·평가자 그룹별 역량 점수)을 함께 옮긴다.
"""
import json
import os
import re
from datetime import date, datetime, timedelta

from sqlalchemy import select

from services import db, leader_codes, people_sync, profile
from services.db import LeaderExclusion, Person, PersonLeadership
from services.people_sync import (HR_FIELDS, SyncError, _canonical_positions, _chunks, _cols, _existing_keys,
                                  _fetch_careers, _fetch_education, _people_db, _rows, _s, _table, _ym, save_careers)

LEADERSHIP_DIMS = ['미래통찰', '성과창출', '몰입촉진', '인재육성', '자기관리', '저해행동']
EVAL_KINDS = {'salary_grade': '연봉등급', 'first_half_grade': '상반기업적', 'second_half_grade': '하반기업적'}
_EVAL_COL = re.compile(r'^(\d{4})_(salary_grade|first_half_grade|second_half_grade)$')
_LEVELS = ('dep_1st_name', 'dep_2nd_name', 'dep_3rd_name')
# 팀/리더 참조의 직책명으로 어느 칸인지 — 조직 단계보다 먼저 본다 (PL·PM 은 과제 단계 조직에 붙기도 하고,
# PM 은 직무프로필 '(M)'으로 채워진다 — Researcher-board pipeline/team_refer_intake.py). 앞 규칙이 우선
_TITLE_HEADS = [(re.compile(r'(?<![A-Za-z])PM(?![A-Za-z])|파트장', re.I), 3),
                (re.compile(r'(?<![A-Za-z])PL(?![A-Za-z])|그룹장', re.I), 2),
                (re.compile(r'플랫폼장|팀장|센터장|본부장'), 1)]


def head_layer(assignment: str, layer: int) -> int:
    """직책명이 PM·파트장이면 3, PL·그룹장이면 2, 플랫폼장·팀장·센터장·본부장이면 1, 그 밖에는 조직 단계."""
    for rx, n in _TITLE_HEADS:
        if rx.search(assignment or ''):
            return n
    return layer
# 직책구분 (앞이 우선): 임원 직급 → 1. 임원/Master, R.Master 직급 → 3. Research Master, 그 밖(보직장 포함) → 9. 일반
KINDS = (leader_codes.EXEC, leader_codes.RMASTER, leader_codes.GENERAL, leader_codes.GENERAL)

__all__ = ['SyncError', 'is_available', 'fetch_leaders', 'sync_leaders', 'LEADERSHIP_DIMS', 'EVAL_KINDS',
           'KINDS', 'rmaster_positions']


def is_available() -> bool:
    return people_sync.is_available()


def rmaster_positions() -> list[str]:
    return [p.strip() for p in os.environ.get('LEADER_RMASTER_POSITIONS', 'R.Master').split(',') if p.strip()]


def _norm_pos(v: str) -> str:
    return re.sub(r'[\s.]', '', v or '').lower()


def _date_key(r: dict) -> tuple:
    return tuple(_s(r.get(k)).zfill(n) for k, n in (('valid_year', 4), ('valid_month', 2), ('valid_day', 2)))


def _iso(key: tuple) -> str:
    y, m, d = key
    return f'{y}-{m}-{d}' if y.strip('0') and m.strip('0') else (f'{y}-{m}' if y.strip('0') else '')


class _Orgs:
    """team_refer — 지금 조직(dep_id 별 최신 행, 삭제 제외)과 dep_id 별 스냅샷 이력."""

    def __init__(self, engine):
        t = _table(engine, 'team_refer')
        if t is None:
            raise SyncError('People in SAIT DB 에서 team_refer 테이블을 읽을 수 없습니다 (Researcher-board 의 조직 정보 적재 확인)')
        if not {'researcher_id', 'dep_id'} <= set(t.c.keys()):
            raise SyncError('team_refer 테이블에 researcher_id·dep_id 컬럼이 없습니다.')
        rows = _rows(engine, select(*_cols(t, 'dep_id', 'upper_dep_id', 'researcher_id', 'name', 'assignment_name',
                                           'org_name_wd', 'work_type', 'team_layer', 'dep_code', 'deleted',
                                           'valid_year', 'valid_month', 'valid_day', *_LEVELS)))
        self.history: dict[str, list[dict]] = {}
        for r in rows:
            dep = _s(r.get('dep_id'))
            if dep:
                self.history.setdefault(dep, []).append(r)
        for v in self.history.values():
            v.sort(key=_date_key)
        self.nodes = {dep: v[-1] for dep, v in self.history.items() if _s(v[-1].get('deleted')).upper() != 'Y'}
        self.by_name = {}
        for dep, r in self.nodes.items():
            if _s(r.get('org_name_wd')):
                self.by_name.setdefault(_s(r['org_name_wd']), dep)
        self.children: dict[str, list[str]] = {}
        for dep, r in self.nodes.items():
            up = _s(r.get('upper_dep_id'))
            if up in self.nodes and up != dep:
                self.children.setdefault(up, []).append(dep)
        self.member_ids: dict[str, set] = {}  # 조직 → 지금 소속 사번
        self._order: dict[str, list] = {}
        self._load_members(engine)

    def _load_members(self, engine):
        """조직(dep_id) → 지금 그 조직에 소속된 사번 (researchers 현재 행의 org_code = 조직의 org_name_wd)."""
        t = _table(engine, 'researchers')
        if t is None or 'org_code' not in t.c.keys():
            return
        latest: dict[str, tuple] = {}
        for r in _rows(engine, select(*_cols(t, 'researcher_id', 'org_code', 'is_current', 'valid_year', 'valid_month'))):
            sid = _s(r.get('researcher_id'))
            rank = (_s(r.get('is_current')) != 'N', _ym(r))
            if sid and (sid not in latest or rank >= latest[sid][0]):
                latest[sid] = (rank, _s(r.get('org_code')), _s(r.get('is_current')) != 'N')
        for sid, (_, org, cur) in latest.items():
            dep = self.by_name.get(org)
            if dep and cur:
                self.member_ids.setdefault(dep, set()).add(sid)

    def subtree(self, dep: str) -> set[str]:
        out, stack = set(), [dep]
        while stack:
            d = stack.pop()
            if d in out:
                continue
            out.add(d)
            stack.extend(self.children.get(d, []))
        return out

    def at_level(self, dep: str, n: int) -> str:
        """dep 에서 위로 올라가며 n 단계 조직 (없으면 '')."""
        cur, seen = dep, set()
        while cur in self.nodes and cur not in seen:
            if self.layer(cur) == n:
                return cur
            seen.add(cur)
            cur = _s(self.nodes[cur].get('upper_dep_id'))
        return ''

    def members(self, dep: str) -> int:
        """그 조직(하위 조직 포함)에 지금 소속된 사람 전체 수 — 조직장 본인 포함."""
        return len(set().union(*(self.member_ids.get(d, set()) for d in self.subtree(dep)))) if dep else 0

    def headcount(self, deps: list[str], exclude: str = '') -> int:
        """맡은 조직들(하위 조직 포함)에 지금 소속된 사람 수 — exclude(본인)는 빼고."""
        alld = set().union(*(self.subtree(d) for d in deps)) if deps else set()
        ids = set().union(*(self.member_ids.get(d, set()) for d in alld)) if alld else set()
        return len(ids - {exclude})

    def order(self, dep: str) -> list:
        """조직코드 순 정렬 열쇠 — 그 조직의 조직코드(dep_code, 숫자면 숫자로). 조직코드가 비어 있으면 가장 가까운
        상위 조직의 조직코드 바로 뒤에. → [숫자 또는 큰 수, 조직코드, 이름]"""
        if dep in self._order:
            return self._order[dep]
        cur, seen, depth = dep, set(), 0
        while cur in self.nodes and cur not in seen and not _s(self.nodes[cur].get('dep_code')):
            seen.add(cur)
            cur = _s(self.nodes[cur].get('upper_dep_id'))
            depth += 1
        code = _s(self.nodes.get(cur, {}).get('dep_code'))
        num = int(code) if code.isdigit() else 10 ** 12
        key = [num, code, depth, self.name(dep)]
        self._order[dep] = key
        return key

    def layer(self, dep: str) -> int:
        r = self.nodes.get(dep, {})
        try:
            n = int(float(_s(r.get('team_layer')) or 0))
        except ValueError:
            n = 0
        if not n:  # 단계가 비어 있으면 위로 몇 번 올라가는지로
            n, cur, seen = 1, _s(r.get('upper_dep_id')), set()
            while cur in self.nodes and cur not in seen:
                seen.add(cur)
                n += 1
                cur = _s(self.nodes[cur].get('upper_dep_id'))
        return n

    def name(self, dep: str) -> str:
        return _own_name(self.nodes.get(dep, {}))

    def levels(self, dep: str) -> dict[int, str]:
        """{단계: 이름} — upper_dep_id 로 올라가며. 위 조직 행이 없으면 그 행의 단계별 이름 칸으로."""
        out, cur, seen = {}, dep, set()
        while cur in self.nodes and cur not in seen:
            seen.add(cur)
            out.setdefault(self.layer(cur), self.name(cur))
            cur = _s(self.nodes[cur].get('upper_dep_id'))
        r = self.nodes.get(dep, {})
        for i, k in enumerate(_LEVELS, start=1):
            if i not in out and _s(r.get(k)) and i < self.layer(dep):
                out[i] = _s(r[k])
        return out

    def path(self, dep: str) -> str:
        lv = self.levels(dep)
        return ' > '.join(lv[k] for k in sorted(lv) if lv[k])

    def since(self, dep: str, sid: str) -> str:
        """이 조직의 스냅샷을 최근부터 거슬러 올라가며 sid 가 계속 직책자였던 첫 날짜."""
        first = None
        for r in reversed(self.history.get(dep, [])):
            if _s(r.get('researcher_id')) != sid:
                break
            first = r
        return _iso(_date_key(first)) if first else ''

    def holders(self) -> dict[str, list[str]]:
        """사번 → 맡은 지금 조직 dep_id (단계 낮은 = 큰 조직 먼저)."""
        out: dict[str, list[str]] = {}
        for dep, r in self.nodes.items():
            sid = _s(r.get('researcher_id'))
            if sid:
                out.setdefault(sid, []).append(dep)
        for v in out.values():
            v.sort(key=lambda d: (self.layer(d), self.name(d)))
        return out


def _own_name(r: dict) -> str:
    """조직 자기 이름 — org_name_wd, 없으면 team_layer 단계의 이름 (Researcher-board own_level_name 과 같게)."""
    if _s(r.get('org_name_wd')):
        return _s(r['org_name_wd'])
    try:
        layer = int(float(_s(r.get('team_layer')) or 0))
    except ValueError:
        layer = 0
    if 1 <= layer <= len(_LEVELS) and _s(r.get(_LEVELS[layer - 1])):
        return _s(r[_LEVELS[layer - 1]])
    return next((_s(r.get(k)) for k in reversed(_LEVELS) if _s(r.get(k))), '')


_RCOLS = ('researcher_id', 'name', 'position', 'department', 'org_code', 'knox_id', 'employment_status', 'birth_year',
          'hire_date', 'promotion_date', 'is_current', 'valid_year', 'valid_month')


def _researchers(engine, sids=None) -> dict[str, dict]:
    """사번 → 지금 인사 정보 (researchers 의 현재 행, 여러 행이면 가장 최근 달). sids 가 None 이면 모두."""
    t = _table(engine, 'researchers')
    if t is None:
        raise SyncError('People in SAIT DB 에서 researchers 테이블을 읽을 수 없습니다')
    out: dict[str, dict] = {}
    parts = [None] if sids is None else list(_chunks(sorted(sids)))
    for part in parts:
        stmt = select(*_cols(t, *_RCOLS))
        if part is not None:
            stmt = stmt.where(t.c.researcher_id.in_(part))
        for r in _rows(engine, stmt):
            sid = _s(r.get('researcher_id'))
            rank = (_s(r.get('is_current')) != 'N', _ym(r))
            if sid and (sid not in out or rank >= out[sid]['_rank']):
                out[sid] = {**r, '_rank': rank}
    return out


def _tasks(engine, sids) -> dict[str, str]:
    """사번 → 지금 투입 중인 과제명 (투입률 높은 순, 쉼표)."""
    t = _table(engine, 'tasks')
    if t is None or not {'researcher_id', 'task_name'} <= set(t.c.keys()):
        return {}
    today = date.today().isoformat()
    found: dict[str, list[tuple]] = {}
    for part in _chunks(sorted(sids)):
        for r in _rows(engine, select(*_cols(t, 'researcher_id', 'task_name', 'the_task_name', 'start_date', 'end_date',
                                             'input_rate')).where(t.c.researcher_id.in_(part))):
            start, end = _s(r.get('start_date'))[:10], _s(r.get('end_date'))[:10]
            if (start and start > today) or (end and end < today):
                continue
            name = _s(r.get('the_task_name')) or _s(r.get('task_name'))
            try:
                rate = float(_s(r.get('input_rate')) or 0)
            except ValueError:
                rate = 0
            if name:
                found.setdefault(_s(r['researcher_id']), []).append((-rate, name))
    return {sid: ', '.join(dict.fromkeys(n for _, n in sorted(v))) for sid, v in found.items()}


def _status(sid: str, r: dict, orgs: _Orgs, deps: list[str], kind: str, task: str) -> dict:
    """리더급 현황 칸 (services/leaders.py STATUS_COLUMNS 이름 그대로).
    부서원 수는 과제/파트명에 적힌 조직(맡은 조직의 3단계 — 없으면 맡은 조직)의 부서원 전체 수(하위 조직·본인 포함).
    Platform·그룹·부서명은 사번으로 읽은 그 사람의 소속(researchers 의 org_code → 조직 1·2단계, department) —
    맡은 조직이 아니라 (Researcher-board 의 org_code_label_maps 와 같은 기준). 소속 조직을 못 찾으면 맡은 조직으로.
    과제/파트명·구분은 맡은 조직(없으면 소속)."""
    own = orgs.by_name.get(_s(r.get('org_code')), '')
    home = deps[0] if deps else own
    lv = orgs.levels(home) if home else {}
    own_lv = orgs.levels(own) if own else lv
    details = sorted((leader_codes.detail_from(_s(orgs.nodes[d].get('assignment_name')), orgs.layer(d)), orgs.layer(d))
                     for d in deps)
    details.sort(key=lambda x: leader_codes.rank(leader_codes.kind_from(*x), 8))  # 큰 보직 먼저
    node = orgs.nodes.get(home, {})
    return {
        '사원번호': sid, 'Platform': own_lv.get(1, ''), '그룹': own_lv.get(2, ''), '부서명': _s(r.get('department')),
        '과제/파트명': lv.get(3, ''), '성명': _s(r.get('name')), 'CL': _s(r.get('position')),
        'Knox ID': _s(r.get('knox_id')), '구분': _s(node.get('work_type')), '직책구분': kind,
        '보직구분': leader_codes.kind_from(*details[0]) if details else leader_codes.NO_POST,
        '보직상세': details[0][0] if details else '',
        '과제명': task, '보직 수행시작일': min((orgs.since(d, sid) for d in deps if orgs.since(d, sid)), default=''),
        # 부서원 수 — 과제/파트명에 적힌 조직(맡은 조직의 3단계)의 부서원 전체 수, 3단계가 없으면 맡은 조직.
        # 명단에서는 리더 DB 에 적힌 과제/파트명(없으면 그룹·Platform) 조직으로 다시 센다 (leader_terms.row_for)
        '부서원 수': str(orgs.members(orgs.at_level(home, 3) or home)) if deps else '',
        '_order': orgs.order(home) if home else [],  # 조직코드 순 (services/leaders.py list_status 정렬)
    }


def fetch_leaders(engine=None) -> list[dict]:
    """리더급(보직장 + R.Master) 전원 — 임원 포함. 각 항목에 status(현황 칸)와 exec(임원 여부)."""
    if engine is None:
        with _people_db() as e:
            return fetch_leaders(e)
    orgs = _Orgs(engine)
    holders = orgs.holders()
    people = _researchers(engine)
    rm = {_norm_pos(p) for p in rmaster_positions()}
    canon = _canonical_positions()
    sids = set(holders) | {sid for sid, r in people.items()
                           if _norm_pos(_s(r.get('position'))) in rm and _s(r.get('is_current')) != 'N'}
    tasks = _tasks(engine, sids)
    edu = _fetch_education(engine, list(sids))
    out = []
    for sid in sids:
        r = people.get(sid, {})
        pos = _s(r.get('position'))
        deps = holders.get(sid, [])
        is_exec = pos.lower() in canon
        kind = KINDS[0] if is_exec else KINDS[1] if _norm_pos(pos) in rm else KINDS[2] if deps else KINDS[3]
        name = _s(r.get('name')) or _s(orgs.nodes[deps[0]].get('name')) if deps else _s(r.get('name'))
        out.append({'source_id': sid, 'name': name, 'position': pos, 'exec': is_exec,
                    'assignment': ', '.join(dict.fromkeys(_s(orgs.nodes[d].get('assignment_name')) for d in deps
                                                          if _s(orgs.nodes[d].get('assignment_name')))),
                    'org': ', '.join(orgs.name(d) for d in deps) or _s(r.get('department')),
                    'org_path': ' / '.join(orgs.path(d) for d in deps)
                                or (orgs.path(orgs.by_name[_s(r.get('org_code'))])
                                    if _s(r.get('org_code')) in orgs.by_name else ''),
                    **{f: _s(r.get(f)) for f in HR_FIELDS if f != 'education'}, 'education': edu.get(sid, ''),
                    'status': {**_status(sid, r, orgs, deps, kind, tasks.get(sid, '')), '성명': name}})
    _save_org_order(orgs, people)
    return sorted(out, key=lambda x: (x['org_path'], x['name']))


def _save_org_order(orgs: '_Orgs', people: dict) -> None:
    """지금 조직코드 순 열쇠를 앱 DB 에 (services/db.py LeaderOrgOrder) — 명단을 그릴 때 이걸로 정렬한다."""
    from services.db import LeaderOrgOrder
    keys: dict[str, list] = {}
    for dep, r in orgs.nodes.items():
        k = orgs.order(dep)
        keys[f'dep:{dep}'] = k
        for name in (orgs.name(dep), _s(r.get('org_name_wd'))):
            if name:
                keys.setdefault(f'name:{name}', k)
    for sid, r in people.items():
        own = orgs.by_name.get(_s(r.get('org_code')), '')
        if own:
            keys[f'sid:{sid}'] = orgs.order(own)
    keys.update(_member_counts(orgs))
    if not keys:
        return
    with db.SessionLocal() as s:
        s.query(LeaderOrgOrder).delete()
        s.add_all(LeaderOrgOrder(key=k[:250], order=json.dumps(v, ensure_ascii=False)) for k, v in keys.items())
        s.commit()
    from services import leaders
    leaders.clear_org_order()


def _member_counts(orgs: '_Orgs') -> dict[str, list]:
    """조직별 부서원 전체 수(하위 조직·조직장 포함) — 리더 DB 에 적힌 Platform·그룹·과제/파트명으로 찾게
    'count:경로'(1·2·3단계 이름을 '>' 로) 와, 이름이 하나뿐인 조직은 'count:name:이름' 으로."""
    out: dict[str, list] = {}
    by_name: dict[str, list] = {}
    for dep in orgs.nodes:
        n = orgs.layer(dep)
        if not 1 <= n <= 3:
            continue
        lv, cnt = orgs.levels(dep), [orgs.members(dep)]
        out.setdefault('count:' + '>'.join(lv.get(i, '') for i in range(1, n + 1)), cnt)
        by_name.setdefault(orgs.name(dep), []).append(cnt)
    out.update({f'count:name:{k}': v[0] for k, v in by_name.items() if k and len(v) == 1})
    return out


def search_people(query: str, limit: int = 20) -> list[dict]:
    """People in SAIT 임직원 전체에서 이름·사번·Knox ID 로 찾기 (리더급 현황 '명단에 넣기'). 지금 행 먼저.
    → [{'sid', 'name', 'position', 'department', 'status', 'current'}] — People in SAIT 를 못 읽으면 []."""
    q = (query or '').strip()
    if len(q) < 1 or not is_available():
        return []
    try:
        with _people_db() as engine:
            t = _table(engine, 'researchers')
            if t is None:
                return []
            like = f'%{q}%'
            conds = [t.c.name.like(like), t.c.researcher_id.like(like)]
            if 'knox_id' in t.c:
                conds.append(t.c.knox_id.like(like))
            from sqlalchemy import or_
            rows = _rows(engine, select(*_cols(t, *_RCOLS)).where(or_(*conds)).limit(limit * 10))
    except SyncError:
        return []
    best: dict[str, dict] = {}
    for r in rows:
        sid = _s(r.get('researcher_id'))
        rank = (_s(r.get('is_current')) != 'N', _ym(r))
        if sid and (sid not in best or rank >= best[sid]['_rank']):
            best[sid] = {**r, '_rank': rank}
    out = [{'sid': sid, 'name': _s(r.get('name')), 'position': _s(r.get('position')),
            'department': _s(r.get('department')), 'status': _s(r.get('employment_status')),
            'current': r['_rank'][0]} for sid, r in best.items()]
    out.sort(key=lambda x: (not x['current'], not x['name'].startswith(q), x['name'], x['sid']))
    return out[:limit]


def refresh_status(sids) -> int:
    """이 사번들의 리더급 현황 칸만 People in SAIT 에서 바로 다시 읽어 넣는다 (직접 추가·엑셀 업로드 뒤 —
    다음 불러오기를 기다리지 않게). People in SAIT 를 못 읽으면 0 (화면은 다음 불러오기 때 채워짐)."""
    sids = {str(x).strip() for x in sids or [] if str(x or '').strip()}
    if not sids or not is_available():
        return 0
    try:
        with _people_db() as engine:
            st = _status_for(engine, sids)
    except SyncError:
        return 0
    n = 0
    with db.SessionLocal() as s:
        for p in s.scalars(select(Person).where(Person.source_id.in_(list(st)))):
            p.leader_info = json.dumps(st[p.source_id], ensure_ascii=False)
            n += 1
        s.commit()
    return n


def _status_for(engine, sids) -> dict[str, dict]:
    """리더급이 아닌 사번(임원·직접 추가한 사람)의 현황 칸."""
    if not sids:
        return {}
    orgs = _Orgs(engine)
    holders = orgs.holders()
    people = _researchers(engine, sids)
    tasks = _tasks(engine, sids)
    canon = _canonical_positions()
    rm = {_norm_pos(p) for p in rmaster_positions()}
    out = {}
    for sid in sids:
        r = people.get(sid)
        if not r:
            continue
        pos, deps = _s(r.get('position')), holders.get(sid, [])
        kind = KINDS[0] if pos.lower() in canon else KINDS[1] if _norm_pos(pos) in rm else KINDS[2] if deps else KINDS[3]
        out[sid] = _status(sid, r, orgs, deps, kind, tasks.get(sid, ''))
    return out


def _evaluations(engine, sids) -> dict[str, list[tuple[int, str, str]]]:
    """사번 → [(연도, 종류, 등급)] — evaluations 의 넓은 표(2026_salary_grade 등)를 펼친다. 가장 최근 행 기준."""
    t = _table(engine, 'evaluations')
    if t is None or 'researcher_id' not in t.c.keys():
        return {}
    cols = [c for c in t.c.keys() if _EVAL_COL.match(c)]
    if not cols:
        return {}
    latest: dict[str, dict] = {}
    for part in _chunks(sorted(sids)):
        for r in _rows(engine, select(*_cols(t, 'researcher_id', 'is_current', 'valid_year', 'valid_month', *cols))
                       .where(t.c.researcher_id.in_(part))):
            sid = _s(r.get('researcher_id'))
            rank = (_s(r.get('is_current')) != 'N', _ym(r))
            if sid and (sid not in latest or rank >= latest[sid]['_rank']):
                latest[sid] = {**r, '_rank': rank}
    out: dict[str, list] = {}
    for sid, r in latest.items():
        for c in cols:
            v = _s(r.get(c))
            if v and v.lower() not in ('nan', 'none', '-'):
                m = _EVAL_COL.match(c)
                out.setdefault(sid, []).append((int(m.group(1)), EVAL_KINDS[m.group(2)], v[:50]))
    return out


def _leadership(engine, sids) -> dict[str, list[dict]]:
    """사번 → [{'year', 'group', 'scores': {역량: 점수}}]."""
    t = _table(engine, 'leadership')
    if t is None or not {'researcher_id', 'year'} <= set(t.c.keys()):
        return {}
    dims = [d for d in LEADERSHIP_DIMS if d in t.c.keys()]
    out: dict[str, list] = {}
    for part in _chunks(sorted(sids)):
        for r in _rows(engine, select(*_cols(t, 'researcher_id', 'year', 'evaluator_group', *dims))
                       .where(t.c.researcher_id.in_(part))):
            try:
                year = int(float(_s(r.get('year'))))
            except ValueError:
                continue
            scores = {}
            for d in dims:
                try:
                    scores[d] = round(float(r.get(d)), 2)
                except (TypeError, ValueError):
                    continue
            if scores:
                out.setdefault(_s(r['researcher_id']), []).append(
                    {'year': year, 'group': _s(r.get('evaluator_group'))[:30], 'scores': scores})
    return out


def _diff_label(name: str, changes: list[tuple[str, str, str]], note: str = '') -> str:
    parts = [f'{label} {old or "(없음)"} → {new or "(없음)"}' for label, old, new in changes]
    return f"{name}{note}: " + ' · '.join(parts)


_FIELD_LABELS = {'name': '이름', 'position': '직급', 'org': '조직', 'org_path': '상위 조직', 'assignment': '직책',
                 **people_sync.HR_FIELDS}


def _run(keys=None, apply: bool = True) -> dict:
    """불러오기 한 번 — keys 가 None 이면 모두, 아니면 고른 제안만 반영. apply=False 면 제안만 만들고 되돌린다.
    → {'items': [{'key','kind','label'}], 'total', 'execs', 'added', 'updated', 'former', 'skipped_exec',
       'career_added', 'eval_changed', 'leadership_changed'}"""
    chosen = (lambda k: True) if keys is None else (lambda k, ks=set(keys): k in ks)
    with db.SessionLocal() as s:
        people = list(s.scalars(select(Person)))
    manual = {p.source_id for p in people if p.role == 'leader' and p.source_id}
    execs = {p.source_id for p in people if p.role != 'leader' and p.source_id and p.hr_state != 'former'}
    with _people_db() as engine:
        leaders = fetch_leaders(engine)
        found = {L['source_id'] for L in leaders}
        sids = {L['source_id'] for L in leaders if not L['exec']} | manual
        extra = _researchers(engine, manual - found)
        extra_edu = _fetch_education(engine, list(extra))
        statuses = _status_for(engine, (manual | execs) - found)
        careers = _fetch_careers(engine, sids)
        evals = _evaluations(engine, sids)
        lead = _leadership(engine, sids)
    statuses.update({L['source_id']: L['status'] for L in leaders})
    now = datetime.now().replace(microsecond=0)
    items: list[dict] = []
    added, updated, former, skipped_exec = [], [], [], []
    from services.leaders import STATUS_COLUMNS, _loads
    with db.SessionLocal() as s:
        by_sid = {p.source_id: p for p in s.scalars(select(Person)) if p.source_id}
        excluded = set(s.scalars(select(LeaderExclusion.source_id)))
        seen = set()
        pending: dict[str, list] = {}  # sid → [(라벨, 옛 값, 새 값)] 칸 변경 (한 사람 = 제안 하나)
        apply_fields: dict[str, dict] = {}
        for L in leaders:
            sid = L['source_id']
            p = by_sid.get(sid)
            if sid in excluded and (p is None or (p.role == 'leader' and p.hr_state == 'former')):
                continue  # 리더 명단에서 뺀 사람 — 다시 추가하거나 지금 리더로 되돌리지 않는다 ('명단으로 되돌리기'로)
            if L['exec'] or (p is not None and p.role != 'leader'):  # 임원 — 임원 불러오기에서, 현황 칸만
                if p is None:
                    skipped_exec.append(L['name'])
                continue
            seen.add(sid)
            fields = {'name': L['name'], 'position': L['position'], 'org': L['org'], 'org_path': L['org_path'],
                      'assignment': L['assignment'], **{f: L[f] for f in HR_FIELDS}}
            if p is None:
                if not L['name']:
                    continue
                info = ' · '.join(x for x in (L['name'], L['assignment'], L['org'], L['position']) if x)
                items.append({'key': f'add:{sid}', 'kind': 'add', 'label': info})
                if chosen(f'add:{sid}'):
                    p = Person(source_id=sid, role='leader', hr_state='current', active=True, synced_at=now,
                               aliases='', leader_info=json.dumps(statuses.get(sid, {}), ensure_ascii=False),
                               **{k: v for k, v in fields.items() if v or k in ('position', 'org')})
                    s.add(p)
                    by_sid[sid] = p
                    added.append(p.name)
                continue
            ch = [(k, getattr(p, k) or '', v) for k, v in fields.items() if v and (getattr(p, k) or '') != v]
            pending.setdefault(sid, []).extend((_FIELD_LABELS.get(k, k), old, new) for k, old, new in ch)
            apply_fields[sid] = {k: new for k, _, new in ch}
            if p.hr_state != 'current':
                pending[sid].append(('상태', '지난 리더', '지금 리더'))
                apply_fields[sid]['hr_state'] = 'current'
        for sid, p in by_sid.items():
            if p.role == 'leader' and sid not in seen and sid in manual - found:
                r = extra.get(sid)
                if r:  # 직접 추가한 리더 — 빈 칸만 채운다
                    vals = {'position': _s(r.get('position')), 'org': _s(r.get('department')),
                            **{f: _s(r.get(f)) for f in HR_FIELDS if f != 'education'}, 'education': extra_edu.get(sid, '')}
                    fill = {k: v for k, v in vals.items() if v and not (getattr(p, k) or '')}
                    if fill:
                        pending.setdefault(sid, []).extend((_FIELD_LABELS.get(k, k), '', v) for k, v in fill.items())
                        apply_fields.setdefault(sid, {}).update(fill)
            st = statuses.get(sid)
            if st is not None and p.id is not None:  # 현황 칸 — 화면에서 고친 칸은 고친 값이 보이므로 빼고
                old, manual_cols = _loads(p.leader_info), _loads(p.leader_manual)
                diff = [(c, str(old.get(c) or ''), str(st.get(c) or '')) for c in STATUS_COLUMNS
                        if c not in ('사원번호', '성명') and c not in manual_cols
                        and str(old.get(c) or '') != str(st.get(c) or '')]
                if diff or not p.leader_info or old != st:  # 정렬 열쇠처럼 안 보이는 값만 바뀌어도 (묻지 않고)
                    pending.setdefault(sid, []).extend(diff)
                    apply_fields.setdefault(sid, {})['leader_info'] = json.dumps(st, ensure_ascii=False)
        for sid, ch in pending.items():
            p = by_sid[sid]
            fields = apply_fields.get(sid, {})
            if not fields:
                continue
            visible = [c for c in ch if c[1] != c[2]]
            if not visible:  # 처음 현황 칸을 채우는 것 등 — 보여 줄 변경이 없으면 묻지 않고
                for k, v in fields.items():
                    setattr(p, k, v)
                continue
            note = ' (임원)' if p.role != 'leader' else ''
            from components.change_review import kind_of
            # 바뀌는 값 하나하나 — 'cell:<사번>:<항목>' 을 골라 그 값만 반영할 수 있다 (components/change_review.py)
            cells = [{'key': f'cell:{sid}:{lab}', 'kind': kind_of(o, n), 'name': p.name + note, 'column': lab,
                      'old': o, 'new': n} for lab, o, n in visible]
            items.append({'key': f'set:{sid}', 'kind': 'set', 'label': _diff_label(p.name, visible, note),
                          'cells': cells})
            labels = {lab for lab, _, _ in visible}
            picked = labels if chosen(f'set:{sid}') else {lab for lab in labels if chosen(f'cell:{sid}:{lab}')}
            new_info = json.loads(fields['leader_info']) if 'leader_info' in fields else None
            for k, v in fields.items():  # 사람 칸 (이름·직급·조직·상태 등) — 고른 것만
                if k == 'leader_info':
                    continue
                lab = '상태' if k == 'hr_state' else _FIELD_LABELS.get(k, k)
                if lab in picked or lab not in labels:
                    setattr(p, k, v)
            if new_info is not None:  # 현황 칸 — 고른 칸과 안 보이는 값(정렬 열쇠 등)만 새 값으로, 나머지는 그대로
                info = _loads(p.leader_info)
                info.update({k: v for k, v in new_info.items()
                             if k.startswith('_') or k in picked or k not in labels})
                p.leader_info = json.dumps(info, ensure_ascii=False)
            if picked:
                p.synced_at = now
                updated.append(p.name)
        for sid, p in by_sid.items():
            if p.role == 'leader' and sid not in seen and p.hr_state == 'current' and p.id is not None:
                items.append({'key': f'former:{sid}', 'kind': 'former',
                              'label': f'{p.name} {p.assignment or ""} — 리더급(보직장·R.Master)에서 빠짐 → 지난 리더로'.strip()})
                if chosen(f'former:{sid}'):
                    p.hr_state = 'former'
                    former.append(p.name)
        s.flush()
        existing = _existing_keys(s, None)
        career_added = eval_changed = lead_n = 0
        do_extras = not apply or chosen('extras')  # 제안 때는 세어 보고 되돌린다
        for sid, p in by_sid.items():
            if not do_extras or p.role != 'leader' or p.id is None:
                continue
            career_added += save_careers(s, p, careers, existing)
            for year, kind, grade in evals.get(sid, []):
                eval_changed += profile.upsert_evaluation(s, p.id, year, kind, grade, source='sait')
            for x in lead.get(sid, []):
                row = s.scalar(select(PersonLeadership).where(PersonLeadership.person_id == p.id,
                                                              PersonLeadership.year == x['year'],
                                                              PersonLeadership.evaluator_group == x['group']))
                scores = json.dumps(x['scores'], ensure_ascii=False)
                if row is None:
                    s.add(PersonLeadership(person_id=p.id, year=x['year'], evaluator_group=x['group'], scores=scores))
                    lead_n += 1
                elif row.scores != scores:
                    row.scores = scores
                    lead_n += 1
        if career_added or eval_changed or lead_n:
            items.append({'key': 'extras', 'kind': 'extras',
                          'label': f'경력·발령 {career_added}건 · 평가 {eval_changed}건 · 리더십진단 {lead_n}건 새로 들어오거나 바뀜'})
        if apply:
            s.commit()
        else:
            s.rollback()
    return {'items': items, 'total': len(leaders), 'execs': sum(L['exec'] for L in leaders), 'added': added,
            'updated': updated, 'former': former, 'skipped_exec': skipped_exec, 'career_added': career_added,
            'eval_changed': eval_changed, 'leadership_changed': lead_n}


# ── 보직·직책 기간 (services/leader_terms.py) ─────────────────────────

def _prev_day(iso: str) -> str:
    try:
        return (date.fromisoformat(iso) - timedelta(days=1)).isoformat()
    except ValueError:
        return iso


def _full_date(iso: str) -> str:
    """'2024-03' → '2024-03-01' (스냅샷 날짜에 날이 없으면 그달 1일)."""
    return iso + '-01' if len(iso) == 7 else iso


def _row_levels(r: dict) -> tuple[dict[int, str], int]:
    """스냅샷 행 하나의 조직 경로 {단계: 이름}과 단계 — 그때 이름 그대로."""
    lv = {i: _s(r.get(k)) for i, k in enumerate(_LEVELS, start=1) if _s(r.get(k))}
    try:
        layer = int(float(_s(r.get('team_layer')) or 0))
    except ValueError:
        layer = 0
    layer = layer or (max(lv) if lv else 0)
    if layer:
        lv[layer] = _own_name(r) or lv.get(layer, '')
        lv = {k: v for k, v in lv.items() if k <= layer}
    return lv, layer


def _post_runs(orgs: '_Orgs') -> list[dict]:
    """조직마다 스냅샷 이력에서 같은 사람이 이어서 직책자였던 구간 → 보직 기간.
    다음 스냅샷에서 직책자가 바뀌거나 조직이 지워지면 그 전날로 끝, 지금도 맡고 있으면 끝 없음."""
    out = []
    for dep, hist in orgs.history.items():
        cur = None
        for r in hist:
            d = _full_date(_iso(_date_key(r)))
            if not d:
                continue
            sid, deleted = _s(r.get('researcher_id')), _s(r.get('deleted')).upper() == 'Y'
            if cur and (deleted or sid != cur['sid']):
                cur['end'] = _prev_day(d)
                out.append(cur)
                cur = None
            if cur is None and sid and not deleted:
                cur = {'sid': sid, 'dep': dep, 'start': d, 'end': ''}
            if cur:
                cur['row'] = r
        if cur:
            out.append(cur)
    for x in out:
        r = x.pop('row')
        lv, layer = _row_levels(r)
        x.update({'title': _s(r.get('assignment_name')), 'org': _own_name(r), 'levels': lv, 'layer': layer,
                  'name': _s(r.get('name')), 'work_type': _s(r.get('work_type')),
                  'order': orgs.order(x['dep']) if x['dep'] in orgs.nodes else []})
    return out


def _exec_runs(engine) -> list[dict]:
    """researchers 의 달마다 직급(CL)이 임원 직급(EXEC_ORG_POSITIONS)이었던 이어진 달 → '임원/Master' 직책 기간.
    표의 가장 최근 달까지 이어지면 끝 없음."""
    t = _table(engine, 'researchers')
    if t is None:
        return []
    canon = _canonical_positions()
    months: dict[str, set] = {}
    names: dict[str, str] = {}
    latest = (0, 0)
    for r in _rows(engine, select(*_cols(t, 'researcher_id', 'name', 'position', 'valid_year', 'valid_month'))):
        ym = _ym(r)
        latest = max(latest, ym)
        if _s(r.get('position')).lower() in canon and ym != (0, 0):
            sid = _s(r.get('researcher_id'))
            months.setdefault(sid, set()).add(ym)
            names[sid] = _s(r.get('name')) or names.get(sid, '')
    out = []
    for sid, ms in months.items():
        run = []
        for ym in sorted(ms):
            if run and (ym[0] * 12 + ym[1]) - (run[-1][0] * 12 + run[-1][1]) > 1:
                out.append((sid, run))
                run = []
            run.append(ym)
        if run:
            out.append((sid, run))
    res = []
    for sid, run in out:
        (y0, m0), (y1, m1) = run[0], run[-1]
        nxt = date(y1 + (m1 == 12), m1 % 12 + 1, 1)
        res.append({'sid': sid, 'name': names.get(sid, ''), 'title': leader_codes.EXEC, 'start': f'{y0:04d}-{m0:02d}-01',
                    'end': '' if (y1, m1) >= latest else (nxt - timedelta(days=1)).isoformat()})
    return res


def _overlaps(a: dict, b) -> bool:
    return (not a['end'] or not b.start or a['end'] >= b.start) and (not b.end or not a['start'] or b.end >= a['start'])


def sync_terms(engine=None) -> dict:
    """People in SAIT 이력으로 보직·직책 기간을 다시 만든다 — 불러온 기간(source='sait')은 지우고 새로, 사람이 고친 기간과
    직접 넣은 기간은 그대로 (그것과 겹치는 같은 조직·같은 직책의 불러온 기간은 넣지 않는다). 이 앱에 없는 지난 직책자는
    '지난 리더'로 만든다(기록·기간 추적용) — 지금 맡고 있는데 이 앱에 없는 사람은 불러오기 제안에서 고를 때 들어온다. 리더급에서 뺀 사번(LeaderExclusion)은 건너뛴다.
    → {'posts': n, 'titles': n, 'people_added': n}"""
    from services.db import LeaderTerm
    from services.leaders import _loads
    if engine is None:
        with _people_db() as e:
            return sync_terms(e)
    from services import leader_terms
    leader_terms.migrate_titles()  # 예전 직책 이름 → 코드 값 (겹침을 같은 이름으로 견주게)
    orgs = _Orgs(engine)
    posts, titles = _post_runs(orgs), _exec_runs(engine)
    n_posts = n_titles = added = 0
    with db.SessionLocal() as s:
        excluded = set(s.scalars(select(LeaderExclusion.source_id)))
        by_sid = {p.source_id: p for p in s.scalars(select(Person)) if p.source_id}
        carry: dict[tuple, dict] = {}  # 값만 고친 불러온 기간 → 다시 만든 같은 기간에 값을 옮긴다
        for t in s.scalars(select(LeaderTerm).where(LeaderTerm.source == 'sait', LeaderTerm.edited.is_(False))):
            vals = {k: v for k, v in _loads(t.values).items() if k != '_sait'}
            if vals:
                carry[(t.person_id, t.kind, t.dep_id or t.title or '', t.start or '')] = vals
            s.delete(t)
        s.flush()
        keep: dict[int, list] = {}
        for t in s.scalars(select(LeaderTerm)):
            keep.setdefault(t.person_id, []).append(t)

        def person(sid, name, current):
            """지금 맡고 있는데 이 앱에 없는 사람은 만들지 않는다 — 불러오기 제안에서 고른 사람만 들어오게."""
            nonlocal added
            p = by_sid.get(sid)
            if p is None and current:
                return None
            if p is None:
                p = Person(name=name or sid, role='leader', source_id=sid, hr_state='former', active=True)
                s.add(p)
                s.flush()
                by_sid[sid] = p
                added += 1
            return p
        for x in posts:
            if x['sid'] in excluded:
                continue
            p = person(x['sid'], x['name'], not x['end'])
            if p is None:
                continue
            if any(t.kind == '보직' and (t.dep_id == x['dep'] or (not t.dep_id and t.org == x['org'])) and _overlaps(x, t)
                   for t in keep.get(p.id, [])):
                continue
            vals = dict(carry.get((p.id, '보직', x['dep'] or '', x['start'] or ''), {}))
            if x['work_type']:
                vals['_sait'] = {'구분': x['work_type']}
            if x['order'] and not vals.get('_order'):
                vals['_order'] = x['order']
            s.add(LeaderTerm(person_id=p.id, kind='보직', title=x['title'], dep_id=x['dep'], org=x['org'],
                             org_levels=json.dumps({str(k): v for k, v in x['levels'].items()}, ensure_ascii=False),
                             layer=x['layer'], start=x['start'], end=x['end'], source='sait',
                             values=json.dumps(vals, ensure_ascii=False) if vals else ''))
            n_posts += 1
        for x in titles:
            if x['sid'] in excluded:
                continue
            p = person(x['sid'], x['name'], not x['end'])
            if p is None:
                continue
            if any(t.kind == '직책' and t.title == x['title'] and _overlaps(x, t) for t in keep.get(p.id, [])):
                continue
            tv = carry.get((p.id, '직책', x['title'], x['start'] or ''))
            s.add(LeaderTerm(person_id=p.id, kind='직책', title=x['title'], start=x['start'], end=x['end'],
                             source='sait', values=json.dumps(tv, ensure_ascii=False) if tv else ''))
            n_titles += 1
        s.commit()
    return {'posts': n_posts, 'titles': n_titles, 'people_added': added}


def plan_leaders() -> dict:
    """불러올 내용을 '제안'만 — DB 는 그대로. People in SAIT 를 못 읽으면 SyncError."""
    return _run(apply=False)


def _keep_version(res: dict, by: str = '') -> dict:
    """반영으로 현황이 바뀌었으면 오늘 유효일 버전을 남긴다 (services/leader_versions.py)."""
    from services import leader_versions
    try:
        v = leader_versions.save_if_changed(by=by, note='SAIT 불러오기')
    except Exception:  # noqa: BLE001 — 버전 저장 때문에 불러오기가 실패하면 안 된다
        v = None
    return {**res, 'version': v['valid_date'] if v else ''}


def _with_terms(res: dict) -> dict:
    """반영 뒤 보직·직책 기간도 다시 (실패해도 불러오기는 그대로). 처음이면 지금 명단의 R.Master·직접 넣은 리더·
    손으로 넣은 칸도 기간으로 옮긴다."""
    from services import leader_terms
    first = not leader_terms.has_terms()
    try:
        terms = sync_terms()
        if first:
            terms['seeded'] = leader_terms.seed_from_current(merge=True)
        return {**res, 'terms': terms}
    except SyncError as e:
        return {**res, 'terms': {'error': str(e)}}


def apply_leaders(keys, by: str = '') -> dict:
    """plan_leaders 의 제안 중 keys 로 고른 것만 반영 (그 사이 바뀐 것은 지금 값으로 다시 맞춰 고른 것만)."""
    return _keep_version(_with_terms(_run(list(keys or []), apply=True)), by)


def sync_leaders() -> dict:
    """제안을 모두 반영 (테스트·스크립트용)."""
    return _keep_version(_with_terms(_run(None, apply=True)))
