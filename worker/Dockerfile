FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TOKENIZERS_PARALLELISM=false \
    OPENBLAS_NUM_THREADS=1

WORKDIR /app
COPY worker/requirements.txt worker/requirements.txt
RUN python -m pip install --only-binary=:all: --no-cache-dir -r worker/requirements.txt
COPY worker/ worker/
COPY relay/ relay/
COPY fixtures/sentiment/manifest.json fixtures/sentiment/manifest.json

USER 10001:10001
EXPOSE 8081
HEALTHCHECK --interval=5s --timeout=2s --start-period=30s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8081/readyz', timeout=1).close()"]
ENTRYPOINT ["python", "-m", "worker.http_service"]
CMD ["--bundle", "/model", "--host", "0.0.0.0"]
