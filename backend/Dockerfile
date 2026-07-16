FROM node:20-bookworm-slim

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ARG NPM_REGISTRY=https://registry.npmmirror.com

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        fonts-noto-cjk \
        libmagic1 \
        python3 \
        python3-venv \
        tini \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv "$VIRTUAL_ENV"

COPY backend/requirements.txt /tmp/requirements.txt
RUN pip install --index-url "$PIP_INDEX_URL" -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

WORKDIR /app/scripts/zjw
COPY scripts/zjw/package.json scripts/zjw/package-lock.json ./
RUN npm ci --omit=dev --registry "$NPM_REGISTRY" \
    && npx playwright install-deps chromium \
    && npx playwright install chromium
COPY scripts/zjw/ ./

WORKDIR /app/backend
COPY backend/ ./

RUN groupadd --gid 10001 mathagent \
    && useradd --uid 10001 --gid mathagent --create-home --shell /usr/sbin/nologin mathagent \
    && mkdir -p /app/backend/storage \
    && chown -R mathagent:mathagent /app /ms-playwright

USER mathagent

EXPOSE 8000

ENTRYPOINT ["tini", "--"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
