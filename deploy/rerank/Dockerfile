FROM python:3.11-slim

ARG PIP_INDEX_URL
ARG PIP_TRUSTED_HOST
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG NO_PROXY

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/models/cache \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt

WORKDIR /app
COPY certs/ /tmp/corp-certs/
RUN for f in /tmp/corp-certs/*.crt; do \
      [ -e "$f" ] || continue; \
      case "$f" in */ca-bundle.crt|*/server.crt) continue ;; esac; \
      cp "$f" /usr/local/share/ca-certificates/; \
    done \
    && update-ca-certificates \
    && if [ -f /tmp/corp-certs/ca-bundle.crt ]; then \
         cp /tmp/corp-certs/ca-bundle.crt /etc/ssl/certs/ca-certificates.crt; \
       fi \
    && rm -rf /tmp/corp-certs

COPY deploy/rerank/requirements.txt ./requirements.txt
COPY deploy/rerank/server.py ./server.py
RUN groupadd --gid 10001 rerank \
    && useradd --uid 10001 --gid rerank --create-home --shell /usr/sbin/nologin rerank \
    && mkdir -p /models/cache /models/local \
    && chown -R rerank:rerank /models /app
# CPU 전용 wheel을 사용한다. 앱 이미지에는 torch/transformers를 설치하지 않는다.
RUN pip install --index-url "$TORCH_INDEX_URL" \
      ${PIP_TRUSTED_HOST:+--trusted-host "$PIP_TRUSTED_HOST"} 'torch==2.8.0+cpu' \
    && pip install \
      ${PIP_INDEX_URL:+--index-url "$PIP_INDEX_URL"} \
      ${PIP_TRUSTED_HOST:+--trusted-host "$PIP_TRUSTED_HOST"} \
      -r requirements.txt

USER rerank
EXPOSE 7150
# 모델은 한 번만 적재한다. 동시 추론은 서버의 잠금으로 제한한다.
CMD ["gunicorn", "--bind", "0.0.0.0:7150", "--workers", "1", "--threads", "4", "--timeout", "600", "--access-logfile", "-", "server:create_app()"]
