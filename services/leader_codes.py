"""리더급 현황의 코드 칸 — 직책구분 · 보직구분 · 보직상세.

값은 '코드. 이름' (예: '31. 팀장') — 같은 이름이 둘인 보직상세(20·32 센터장)도 코드로 나뉜다.
목록에 없는 말은 적은 그대로 둔다(주관식). 코드만('31'), 이름만('팀장'), 띄어쓰기·점·괄호가 달라도 맞춘다.
"""
import re

TITLE_CODES = {1: '임원/Master', 2: 'Distinguished Engineer', 3: 'Research Master', 9: '일반'}
POST_KIND_CODES = {1: '사업부장', 2: '실장', 3: '팀장', 4: '그룹장/PL', 5: '파트장/PM(공식)', 6: '파트장/PM(비공식)',
                   9: '일반'}
POST_DETAIL_CODES = {10: '원장', 11: '부원장', 20: '센터장', 30: '플랫폼장', 31: '팀장', 32: '센터장', 40: '그룹장',
                     41: 'PL', 42: 'T/F장', 50: '파트장(공식)', 51: 'PM(공식)', 60: '파트장(비공식)', 61: 'PM(비공식)'}

# 이름만 적었을 때 — 목록 이름과 다른 흔한 말 (센터장처럼 둘이면 큰 코드: 팀장급 32)
_TITLE_ALIASES = {'임원': 1, 'master': 1, '임원master': 1, 'de': 2, 'rmaster': 3, 'rm': 3,
                  'dermaster': 3, 'rmasterde': 3, '보직장': 9}
# 예전 코드 값(1. 임원/Master · 2. DE/R.Master · 3. 일반) — 코드 번호가 바뀌어 번호보다 먼저 맞춘다
_TITLE_OLD = {'2dermaster': 3, '3일반': 9}
_KIND_ALIASES = {'그룹장': 4, 'pl': 4, '파트장': 5, 'tl': 5, '파트장tl': 5, '파트장공식': 5, '파트장tl공식': 5, 'pm': 5, '파트장pm': 5,
                 '파트장비공식': 6, '센터장': 3, '플랫폼장': 3, '원장': 1, '부원장': 1}
_DETAIL_ALIASES = {'파트장': 50, 'pm': 51, 'tf장': 42, 'tfl': 42, 'tf': 42}


def label(code: int, table: dict) -> str:
    return f'{code}. {table[code]}'


EXEC = label(1, TITLE_CODES)
DE = label(2, TITLE_CODES)
RMASTER = label(3, TITLE_CODES)
GENERAL = label(9, TITLE_CODES)
NO_POST = label(9, POST_KIND_CODES)
TITLE_OPTIONS = [label(c, TITLE_CODES) for c in TITLE_CODES]
POST_KIND_OPTIONS = [label(c, POST_KIND_CODES) for c in POST_KIND_CODES]
POST_DETAIL_OPTIONS = [label(c, POST_DETAIL_CODES) for c in POST_DETAIL_CODES]


def _key(v: str) -> str:
    return re.sub(r'[\s./()·_-]', '', v or '').lower()


def _norm(v, table: dict, aliases: dict) -> str:
    v = str(v or '').strip()
    if not v:
        return ''
    m = re.match(r'^(\d{1,2})\s*[.)]?\s*(.*)$', v)
    if m and int(m.group(1)) in table:
        return label(int(m.group(1)), table)
    k = _key(v)
    hits = [c for c, name in table.items() if _key(name) == k]
    if hits:
        return label(max(hits), table)
    if k in aliases:
        return label(aliases[k], table)
    return v  # 목록에 없는 말은 적은 그대로


def norm_title(v) -> str:
    """직책구분 — 1. 임원/Master · 2. Distinguished Engineer · 3. Research Master · 9. 일반
    (DE·R.Master·Master 같은 말도, 예전 값 '2. DE/R.Master'→3·'3. 일반'→9), 그 밖은 적은 그대로."""
    old = _TITLE_OLD.get(_key(str(v or '').strip()))
    return label(old, TITLE_CODES) if old else _norm(v, TITLE_CODES, _TITLE_ALIASES)


def norm_kind(v) -> str:
    """보직구분 — 1. 사업부장 … 9. 일반, 그 밖은 적은 그대로."""
    return _norm(v, POST_KIND_CODES, _KIND_ALIASES)


def norm_detail(v) -> str:
    """보직상세 — 10. 원장 … 61. PM(비공식), 그 밖은 적은 그대로."""
    return _norm(v, POST_DETAIL_CODES, _DETAIL_ALIASES)


def detail_name(v) -> str:
    """목록에서 고른 보직상세 → 보직명 (괄호 뺀 이름): '50. 파트장(공식)' → '파트장', '61. PM(비공식)' → 'PM'.
    목록에 없는 말(주관식)은 '' — 보직명을 바꾸지 않는다."""
    c = code_of(norm_detail(v))
    if c is None:
        return ''
    return re.sub(r'\s*[(（][^)）]*[)）]', '', POST_DETAIL_CODES[c]).strip()


def code_of(v) -> int | None:
    """'31. 팀장' → 31 (목록에 있는 값만)."""
    m = re.match(r'^(\d{1,2})\. ', str(v or ''))
    return int(m.group(1)) if m else None


_DETAIL_RULES = [(re.compile(r'부원장'), 11), (re.compile(r'(?<!부)원장'), 10), (re.compile(r'플랫폼장'), 30),
                 (re.compile(r'팀장'), 31), (re.compile(r'그룹장'), 40),
                 (re.compile(r'(?<![A-Za-z])PL(?![A-Za-z])', re.I), 41),
                 (re.compile(r'T\s*/?\s*F', re.I), 42), (re.compile(r'파트장'), 50),
                 (re.compile(r'(?<![A-Za-z])PM(?![A-Za-z])', re.I), 51)]


def detail_from(title: str, layer: int = 0) -> str:
    """보직의 직책명(People in SAIT 팀/리더 참조의 assignment_name 등)과 조직 단계 → 보직상세.
    센터장은 Platform 단계(1) 이하면 32(팀장급), 그 위면 20(실장급). 맞는 게 없으면 직책명 그대로."""
    t = str(title or '').strip()
    if not t:
        return ''
    if code_of(t) in POST_DETAIL_CODES:
        return t
    if '센터장' in t:
        return label(32 if (layer or 0) >= 1 else 20, POST_DETAIL_CODES)
    for rx, code in _DETAIL_RULES:
        if rx.search(t):
            return label(code, POST_DETAIL_CODES)
    return norm_detail(t)


_LAYER_KIND = {1: 3, 2: 4, 3: 5}  # 조직 단계(Platform·그룹·과제/파트) → 보직구분 (직책명으로 모를 때)


def kind_from(detail: str, layer: int = 0) -> str:
    """보직상세 → 보직구분 (코드 십의 자리: 31 → 3. 팀장). 코드가 없으면 조직 단계로, 그것도 없으면 빈 값."""
    c = code_of(detail)
    if c in POST_DETAIL_CODES and c // 10 in POST_KIND_CODES:
        return label(c // 10, POST_KIND_CODES)
    k = _LAYER_KIND.get(layer or 0)
    return label(k, POST_KIND_CODES) if k else ''


def rank(v, default: float) -> float:
    """정렬용 — 목록 값은 코드, 그 밖(주관식)은 default."""
    c = code_of(v)
    return float(c) if c is not None else default


def detail_rank(detail, kind='') -> float:
    """한 조직 안의 정렬 — 보직상세 코드(10 원장 … 61 PM(비공식)). 주관식 상세면 보직구분 코드 뒤(3. 팀장 → 39),
    그것도 모르면 70, 보직이 없으면 99."""
    c = code_of(detail)
    if c in POST_DETAIL_CODES:
        return float(c)
    k = code_of(kind)
    if k in POST_KIND_CODES and k != 9:
        return k * 10 + 9.0
    return 70.0 if str(detail or '').strip() else 99.0
