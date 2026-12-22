"""LLM 호출 — OpenAI 호환 /v1/chat/completions 엔드포인트(사내 vLLM 등).

Researcher-board 와 같은 .env 를 그대로 쓸 수 있도록 LLM_* 가 없으면 LLM2_* 를 읽는다.

환경변수
  LLM_API_URL   (또는 LLM2_API_URL)  예: http://host:8000/v1/chat/completions  — 비우면 AI 기능 꺼짐
  LLM_MODEL     (또는 LLM2_MODEL)    예: thinkingcap
  LLM_API_KEY   선택. 있으면 Authorization: Bearer 로 보냄
  LLM_TIMEOUT   초, 기본 300
  LLM_MAX_TOKENS 기본 max — 상한을 보내지 않아 서버가 남은 컨텍스트만큼 쓰게 한다(vLLM).
                 숫자를 적으면 그만큼으로 제한 (그 값이 서버 한도를 넘어 거절되면 상한 없이 한 번 더 보낸다)
"""
import contextvars
import json
import os
import re
from contextlib import contextmanager
from datetime import date

import requests

MAX_INPUT_CHARS = 15000  # 원문이 아주 길면 앞부분만 보낸다(원문 자체는 DB 에 전부 보존)


class LLMError(RuntimeError):
    """LLM 미설정/호출 실패/응답 파싱 실패. 메시지는 화면에 그대로 보여준다."""


def _env(name: str, default: str = '') -> str:
    return (os.environ.get(f'LLM_{name}') or os.environ.get(f'LLM2_{name}') or default).strip()


def is_configured() -> bool:
    return bool(_env('API_URL'))


# ── 다시 분석 (피드백) ────────────────────────────────────────────────
# 결과가 틀려 다시 돌릴 때: with retry(피드백, 이전 결과): 안의 chat() 은 원래 질문 끝에 이전 결과와 피드백을 붙이고
# 온도를 올려 같은 답을 되풀이하지 않게 한다. 부르는 쪽 함수(일정·부재·업무·요약…)는 손대지 않아도 된다.

_retry = contextvars.ContextVar('llm_retry', default=None)
_truncated = contextvars.ContextVar('llm_truncated', default=False)  # 마지막 답이 길이 한도에서 잘렸는지
_last_call = contextvars.ContextVar('llm_last_call', default=None)  # 마지막 호출의 상한·토큰 수 (잘림 안내용)
RETRY_TEMPERATURE = 0.6
MAX_PREVIOUS_CHARS = 3000

RETRY_NOTE = """

[다시 분석 요청]
같은 원문을 앞서 분석했는데 결과가 맞지 않아 다시 요청한다.
이전 결과:
<<<
{previous}
>>>
사용자 피드백:
<<<
{note}
>>>
피드백을 반영해 원문을 처음부터 다시 읽고 분석하라. 이전 결과에서 맞는 부분은 살리되 틀린 부분은 반드시 고친다.
피드백이 원문과 어긋나면 원문을 따른다. 답 형식은 위에서 정한 그대로."""


@contextmanager
def retry(note: str = '', previous: str = ''):
    token = _retry.set(((note or '').strip(), (previous or '').strip()))
    try:
        yield
    finally:
        _retry.reset(token)


def _with_retry(user: str, temperature: float) -> tuple[str, float]:
    r = _retry.get()
    if r is None:
        return user, temperature
    note, previous = r
    if len(previous) > MAX_PREVIOUS_CHARS:
        previous = previous[:MAX_PREVIOUS_CHARS] + '\n…(이하 생략)'
    return (user + RETRY_NOTE.format(previous=previous or '(기록 없음)',
                                     note=note or '(없음 — 이전 결과를 되풀이하지 말고 원문을 다시 꼼꼼히 읽을 것)'),
            max(temperature, RETRY_TEMPERATURE))


def chat(system: str, user: str, temperature: float = 0.2) -> str:
    from services import glossary  # 원문에 나온 사내 용어의 같은 말·뜻 (용어집이 비었으면 그대로)
    system = system + glossary.prompt_note(user)
    user, temperature = _with_retry(user, temperature)
    url = _env('API_URL')
    if not url:
        raise LLMError('LLM 이 설정되지 않았습니다 (.env 의 LLM_API_URL).')
    headers = {'Content-Type': 'application/json'}
    key = os.environ.get('LLM_API_KEY', '').strip()
    if key:
        headers['Authorization'] = f'Bearer {key}'
    payload = {
        'model': _env('MODEL'),
        'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}],
        'temperature': temperature,
    }
    limit = max_tokens()
    if limit:
        payload['max_tokens'] = limit
    resp = _post(url, payload, headers)
    dropped = False
    if resp.status_code == 400 and 'max_tokens' in payload and _too_long(resp.text):
        payload.pop('max_tokens')  # 적어 둔 상한이 서버 컨텍스트를 넘으면 상한 없이 (서버가 남은 만큼 쓴다)
        dropped = True
        resp = _post(url, payload, headers)
    if resp.status_code != 200:
        raise LLMError(f'LLM HTTP {resp.status_code}: {resp.text[:300]}')
    try:
        choice = resp.json()['choices'][0]
        message = choice.get('message', {})
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
        raise LLMError(f'LLM 응답 형식 오류: {resp.text[:300]}') from e
    _truncated.set(choice.get('finish_reason') == 'length')
    try:
        usage = resp.json().get('usage') or {}
    except (ValueError, AttributeError):
        usage = {}
    _last_call.set({'limit': payload.get('max_tokens'), 'dropped': dropped,
                    'prompt': usage.get('prompt_tokens'), 'completion': usage.get('completion_tokens')})
    # 추론형 모델은 content 를 비우고 reasoning_content 에만 답을 담기도 한다
    content = message.get('content') or message.get('reasoning_content') or ''
    # <think>…</think> 사고 과정은 버린다
    content = re.sub(r'<think>[\s\S]*?</think>', '', content).strip()
    if not content:
        raise LLMError('LLM 응답이 비어 있습니다' + (f' — 답이 길이 한도에서 잘렸습니다 ({limit_detail()}).'
                                              if _truncated.get() else '.'))
    return content


def max_tokens() -> int | None:
    """보낼 max_tokens. 'max'·0·빈 값이면 None (보내지 않음 → 서버가 남은 컨텍스트만큼)."""
    raw = _env('MAX_TOKENS', 'max').lower()
    try:
        n = int(raw)
    except ValueError:
        return None
    return n if n > 0 else None


_TOO_LONG = re.compile(r'max_tokens|maximum context length|context length|max_model_len|too large', re.I)


def _too_long(text: str) -> bool:
    return bool(_TOO_LONG.search(text or ''))


def _post(url: str, payload: dict, headers: dict):
    try:
        return requests.post(url, json=payload, headers=headers, timeout=float(_env('TIMEOUT', '300')))
    except requests.exceptions.ConnectionError as e:
        raise LLMError(f'LLM 서버에 연결할 수 없습니다 ({url}).') from e
    except requests.exceptions.Timeout as e:
        raise LLMError('LLM 응답 시간 초과 (LLM_TIMEOUT 초).') from e


def _canonical(words: list[str]) -> list[str]:
    from services import glossary
    try:
        return glossary.canonical_tags(words)  # 용어집의 같은 말은 대표 용어로
    except Exception:  # noqa: BLE001
        return words


def _extract_json(text: str) -> dict:
    text = re.sub(r'```(?:json)?', '', text)
    m = re.search(r'\{[\s\S]*\}', text)
    if not m:
        raise LLMError(f'LLM 응답에서 JSON 을 찾지 못했습니다{_cut_note()}: {text[:200]}')
    try:
        return json.loads(m.group(0))
    except ValueError as e:
        raise LLMError(f'LLM 응답 JSON 파싱 실패{_cut_note()}: {m.group(0)[:200]}') from e


def _cut_note() -> str:
    return f' (답이 길이 한도에서 잘림 — {limit_detail()})' if _truncated.get() else ''


def setting_label() -> str:
    """지금 적용 중인 max_tokens 설정 — 'LLM_MAX_TOKENS=4096' / 'LLM2_MAX_TOKENS=max(상한 없음)'."""
    name = next((n for n in ('LLM_MAX_TOKENS', 'LLM2_MAX_TOKENS') if (os.environ.get(n) or '').strip()), '')
    n = max_tokens()
    if n:
        return f'{name}={n}'
    raw = (os.environ.get(name) or '').strip() if name else ''
    return f"{name or 'LLM_MAX_TOKENS'}={raw or 'max'}(상한 없음 — 서버 컨텍스트 한도까지)"


def limit_detail() -> str:
    """잘렸을 때 보여 줄 설정·토큰 수와 고칠 방법."""
    info = _last_call.get() or {}
    parts = [f'현재 설정 {setting_label()}']
    if info.get('dropped'):
        parts.append('설정값이 서버 한도를 넘어 이번에는 상한 없이 보냄')
    used = [f"입력 {info['prompt']}" if info.get('prompt') is not None else '',
            f"출력 {info['completion']}" if info.get('completion') is not None else '']
    if any(used):
        parts.append(' + '.join(u for u in used if u) + ' 토큰에서 끊김')
    if info.get('limit'):
        parts.append('LLM_MAX_TOKENS 를 늘리거나 max 로')
    else:
        parts.append('상한 없이도 잘렸으면 서버 컨텍스트(max_model_len)가 모자람 — 원문을 줄이거나 서버 설정을 늘릴 것')
    return ' · '.join(parts)


ANALYZE_SYSTEM = """너는 업무 기록을 정리하는 비서다. 사용자가 받아 적은 원문(회의 메모, 상사·동료 피드백, 구술 받아쓰기, 메신저 대화 등)을 읽고 나중에 검색하기 좋게 정리한다.
- 원문에 없는 사실을 지어내지 않는다.
- 받아쓰기 오타·구어체는 의미를 살려 정리한다.
- 반드시 JSON 객체 하나만 출력한다. 다른 설명은 쓰지 않는다."""

ANALYZE_USER = """기록 기준일: {today} ({weekday})
업무: {task}
관련 임원: {people}
기록 유형: {entry_type}

원문:
<<<
{text}
>>>

다음 형식의 JSON 으로 답하라.
{{
  "title": "이 기록의 주제를 한 줄로 (30자 내외)",
  "summary": "핵심 내용 2~4문장 요약. 결정 사항·요청 사항·후속 조치(누가/언제까지)가 있으면 반드시 포함",
  "keywords": ["검색용 키워드 5~10개"],
  "todos": [{{"title": "해야 할 일 (개조식 명사형 — 예: '예산안 수정본 회신', '3분기 실적 보고서 작성'. ~하기·~한다·~해야 함·~바랍니다 같은 동사형으로 끝내지 않는다)", "due": "YYYY-MM-DD 또는 빈 문자열", "assignee": "담당자 이름 (여러 명이면 쉼표로) 또는 빈 문자열"}}]
}}
keywords 에는 (1) 사람·조직·제품·과제·문서 같은 고유명사, (2) 핵심 주제어, (3) 원문에 그 단어가 없더라도 나중에 검색할 때 쓸 법한 동의어·상위 개념을 섞어 넣는다. 각 키워드는 짧은 명사구로.
기록 유형이 '동향'이면 summary 는 "누가 / 무엇을(관심사·발언·움직임) / 우리에게 주는 시사점" 순으로 쓰고, 원문에 출처나 확인 정도(직접 들음·전언·추정)가 있으면 반드시 밝힌다. keywords 에는 관련 임원의 이름과 직위를 넣는다.
todos 에는 원문에 나온 요청·지시·약속·후속 조치만 넣는다(없으면 빈 배열). "다음주까지", "금요일까지"처럼 상대적인 기한은 기록 기준일을 기준으로 실제 날짜로 바꾸고, 기한이 없으면 due 는 빈 문자열."""


def analyze_record(text: str, task_title: str = '', entry_type: str = '', people: list[str] | None = None,
                   reference_date: date | str | None = None) -> dict:
    """원문 → {'title', 'summary', 'keywords': [..], 'todos': [{'title', 'due', 'assignee'}]}"""
    text = (text or '').strip()
    if len(text) > MAX_INPUT_CHARS:
        text = text[:MAX_INPUT_CHARS] + '\n…(이하 생략)'
    today = date.fromisoformat(reference_date[:10]) if isinstance(reference_date, str) else reference_date or date.today()
    from services import summary_formats  # 기록 유형별 요약 형식 (있으면 그 칸도 채운다)
    try:
        fmt = summary_formats.get('history', entry_type)
    except Exception:  # noqa: BLE001 — 형식 때문에 정리가 실패하면 안 된다
        fmt = []
    data = _extract_json(chat(ANALYZE_SYSTEM, ANALYZE_USER.format(
        today=today.isoformat(), weekday='월화수목금토일'[today.weekday()] + '요일',
        task=task_title or '-', people=', '.join(people or []) or '-', entry_type=entry_type or '-', text=text)
        + (summary_formats.history_prompt(entry_type) if fmt else '')))
    kws = data.get('keywords') or []
    if isinstance(kws, str):
        kws = re.split(r'[,\n]', kws)
    seen, keywords = set(), []
    for k in kws:
        k = str(k).strip().lstrip('#').strip()[:40]
        if k and k.lower() not in seen:
            seen.add(k.lower())
            keywords.append(k)
    return {
        'title': str(data.get('title') or '').strip()[:200],
        'summary': str(data.get('summary') or '').strip(),
        'keywords': _canonical(keywords)[:12],
        'todos': _clean_todos(data.get('todos')),
        'sections': summary_formats.clean(data.get('sections'), fmt),
    }


# 할 일 제목은 개조식 명사형으로 ('예산안 회신', '보고서 작성') — AI 가 동사형으로 써도 흔한 끝말은 떼어 낸다
_VERB_ENDINGS = re.compile(
    r'\s*(?:하기|한다|합니다|해야\s*함|해야\s*합니다|해야\s*한다|하세요|해\s*주세요|해주세요|해\s*주시기\s*바랍니다|'
    r'하시기\s*바랍니다|바랍니다|부탁드립니다|할\s*것|하도록\s*함|하도록\s*한다|요망)\s*[.。!]*$')
# '하다'가 붙지 않는 동사 — 업무에서 흔히 쓰는 명사로
_NATIVE_VERBS = {'보내기': '송부', '보내': '송부', '알리기': '안내', '알려': '안내', '만들기': '작성', '정하기': '결정',
                 '챙기기': '확인', '올리기': '상신', '받기': '수령', '모으기': '취합', '나누기': '배분', '고치기': '수정'}


def noun_style(title: str) -> str:
    """할 일 제목 → 개조식 명사형. '자료를 회신하기' → '자료 회신', '보고서 작성해야 함.' → '보고서 작성'."""
    t = re.sub(r'\s+', ' ', str(title or '')).strip().rstrip('.。!').strip()
    for _ in range(2):  # '작성해 주시기 바랍니다' 처럼 겹친 끝말
        new = _VERB_ENDINGS.sub('', t).strip()
        if not new or new == t:
            break
        t = new
    last = t.rsplit(' ', 1)
    if last[-1] in _NATIVE_VERBS:  # '자료 보내기' → '자료 송부'
        t = ' '.join(last[:-1] + [_NATIVE_VERBS[last[-1]]])
    # 목적어 조사 + 명사형 동사 ('자료를 회신' → '자료 회신')는 개조식답게 조사를 뗀다
    t = re.sub(r'(\S)(?:을|를)\s+(\S+)$', r'\1 \2', t)
    return t or str(title or '').strip()


def _clean_todos(raw) -> list[dict]:
    out = []
    for t in raw if isinstance(raw, list) else []:
        if isinstance(t, str):
            t = {'title': t}
        if not isinstance(t, dict) or not str(t.get('title') or '').strip():
            continue
        due = str(t.get('due') or '').strip()
        out.append({'title': noun_style(t['title'])[:300],
                    'due': due if re.match(r'^\d{4}-\d{2}-\d{2}$', due) else '',
                    'assignee': str(t.get('assignee') or '').strip()[:100]})
    return out[:10]
