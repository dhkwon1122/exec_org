"""임원 정보 엑셀 일괄 업로드.

1) 파일(xlsx/csv)의 첫 행을 제목으로 읽는다.
2) 제목마다 DB 의 어느 칸에 넣을지 정한다(매칭).
   - 규칙으로 확실한 것: 사번·성명·직위 같은 정해진 이름, '25mbo'·'2024 임원종합평가' 같은 평가 제목(연도+종류)
   - 나머지는 사내 LLM 이 제목·예시 값을 보고 판단 (LLM 이 없으면 '새 항목'으로)
   - 기존 칸이 없으면 미리 만든다: 처음 보는 평가 종류는 새 종류로, 그 밖의 제목은 '추가 항목'으로
   화면에서 열마다 매칭을 바꿀 수 있다.
3) 사번(없으면 성명)으로 임원을 찾아 값을 넣는다. 빈 칸은 건드리지 않는다.

role='leader'(리더 엑셀 업로드, /leaders/import)면 리더급 현황 칸(services/leaders.py STATUS_COLUMNS — Platform·그룹·
과제구분 등)도 맞출 수 있다 — 'status:<칸>' 은 화면에서 고친 값과 같이 leader_manual 에 넣어 불러오기를 다시 해도 유지된다.
없는 사람을 새로 추가하면 리더(role='leader', 직접 추가)로 만든다.
"""
import json
import base64
import csv
import io
import re
from datetime import date, datetime

from sqlalchemy import select

from services import db, llm, profile, store
from services.db import Person, PersonAttribute, PersonEvaluation, PersonHighlight

# 사람 정보 칸 — target 'field:<이름>'
PERSON_FIELDS = {
    'position': '직위(CL)', 'org': '소속', 'employment_status': '재직상태', 'birth_year': '출생연도',
    'hire_date': '입사일', 'promotion_date': '승격일', 'education': '최종학력', 'aliases': '별칭', 'note': '메모',
}
KEYS = {'source_id': '사번', 'name': '성명'}

# 제목 → 칸 (공백·밑줄 없애고 소문자로 비교)
SYNONYMS = {
    'key:source_id': ['사번', '사원번호', '직원번호', '임직원번호', 'researcherid', 'employeeid', 'empno', 'id'],
    'key:name': ['성명', '이름', '임원명', '성함', 'name'],
    'field:position': ['직위', '직급', 'cl', '직급명', '직위명', 'position'],
    'field:org': ['소속', '부서', '부서명', '소속부서', '현소속부서명', '조직', 'department', 'org'],
    'field:employment_status': ['재직상태', '재직상태명', '재직여부', '상태'],
    'field:birth_year': ['출생연도', '생년', '출생년도', '생년도', 'birthyear'],
    'field:hire_date': ['입사일', '입사일자', '그룹입사일', '근속기준일', '근속기준일_그룹입사일', 'hiredate'],
    'field:promotion_date': ['승격일', '승격일자', '승격산정기준일자', '승진일', '임원선임일', '선임일'],
    'field:education': ['최종학력', '학력'],
    'field:aliases': ['별칭', '호칭'],
    'field:note': ['메모', '비고', '참고'],
    'ignore': ['no', '번호', '순번', '연번', '순서', '#'],
    'highlights': ['주요이력', '주요경력', '주요 이력', '경력사항', '주요경력사항', '이력'],
}
EVAL_ALIASES = {'mbo': 'MBO', '임원종합평가': '임원종합평가', '종합평가': '임원종합평가', '종합': '임원종합평가'}


def _norm(h: str) -> str:
    return re.sub(r'[\s_\-()\[\]./]', '', str(h or '')).lower()


def cell_str(v) -> str:
    if v is None:
        return ''
    if isinstance(v, datetime):
        return v.strftime('%Y-%m-%d')
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = str(v).strip()
    return '' if s.lower() in ('nan', 'none') else s


# ── 파일 읽기 ──────────────────────────────────────────────────────────

class ImportError_(ValueError):
    pass


_OLE = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'  # 옛 xls·암호 걸린 xlsx·일부 DRM 파일의 머리
_DRM_MSG = ('암호나 보안(DRM)이 걸린 파일이라 열 수 없습니다 — 엑셀에서 보안 해제(또는 "다른 이름으로 저장" → '
            'Excel 통합 문서 .xlsx / CSV)한 뒤 올려 주세요.')


def _sheets_xlsx(data: bytes) -> list[tuple[str, list[list]]]:
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001
        if data[:8] == _OLE:
            raise ImportError_(_DRM_MSG) from e
        if data[:2] != b'PK':  # 엑셀(zip) 파일이 아님 — 보안 프로그램이 감싼 파일 등
            raise ImportError_(_DRM_MSG) from e
        raise ImportError_(f'엑셀 파일을 열 수 없습니다: {type(e).__name__}') from e
    out = []
    for ws in wb.worksheets:
        try:
            ws.reset_dimensions()  # 크기 정보가 틀린 파일(시스템에서 내려받은 엑셀 등)도 끝까지 읽게
        except AttributeError:
            pass
        out.append((ws.title, [list(r) for r in ws.iter_rows(values_only=True)]))
    wb.close()
    return out


def _sheets_xls(data: bytes) -> list[tuple[str, list[list]]]:
    try:
        import xlrd
    except ImportError as e:
        raise ImportError_('옛 엑셀(.xls)을 읽을 수 없습니다 — xlsx 로 저장해 올려 주세요.') from e
    try:
        book = xlrd.open_workbook(file_contents=data)
    except Exception as e:  # noqa: BLE001
        raise ImportError_(_DRM_MSG) from e
    out = []
    for sh in book.sheets():
        rows = []
        for i in range(sh.nrows):
            row = []
            for c in sh.row(i):
                v = c.value
                if c.ctype == xlrd.XL_CELL_DATE:
                    try:
                        v = xlrd.xldate.xldate_as_datetime(v, book.datemode)
                    except Exception:  # noqa: BLE001
                        pass
                row.append(v)
            rows.append(row)
        out.append((sh.name, rows))
    return out


def _header_score(row: list[str]) -> int:
    """제목 행다운 정도 — 아는 제목(사번·성명·평가·리더급 현황 칸 등)이 많을수록 높다."""
    score = 0
    for h in row:
        if h and (rule_match(h, [], 'leader') or rule_match(h, [])):
            score += 3
        elif h:
            score += 0 if len(h) > 30 else 1
    return score


def _pick_table(sheets: list[tuple[str, list[list]]]) -> tuple[str, list[list[str]]]:
    """시트마다 앞 15행 중 제목 행을 찾아(위에 제목·안내 행이 있어도) 가장 그럴듯한 시트·행부터."""
    best = None
    for name, raw in sheets:
        table = [[cell_str(v) for v in r] for r in raw if any(cell_str(v) for v in r)]
        for i, row in enumerate(table[:15]):
            if sum(1 for h in row if h) < 2:
                continue
            score = _header_score(row)
            if best is None or score > best[0]:
                best = (score, name, table[i:])
    if best is None:
        raise ImportError_('제목 행과 데이터가 있어야 합니다 (제목 행에 두 칸 이상).')
    return best[1], best[2]


def parse_upload(contents: str, filename: str) -> dict:
    """dcc.Upload 내용 → {'headers', 'rows', 'sheet', 'skipped'} — 시트·제목 행을 찾아 읽는다(빈 행 제외).
    xlsx·xlsm·xls·csv. 암호·보안(DRM) 파일은 알아볼 수 있게 알린다."""
    try:
        data = base64.b64decode(contents.split(',', 1)[1])
    except (IndexError, ValueError) as e:
        raise ImportError_('파일을 읽을 수 없습니다.') from e
    if not data:
        raise ImportError_('빈 파일입니다.')
    name = (filename or '').lower()
    if name.endswith('.csv'):
        for enc in ('utf-8-sig', 'cp949'):
            try:
                sheets = [('CSV', list(csv.reader(io.StringIO(data.decode(enc)))))]
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ImportError_('CSV 인코딩을 알 수 없습니다 (UTF-8 또는 CP949).')
    elif name.endswith(('.xlsx', '.xlsm')):
        sheets = _sheets_xlsx(data)
    elif name.endswith('.xls'):
        sheets = _sheets_xls(data) if data[:8] == _OLE else _sheets_xlsx(data)  # 이름만 xls 인 xlsx 도
    else:
        raise ImportError_('xlsx·xls·csv 파일만 올릴 수 있습니다.')
    sheet, table = _pick_table(sheets)
    if len(table) < 2:
        raise ImportError_('제목 행 아래에 데이터가 없습니다.')
    headers = table[0]
    while headers and not headers[-1]:
        headers.pop()
    width = len(headers)
    rows = [(r + [''] * width)[:width] for r in table[1:]]
    return {'headers': [h or f'(제목 없음 {i + 1})' for i, h in enumerate(headers)], 'rows': rows,
            'sheet': sheet if len(sheets) > 1 else ''}


# ── 매칭 ──────────────────────────────────────────────────────────────

def eval_target(kind: str, year: int) -> str:
    return f'eval:{kind}:{year}'


def parse_target(t: str) -> tuple:
    """'eval:MBO:2025' → ('eval', 'MBO', 2025), 'attr:취미' → ('attr', '취미'), 'field:org' → ('field', 'org')."""
    parts = (t or 'ignore').split(':', 2)
    if parts[0] == 'eval' and len(parts) == 3 and parts[2].isdigit():
        return 'eval', parts[1], int(parts[2])
    if parts[0] in ('key', 'field', 'attr', 'status') and len(parts) >= 2:
        return parts[0], ':'.join(parts[1:])
    if parts[0] == 'highlights':
        return ('highlights',)
    return ('ignore',)


def target_label(t: str) -> str:
    p = parse_target(t)
    if p[0] == 'key':
        return f'{KEYS.get(p[1], p[1])} (사람 찾기)'
    if p[0] == 'field':
        return PERSON_FIELDS.get(p[1], p[1])
    if p[0] == 'status':
        from services.leaders import label
        return f'리더급 현황 · {label(p[1])}'
    if p[0] == 'eval':
        return f'평가 · {p[2]} {p[1]}'
    if p[0] == 'attr':
        return f'추가 항목 · {p[1]}'
    if p[0] == 'highlights':
        return '주요 이력 (한 줄에 하나, 기존 것을 바꿈)'
    return '무시'


def _eval_from_header(h: str) -> tuple[str, int] | None:
    """'25mbo' / 'MBO 2024' / '2024년 임원종합평가' / "'23 종합" → (종류, 연도). 연도 + 평가 단서가 있어야 한다."""
    raw = str(h or '').strip()
    m = re.search(r"(?<!\d)'?((?:19|20)\d{2}|\d{2})(?!\d)\s*년?", raw)
    if not m:
        return None
    year = profile.normalize_year(m.group(1))
    rest = (raw[:m.start()] + ' ' + raw[m.end():]).strip(" _-·.()[]'년도")
    key = _norm(rest)
    kind = None
    for alias, k in EVAL_ALIASES.items():
        if alias in key:
            kind = k
            break
    if kind is None and ('평가' in rest or '등급' in rest):
        kind = re.sub(r'\s*(등급|결과)$', '', rest).strip()
        if _norm(kind) in ('평가', '평가등급', '등급', ''):  # 어떤 평가인지 모름 → AI·사람이 정한다
            kind = None
    return (kind, year) if kind and year else None


def _db_columns() -> tuple[str, ...]:
    """기본으로 올리지 않는 칸 — People in SAIT 에서 읽는 칸·계산하는 칸. 내려받은 엑셀을 다시 올릴 때 예전 값이
    새 SAIT 값을 덮지 않게 '무시'로 두되, 매칭에서 그 칸을 고르면 엑셀 값으로 고친다(계산하는 칸은 빼고)."""
    from services.leaders import FROM_DB
    return FROM_DB


def _status_columns() -> list[str]:
    from services.leaders import STATUS_COLUMNS
    return STATUS_COLUMNS


def rule_match(header: str, attrs: list[str], role: str = 'exec') -> str | None:
    n = _norm(header)
    if role == 'leader':  # 리더급 현황 칸 이름 그대로면 그 칸 (사원번호·성명은 사람 찾기, 계산하는 칸은 무시)
        from services.leaders import FROM_DB, label
        for c in _status_columns():
            if n in (_norm(c), _norm(label(c))):  # 원래 이름이나 화면에서 바꾼 이름
                return {'사원번호': 'key:source_id', '성명': 'key:name'}.get(c, 'ignore' if c in FROM_DB else f'status:{c}')
    for target, words in SYNONYMS.items():
        if n in {_norm(w) for w in words}:
            return target
    ev = _eval_from_header(header)
    if ev:
        return eval_target(*ev)
    if header.strip() in attrs:
        return f'attr:{header.strip()}'
    return None


MAP_SYSTEM = """너는 인사 데이터 담당자다. 엑셀 열 제목과 예시 값을 보고, 임원 DB 의 어느 칸에 넣을지 판단한다.
DB 칸:
- key:source_id (사번) / key:name (성명) — 임원을 찾는 열
- field:position(직위·CL), field:org(소속), field:employment_status(재직상태), field:birth_year(출생연도),
  field:hire_date(입사일), field:promotion_date(승격·선임일), field:education(최종학력), field:aliases(별칭), field:note(메모)
- highlights — 주요 이력·경력 요약(여러 줄 글)
- eval:<종류>:<연도> — 연도별 평가 등급. 종류는 기존 종류 중 고르고({kinds}), 맞는 게 없으면 새 종류 이름을 쓴다.
  2자리 연도(25)는 2025 로.
- attr:<이름> — 위에 맞는 칸이 없을 때 새 추가 항목. 기존 추가 항목: {attrs}{status}
- ignore — 순번·합계처럼 저장할 필요 없는 열
반드시 JSON 만 출력: {{"columns": [{{"index": 0, "target": "...", "reason": "짧은 근거"}}]}}"""


def ai_match(headers: list[str], samples: list[list[str]], idx: list[int], attrs: list[str],
             role: str = 'exec') -> dict[int, tuple[str, str]]:
    lines = []
    for i in idx:
        ex = [s[i] for s in samples if i < len(s) and s[i]][:3]
        lines.append(f'{i}: "{headers[i]}" 예시: {ex}')
    status = ('\n- status:<칸> — 리더급 현황 칸(조직·직책 정보). 칸: ' + ', '.join(_status_columns()[1:5] + _status_columns()[6:])
              if role == 'leader' else '')
    raw = llm.chat(MAP_SYSTEM.format(kinds=', '.join(profile.eval_kinds()), attrs=', '.join(attrs) or '없음',
                                     status=status), '열 목록:\n' + '\n'.join(lines))
    out = {}
    for c in llm._extract_json(raw).get('columns') or []:
        try:
            i = int(c.get('index'))
        except (TypeError, ValueError):
            continue
        t = str(c.get('target') or '').strip()
        p = parse_target(t)
        if i in idx and (p[0] != 'ignore' or t == 'ignore'):
            if p[0] == 'field' and p[1] not in PERSON_FIELDS or p[0] == 'key' and p[1] not in KEYS:
                continue
            if p[0] == 'status' and (role != 'leader' or p[1] not in _status_columns()):
                continue
            if p[0] == 'status':
                from services.leaders import COMPUTED
                if p[1] in COMPUTED:
                    continue
            out[i] = (t, str(c.get('reason') or '')[:100])
    return out


def suggest_mapping(headers: list[str], rows: list[list[str]], use_ai: bool = True, role: str = 'exec') -> list[dict]:
    """열마다 {'index','header','target','source'(rule/ai/new),'reason','samples'}."""
    attrs = profile.attribute_names()
    out, todo = [], []
    for i, h in enumerate(headers):
        t = rule_match(h, attrs, role)
        db_col = role == 'leader' and t == 'ignore' and _norm(h) in {_norm(c) for c in _db_columns()}
        out.append({'index': i, 'header': h, 'target': t or f'attr:{h.strip()}', 'source': 'rule' if t else 'new',
                    'reason': ('계산하는 칸이라 올리지 않음' if h.strip() == '보직 수행기간' else
                               'People in SAIT 에서 읽는 칸이라 기본은 무시 — 엑셀 값으로 고치려면 이 칸을 고르세요') if db_col
                    else '제목 규칙' if t else '맞는 칸이 없어 새 추가 항목으로',
                    'samples': [r[i] for r in rows if r[i]][:3]})
        if not t:
            todo.append(i)
    if todo and use_ai and llm.is_configured():
        try:
            for i, (t, reason) in ai_match(headers, rows[:5], todo, attrs, role).items():
                out[i].update(target=t, source='ai', reason=reason or 'AI 판단')
        except llm.LLMError as e:
            for i in todo:
                out[i]['reason'] = f'AI 판단 실패({e}) — 새 추가 항목으로'
    return out


def target_options(mapping: list[dict], role: str = 'exec') -> list[dict]:
    """매칭 드롭다운 — 고정 칸 (+ 리더급 현황 칸) + 평가(기존 종류 × 파일에 나온 연도) + 추가 항목 + 무시."""
    opts = [{'label': target_label(f'key:{k}'), 'value': f'key:{k}'} for k in KEYS]
    if role == 'leader':
        from services.leaders import COMPUTED
        opts += [{'label': target_label(f'status:{c}'), 'value': f'status:{c}'}
                 for c in _status_columns() if c not in ('사원번호', '성명', *COMPUTED)]
    opts += [{'label': v, 'value': f'field:{k}'} for k, v in PERSON_FIELDS.items()]
    opts.append({'label': target_label('highlights'), 'value': 'highlights'})
    years = sorted({parse_target(m['target'])[2] for m in mapping if parse_target(m['target'])[0] == 'eval'}
                   | {date.today().year - 1}, reverse=True)
    kinds = profile.eval_kinds() + sorted({parse_target(m['target'])[1] for m in mapping
                                          if parse_target(m['target'])[0] == 'eval'} - set(profile.eval_kinds()))
    opts += [{'label': target_label(eval_target(k, y)), 'value': eval_target(k, y)} for y in years for k in kinds]
    names = sorted(set(profile.attribute_names()) | {parse_target(m['target'])[1] for m in mapping
                                                     if parse_target(m['target'])[0] == 'attr'})
    opts += [{'label': target_label(f'attr:{n}'), 'value': f'attr:{n}'} for n in names]
    opts.append({'label': '무시', 'value': 'ignore'})
    seen, uniq = set(), []
    for o in opts:
        if o['value'] not in seen:
            seen.add(o['value'])
            uniq.append(o)
    return uniq


# ── 반영 ──────────────────────────────────────────────────────────────

def _field_value(field: str, v: str) -> str:
    if field == 'birth_year':
        m = re.search(r'(19|20)\d{2}', v)
        return m.group(0) if m else v[:4]
    if field in ('hire_date', 'promotion_date'):
        d = profile.normalize_date(v[:10])
        return d.replace('.', '-') if re.match(r'^\d{4}\.\d{2}\.\d{2}$', d) else v[:10]
    return v


def exclude_columns(targets: list[str], use: list | None) -> list[str]:
    """체크를 푼 열(use 가 거짓)은 '무시'로 — 그 열의 값은 읽지도 바꾸지도 않는다."""
    use = list(use or [])
    return [t if (i >= len(use) or use[i]) else 'ignore' for i, t in enumerate(targets)]


def run(table: dict, targets: list[str], create_missing: bool = False, apply: bool = False,
        by: str = '', role: str = 'exec', skip=None) -> dict:
    """apply=False 면 미리보기(DB 변경 없음), True 면 반영. 결과 요약을 돌려준다.
    role='leader' 면 새로 추가하는 사람은 리더로, status:<칸> 은 리더급 현황 고친 값으로.
    결과 'cells' = 바뀌는 값 하나하나 [{'key','kind','name','column','old','new'}] (components/change_review.py).
    skip: 반영에서 뺄 key — '<행>:<칸>' 은 그 값만, '<행>:__new' 는 새 사람 추가를 뺀다(그 행 전체)."""
    from components.change_review import kind_of
    skip = set(skip or [])
    headers, rows = table['headers'], table['rows']
    parsed = [parse_target(t) for t in targets]
    key_sid = next((i for i, p in enumerate(parsed) if p == ('key', 'source_id')), None)
    key_name = next((i for i, p in enumerate(parsed) if p == ('key', 'name')), None)
    if key_sid is None and key_name is None:
        raise ImportError_('사람을 찾을 열(사번 또는 성명)이 없습니다 — 한 열을 "사번" 또는 "성명"으로 맞추세요.')
    result = {'rows': len(rows), 'matched': 0, 'created': [], 'promoted': [], 'unmatched': [], 'ambiguous': [], 'cells': [],
              'changes': {target_label(t): 0 for t, p in zip(targets, parsed) if p[0] not in ('ignore', 'key')}}
    from services import leader_terms
    to_terms: list[tuple[int, str, str]] = []  # 오늘 맡은 보직·직책 기간이 있는 사람의 현황 칸 — 저장 뒤 기간에
    with db.SessionLocal() as s:
        people = list(s.scalars(select(Person)))
        by_sid = {p.source_id: p for p in people if p.source_id}
        by_name: dict[str, list[Person]] = {}
        for p in people:
            by_name.setdefault(p.name, []).append(p)
        for ri, r in enumerate(rows):
            # 엑셀이 숫자로 읽어 앞자리 0 을 지운 사번도 8자리로 (People in SAIT 와 같게)
            sid = store.norm_sid(r[key_sid]) if key_sid is not None else ''
            name = r[key_name].strip() if key_name is not None else ''
            p = by_sid.get(sid) if sid else None
            if p is None and not sid and name:
                cands = by_name.get(name, [])
                if len(cands) > 1:
                    result['ambiguous'].append(name)
                    continue
                p = cands[0] if cands else None
            if p is None:
                if create_missing and name:
                    result['cells'].append({'key': f'{ri}:__new', 'kind': '새 사람', 'name': name, 'column': '(새로 추가)',
                                            'old': '', 'new': sid or name})
                    if f'{ri}:__new' in skip:  # 새 사람을 넣지 않기로 — 그 행은 건너뛴다
                        continue
                    p = Person(name=name, source_id=sid, position='', org='', aliases='', note='',
                               role='leader' if role == 'leader' else '')
                    if apply:
                        s.add(p)
                        s.flush()
                    if sid:
                        by_sid[sid] = p
                    by_name.setdefault(name, []).append(p)
                    result['created'].append(name)
                else:
                    result['unmatched'].append(sid or name or '(빈 행)')
                    continue
            if role != 'leader' and p.role == 'leader' and sid:  # 임원 엑셀에 같은 사번의 리더 — 임원이 됨 (기록은 그대로)
                result['promoted'].append(p.name)
                if apply:
                    p.role, p.exec_manual, p.active = '', date.today().isoformat(), True
                    p.hr_state = 'current'
            result['matched'] += 1
            for i, (t, pt) in enumerate(zip(targets, parsed)):
                v = r[i].strip() if i < len(r) else ''
                if not v or pt[0] in ('ignore', 'key'):
                    continue
                label = target_label(t)
                key = f'{ri}:{t}'
                go = apply and key not in skip  # 체크를 푼 값은 반영하지 않는다
                changed, old_v, new_v = False, '', v
                if pt[0] == 'field':
                    nv = _field_value(pt[1], v)
                    old_v, new_v = getattr(p, pt[1]) or '', nv
                    changed = old_v != nv
                    if changed and go:
                        setattr(p, pt[1], nv)
                elif pt[0] == 'eval':
                    cur = s.scalar(select(PersonEvaluation.grade).where(
                        PersonEvaluation.person_id == p.id, PersonEvaluation.year == pt[2],
                        PersonEvaluation.kind == pt[1])) if p.id else None
                    old_v, new_v = cur or '', v[:50]
                    changed = cur != v[:50]
                    if changed and go:
                        profile.upsert_evaluation(s, p.id, pt[2], pt[1], v[:50], source='excel')
                elif pt[0] == 'attr':
                    cur = s.scalar(select(PersonAttribute.value).where(
                        PersonAttribute.person_id == p.id, PersonAttribute.name == pt[1])) if p.id else None
                    old_v = cur or ''
                    changed = cur != v
                    if changed and go:
                        profile.upsert_attribute(s, p.id, pt[1], v)
                elif pt[0] == 'status':
                    from services.leaders import _loads, _status_of
                    manual, info = _loads(p.leader_manual), _loads(p.leader_info)
                    if pt[1] == '보직 수행시작일':
                        from services.leaders import norm_start_date
                        v = norm_start_date(v)
                    term_row = (leader_terms.roster_row(p.id) if p.id and pt[1] not in leader_terms.PERSON_COLS
                                else None)
                    old_v, new_v = (term_row or _status_of(p)[0]).get(pt[1], ''), v
                    changed = old_v != v  # 표에 보이는 값과 같으면 그대로 (양식을 그대로 올려도 0건)
                    if changed and go and term_row is not None:
                        to_terms.append((p.id, pt[1], v))
                    elif changed and go:
                        if v == str(info.get(pt[1], '') or ''):
                            manual.pop(pt[1], None)
                        else:
                            manual[pt[1]] = v
                        p.leader_manual = json.dumps(manual, ensure_ascii=False) if manual else ''
                elif pt[0] == 'highlights':
                    cur = [(h.date or '', h.text) for h in s.scalars(
                        select(PersonHighlight).where(PersonHighlight.person_id == p.id)
                        .order_by(PersonHighlight.sort, PersonHighlight.id))] if p.id else None
                    old_v = '\n'.join(f'{d} {x}'.strip() for d, x in cur or [])
                    changed = cur != [(h['date'], h['text'][:500]) for h in _sorted_lines(v)]
                    if changed and go:
                        s.flush()
                        _replace_highlights(s, p.id, v)
                if changed:
                    result['cells'].append({'key': key, 'kind': kind_of(old_v, new_v), 'name': p.name,
                                            'column': label, 'old': str(old_v), 'new': str(new_v)})
                    if key not in skip:
                        result['changes'][label] += 1
        fresh = [sid for sid, p in by_sid.items() if p.role == 'leader' and not p.leader_info]
        if apply:
            s.commit()
    for pid, col, v in to_terms:
        try:
            leader_terms.set_cell(None, pid, col, v)
        except ValueError as e:  # 보직이 없는 사람의 보직 수행시작일 등
            result.setdefault('errors', []).append(str(e))
    if apply and role == 'leader' and fresh:  # 새로 넣은 리더도 Platform·그룹·부서명 등 현황 칸을 사번으로 바로
        from services import leader_sync
        leader_sync.refresh_status(fresh)
    if apply and role == 'leader':  # 현황이 바뀌었으면 오늘 유효일 버전을 남긴다
        from services import leader_versions
        try:
            v = leader_versions.save_if_changed(by=by, note='엑셀 업로드')
        except Exception:  # noqa: BLE001
            v = None
        result['version'] = v['valid_date'] if v else ''
    return result


def _sorted_lines(text: str) -> list[dict]:
    items = profile.parse_highlight_lines(text)
    return sorted([c for c in items if c['date']], key=lambda c: c['date']) + [c for c in items if not c['date']]


def _replace_highlights(s, person_id: int, text: str):
    for h in s.scalars(select(PersonHighlight).where(PersonHighlight.person_id == person_id)):
        s.delete(h)
    for n, c in enumerate(_sorted_lines(text)):
        s.add(PersonHighlight(person_id=person_id, date=c['date'], text=c['text'][:500], sort=n, source='excel'))


# ── 받은 메일 첨부에서 불러오기 ──────────────────────────────────────────
EXCEL_EXT = ('.xlsx', '.xlsm', '.xls', '.csv')


def mail_excel_files(mail_id: int | None = None, limit: int = 40, ids: list[int] | None = None) -> list[dict]:
    """받은 메일의 엑셀·CSV 첨부 — mail_id 를 주면 그 메일 것만, ids 를 주면 그 첨부만, 아니면 최근 메일 순.
    → [{'id', 'filename', 'mail_id', 'mail_subject', 'mail_date'}]"""
    from services.db import InboundMail, MailAttachment
    with db.SessionLocal() as s:
        stmt = (select(MailAttachment.id, MailAttachment.filename, MailAttachment.mail_id, InboundMail.subject,
                       InboundMail.mail_date)
                .join(InboundMail, InboundMail.id == MailAttachment.mail_id))
        if mail_id is not None:
            stmt = stmt.where(MailAttachment.mail_id == mail_id)
        if ids is not None:
            stmt = stmt.where(MailAttachment.id.in_(ids or [0]))
        rows = s.execute(stmt.order_by(InboundMail.mail_date.desc(), MailAttachment.id.desc())).all()
    out = []
    for i, name, mid, subject, mail_date in rows:
        if (name or '').lower().endswith(EXCEL_EXT):
            out.append({'id': i, 'filename': name, 'mail_id': mid, 'mail_subject': subject or '(제목 없음)',
                        'mail_date': (mail_date or '')[:10]})
            if len(out) >= limit:
                break
    return out


def mail_file_label(f: dict) -> str:
    return f"{f['mail_date']} · {f['filename']} — {f['mail_subject']}"


def mail_file_options(att: int | None = None) -> list[dict]:
    """드롭다운 옵션 — 최근 받은 메일의 엑셀 첨부(att 가 목록 밖이면 맨 앞에 더함)."""
    files = mail_excel_files()
    if att and att not in {f['id'] for f in files}:
        files = mail_excel_files(ids=[att]) + files
    return [{'label': mail_file_label(f), 'value': f['id']} for f in files]


def attachment_upload(att_id: int) -> tuple[str, str]:
    """메일 첨부를 dcc.Upload 내용(data URL)처럼 → (contents, filename). parse_upload 에 그대로 넣는다."""
    import os

    from services.db import MailAttachment
    with db.SessionLocal() as s:
        a = s.get(MailAttachment, att_id)
        name, rel = (a.filename, a.file_path) if a else ('', '')
    if not name:
        raise ImportError_('메일 첨부를 찾을 수 없습니다.')
    if not name.lower().endswith(EXCEL_EXT):
        raise ImportError_(f'{name}: xlsx·xls·csv 첨부만 불러올 수 있습니다.')
    path = os.path.join(db.UPLOAD_DIR, rel or '')
    if not rel or not os.path.isfile(path):
        raise ImportError_(f'{name}: 첨부 파일이 서버에 없습니다 (정리됐거나 아직 받지 않음).')
    with open(path, 'rb') as f:
        data = f.read()
    return 'data:application/octet-stream;base64,' + base64.b64encode(data).decode(), name
