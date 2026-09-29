# 构建职责：安装前端依赖并生成 Next.js 运行镜像。

ARG NODE_BASE_IMAGE=node:24-bookworm-slim
FROM ${NODE_BASE_IMAGE} AS dependencies

ARG NPM_REGISTRY=https://registry.npmmirror.com

WORKDIR /workspace/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --registry "$NPM_REGISTRY"

FROM dependencies AS development

ENV NEXT_TELEMETRY_DISABLED=1 \
    NODE_ENV=development

COPY --chown=node:node frontend/ ./
RUN mkdir -p .next && chown node:node .next

USER node

CMD ["npm", "run", "dev", "--", "--hostname", "0.0.0.0", "--port", "3000"]

FROM dependencies AS builder

ARG BACKEND_INTERNAL_URL=http://127.0.0.1:8000

ENV NEXT_TELEMETRY_DISABLED=1 \
    BACKEND_INTERNAL_URL=${BACKEND_INTERNAL_URL}

COPY frontend/ ./
RUN npm run build

ARG NODE_BASE_IMAGE=node:24-bookworm-slim
FROM ${NODE_BASE_IMAGE} AS runner

ENV HOSTNAME=0.0.0.0 \
    NEXT_TELEMETRY_DISABLED=1 \
    NODE_ENV=production \
    PORT=3000

WORKDIR /workspace/frontend

RUN groupadd --gid 10001 nodejs \
    && useradd --uid 10001 --gid nodejs --create-home --shell /usr/sbin/nologin nextjs

COPY --from=builder --chown=nextjs:nodejs /workspace/frontend/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /workspace/frontend/.next/static ./.next/static

USER nextjs

EXPOSE 3000

CMD ["node", "server.js"]
