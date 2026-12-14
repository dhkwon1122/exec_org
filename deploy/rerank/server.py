"""CPU cross-encoder API. 모델/가중치는 시작 시 한 번 적재한다."""
import hmac
import math
import os
import threading

from flask import Flask, jsonify, request


def _setting(name, default, low, high):
    value = int(os.environ.get(name, default))
    if not low <= value <= high:
        raise ValueError(f'{name} must be between {low} and {high}')
    return value


class CPUScorer:
    def __init__(self):
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        torch.set_num_threads(_setting('RERANK_CPU_THREADS', 4, 1, 64))
        torch.set_num_interop_threads(1)
        self.torch = torch
        self.batch_size = _setting('RERANK_BATCH_SIZE', 4, 1, 16)
        self.max_tokens = _setting('RERANK_MAX_TOKENS', 512, 128, 8192)
        path = os.environ.get('RERANK_MODEL_PATH', 'BAAI/bge-reranker-v2-m3')
        local = os.environ.get('RERANK_LOCAL_FILES_ONLY', '0') == '1'
        self.tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=local)
        self.model = AutoModelForSequenceClassification.from_pretrained(path, local_files_only=local)
        self.model.to('cpu').eval()
        if self.model.config.num_labels != 1:
            raise ValueError('reranker must produce one score per query/document pair')

    def __call__(self, query, documents):
        # 긴 질문이 문서 입력 영역을 모두 차지하지 않도록 별도로 제한한다.
        query_ids = self.tokenizer.encode(query, add_special_tokens=False,
                                          truncation=True, max_length=min(128, self.max_tokens // 4))
        query = self.tokenizer.decode(query_ids, skip_special_tokens=True)
        scores = []
        with self.torch.inference_mode():
            for start in range(0, len(documents), self.batch_size):
                batch = documents[start:start + self.batch_size]
                inputs = self.tokenizer([query] * len(batch), batch, padding=True,
                                        truncation='only_second', max_length=self.max_tokens, return_tensors='pt')
                logits = self.model(**inputs).logits.reshape(-1).float()
                scores.extend(self.torch.sigmoid(logits).tolist())
        return scores


def create_app(scorer=None):
    app = Flask(__name__)
    app.config['MAX_CONTENT_LENGTH'] = 1024 * 1024
    scorer = scorer if scorer is not None else CPUScorer()
    model = os.environ.get('RERANK_MODEL', 'bge-reranker-v2-m3')
    api_key = os.environ.get('RERANK_API_KEY', '').strip()
    inference_lock = threading.Lock()

    @app.get('/healthz')
    def health():
        return jsonify(status='ready', model=model, device='cpu')

    @app.post('/rerank')
    def rerank():
        if api_key and not hmac.compare_digest(request.headers.get('Authorization', ''), 'Bearer ' + api_key):
            return jsonify(error='unauthorized'), 401
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error='JSON object required'), 400
        query, documents = data.get('query'), data.get('documents')
        if data.get('model', model) != model:
            return jsonify(error='unknown model'), 400
        if not isinstance(query, str) or not query.strip() or len(query) > 1000:
            return jsonify(error='query must contain 1..1000 characters'), 400
        if (not isinstance(documents, list) or not 1 <= len(documents) <= 60
                or any(not isinstance(d, str) or len(d) > 5000 for d in documents)):
            return jsonify(error='documents must contain 1..60 strings, each at most 5000 characters'), 400
        top_n = data.get('top_n', len(documents))
        if type(top_n) is not int or not 1 <= top_n <= len(documents):
            return jsonify(error='invalid top_n'), 400
        # 대기열을 쌓지 않고 앱이 기본 검색 순서로 빠르게 돌아갈 수 있게 한다.
        if not inference_lock.acquire(blocking=False):
            return jsonify(error='reranker busy'), 503
        try:
            scores = [float(s) for s in scorer(query, documents)]
            if len(scores) != len(documents) or not all(math.isfinite(s) for s in scores):
                raise ValueError('invalid model scores')
            results = sorted(({'index': i, 'relevance_score': score} for i, score in enumerate(scores)),
                             key=lambda r: -r['relevance_score'])[:top_n]
            return jsonify(model=model, results=results)
        except Exception:
            app.logger.exception('CPU rerank inference failed')
            return jsonify(error='rerank inference failed'), 503
        finally:
            inference_lock.release()

    return app
