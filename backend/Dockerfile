# 构建职责：构建后端运行镜像，并复用 Node 运行时完成前端产物准备。

ARG NODE_BASE_IMAGE=node:24-bookworm-slim
ARG PYTHON_BASE_IMAGE=python:3.14-slim-bookworm
FROM ${NODE_BASE_IMAGE} AS node-runtime
FROM ${PYTHON_BASE_IMAGE}

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ARG NPM_REGISTRY=https://registry.npmmirror.com
ARG DEBIAN_MIRROR=https://mirrors.tuna.tsinghua.edu.cn/debian
ARG DEBIAN_SECURITY_MIRROR=https://mirrors.tuna.tsinghua.edu.cn/debian-security

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    VIRTUAL_ENV=/workspace/backend/.venv \
    PATH=/workspace/backend/.venv/bin:/opt/node/bin:$PATH

COPY --from=node-runtime /usr/local/ /opt/node/

RUN sed -i \
        -e "s|http://deb.debian.org/debian-security|${DEBIAN_SECURITY_MIRROR}|g" \
        -e "s|http://deb.debian.org/debian|${DEBIAN_MIRROR}|g" \
        /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        fonts-noto-cjk \
        libmagic1 \
        tini \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace/backend
COPY backend/requirements.txt ./requirements.txt
RUN python -m venv "$VIRTUAL_ENV" \
    && pip install --index-url "$PIP_INDEX_URL" -r requirements.txt

WORKDIR /workspace/scripts/zjw
COPY scripts/zjw/package.json scripts/zjw/package-lock.json ./
RUN npm ci --omit=dev --registry "$NPM_REGISTRY" \
    && npx playwright install-deps chromium \
    && npx playwright install chromium
COPY --chown=10001:10001 scripts/zjw/ ./

WORKDIR /workspace/backend
COPY --chown=10001:10001 backend/ ./
COPY frontend/src/features/settings/modelFamilyDefaults.json /workspace/frontend/src/features/settings/modelFamilyDefaults.json

RUN groupadd --gid 10001 mathagent \
    && useradd --uid 10001 --gid mathagent --create-home --shell /usr/sbin/nologin mathagent \
    && mkdir -p /workspace/backend/storage \
    && chown mathagent:mathagent /workspace/backend /workspace/scripts/zjw \
    && chown mathagent:mathagent /workspace/backend/storage

USER mathagent

EXPOSE 8000

ENTRYPOINT ["tini", "--"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
