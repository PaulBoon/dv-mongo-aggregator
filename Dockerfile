FROM python:3.13-slim-trixie AS builder

WORKDIR /build

COPY pyproject.toml README.md ./
COPY src ./src

RUN apt-get update \
    && apt-get upgrade --yes \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip wheel --wheel-dir /wheels .

FROM python:3.13-slim-trixie AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_ROOT_USER_ACTION=ignore

WORKDIR /app

COPY --from=builder /wheels /wheels
RUN apt-get update \
    && apt-get upgrade --yes \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir --no-index --find-links=/wheels dvagg \
    && rm -rf /wheels \
    && groupadd --gid 10001 dvagg \
    && useradd --gid dvagg --uid 10001 --no-log-init --home-dir /app dvagg \
    && chown -R dvagg:dvagg /app

USER dvagg

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/', timeout=2)"]

CMD ["uvicorn", "dvagg.api:app", "--host", "0.0.0.0", "--port", "8000"]
