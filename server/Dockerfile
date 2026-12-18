FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ZASHD_CONFIG=/app/config.yaml

WORKDIR /app

RUN groupadd --system zashd && useradd --system --gid zashd --home-dir /app --shell /usr/sbin/nologin zashd

COPY pyproject.toml README.md ./
COPY src ./src
COPY migrations ./migrations
COPY alembic.ini ./
COPY config.example.yaml ./
COPY docker-entrypoint.sh /app/docker-entrypoint.sh

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir . \
    && chmod +x /app/docker-entrypoint.sh \
    && mkdir -p /var/cache/zashd/images \
    && chown -R zashd:zashd /app /var/cache/zashd

USER zashd
EXPOSE 8787

ENTRYPOINT ["/app/docker-entrypoint.sh"]
