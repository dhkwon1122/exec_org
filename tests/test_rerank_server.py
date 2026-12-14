"""API 계약과 CPU 동시 요청/오류 처리. 모델 다운로드 없이 실행한다."""
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from deploy.rerank.server import create_app


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.delenv('RERANK_API_KEY', raising=False)
    monkeypatch.delenv('RERANK_MODEL', raising=False)


def payload(**overrides):
    return {'model': 'bge-reranker-v2-m3', 'query': '보류 이유',
            'documents': ['출장 안내', '충원 미확정으로 보류'], 'top_n': 2, **overrides}


def test_rerank_contract_keeps_original_indices_and_applies_top_n():
    def score(query, documents):
        assert query == '보류 이유' and documents == payload()['documents']
        return [.1, .9]
    client = create_app(score).test_client()
    assert client.get('/healthz').json['device'] == 'cpu'
    result = client.post('/rerank', json=payload(top_n=1))
    assert result.status_code == 200
    assert result.json['results'] == [{'index': 1, 'relevance_score': .9}]


@pytest.mark.parametrize('overrides', [
    {'query': ''}, {'query': 'x' * 1001}, {'documents': []}, {'documents': [42]},
    {'documents': ['x' * 5001]}, {'documents': ['x'] * 61}, {'top_n': True},
    {'top_n': 3}, {'top_n': 0}, {'model': 'other'},
])
def test_invalid_requests_never_reach_model(overrides):
    def score(*args):
        pytest.fail('invalid request reached model')
    client = create_app(score).test_client()
    assert client.post('/rerank', json=payload(**overrides)).status_code == 400
    assert client.post('/rerank', json=[]).status_code == 400


def test_optional_bearer_key(monkeypatch):
    monkeypatch.setenv('RERANK_API_KEY', 'secret')
    client = create_app(lambda *a: [.1, .9]).test_client()
    assert client.post('/rerank', json=payload()).status_code == 401
    assert client.post('/rerank', json=payload(), headers={'Authorization': 'Bearer secret'}).status_code == 200


@pytest.mark.parametrize('scores', [[float('nan'), .1], [.1], [float('inf'), .1]])
def test_invalid_model_scores_allow_retry(scores):
    attempts = iter([scores, [.1, .9]])
    client = create_app(lambda *a: next(attempts)).test_client()
    assert client.post('/rerank', json=payload()).status_code == 503
    assert client.post('/rerank', json=payload()).status_code == 200


def test_inference_exception_releases_lock():
    attempts = []
    def score(*args):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError('model error')
        return [.1, .9]
    client = create_app(score).test_client()
    assert client.post('/rerank', json=payload()).status_code == 503
    assert client.post('/rerank', json=payload()).status_code == 200


def test_busy_server_rejects_new_inference_but_health_is_available():
    started, release = threading.Event(), threading.Event()
    def score(*args):
        started.set()
        assert release.wait(5)
        return [.1, .9]
    app = create_app(score)
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(lambda: app.test_client().post('/rerank', json=payload()))
        try:
            assert started.wait(5)
            client = app.test_client()
            assert client.post('/rerank', json=payload()).status_code == 503
            assert client.get('/healthz').status_code == 200
        finally:
            release.set()
        assert running.result().status_code == 200
