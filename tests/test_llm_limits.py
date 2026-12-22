"""LLM max_tokens — 기본은 상한 없이(서버가 남은 컨텍스트만큼), 적은 값이 서버 한도를 넘으면 상한 없이 다시."""
import pytest

from services import llm


class _Resp:
    def __init__(self, status, body=None, text=''):
        self.status_code, self._body, self.text = status, body, text or str(body)

    def json(self):
        return self._body


def _ok(content, finish='stop'):
    return _Resp(200, {'choices': [{'message': {'content': content}, 'finish_reason': finish}]})


@pytest.fixture
def calls(monkeypatch):
    monkeypatch.setenv('LLM_API_URL', 'http://llm.test/v1/chat/completions')
    monkeypatch.delenv('LLM_MAX_TOKENS', raising=False)
    monkeypatch.delenv('LLM2_MAX_TOKENS', raising=False)
    sent, replies = [], []

    def post(url, json=None, headers=None, timeout=None):
        sent.append(dict(json))
        return replies.pop(0)
    monkeypatch.setattr(llm.requests, 'post', post)
    return sent, replies


def test_default_sends_no_limit(calls):
    sent, replies = calls
    replies.append(_ok('답'))
    assert llm.chat('s', 'u') == '답'
    assert 'max_tokens' not in sent[0]


@pytest.mark.parametrize('value, expected', [('max', None), ('0', None), ('', None), ('8000', 8000)])
def test_max_tokens_setting(monkeypatch, value, expected):
    monkeypatch.delenv('LLM2_MAX_TOKENS', raising=False)
    monkeypatch.setenv('LLM_MAX_TOKENS', value)
    assert llm.max_tokens() == expected


def test_too_large_limit_retries_without_it(calls, monkeypatch):
    monkeypatch.setenv('LLM_MAX_TOKENS', '200000')
    sent, replies = calls
    replies += [_Resp(400, text="This model's maximum context length is 32768 tokens. However, you requested 200500"),
                _ok('답')]
    assert llm.chat('s', 'u') == '답'
    assert sent[0]['max_tokens'] == 200000 and 'max_tokens' not in sent[1]


def test_other_400_is_not_retried(calls, monkeypatch):
    monkeypatch.setenv('LLM_MAX_TOKENS', '4000')
    sent, replies = calls
    replies.append(_Resp(400, text='bad model name'))
    with pytest.raises(llm.LLMError, match='HTTP 400'):
        llm.chat('s', 'u')
    assert len(sent) == 1


def test_cut_off_answer_says_so(calls):
    sent, replies = calls
    replies.append(_ok('{"title": "잘린', finish='length'))
    with pytest.raises(llm.LLMError, match='길이 한도에서 잘림'):
        llm._extract_json(llm.chat('s', 'u'))


def test_cut_off_message_shows_current_setting_and_tokens(calls, monkeypatch):
    monkeypatch.setenv('LLM_MAX_TOKENS', '4096')
    _, replies = calls
    replies.append(_Resp(200, {'choices': [{'message': {'content': '{"a": "잘'}, 'finish_reason': 'length'}],
                               'usage': {'prompt_tokens': 1200, 'completion_tokens': 4096}}))
    with pytest.raises(llm.LLMError) as e:
        llm._extract_json(llm.chat('s', 'u'))
    msg = str(e.value)
    assert 'LLM_MAX_TOKENS=4096' in msg and '입력 1200 + 출력 4096 토큰' in msg and '늘리거나' in msg


def test_empty_cut_off_with_no_limit_points_to_server_context(calls, monkeypatch):
    monkeypatch.setenv('LLM2_MAX_TOKENS', 'max')
    _, replies = calls
    replies.append(_ok('', finish='length'))
    with pytest.raises(llm.LLMError) as e:
        llm.chat('s', 'u')
    assert 'LLM2_MAX_TOKENS=max(상한 없음' in str(e.value) and 'max_model_len' in str(e.value)


def test_cut_off_after_dropping_too_large_limit_says_so(calls, monkeypatch):
    monkeypatch.setenv('LLM_MAX_TOKENS', '200000')
    _, replies = calls
    replies += [_Resp(400, text='maximum context length is 32768'), _ok('', finish='length')]
    with pytest.raises(llm.LLMError, match='LLM_MAX_TOKENS=200000.*상한 없이 보냄'):
        llm.chat('s', 'u')
