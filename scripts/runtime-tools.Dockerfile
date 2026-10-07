# 构建职责：构建运行时诊断工具镜像。

FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /opt/math-agent
COPY scripts/runtime_env.py ./runtime_env.py
COPY scripts/runtime_storage.py ./runtime_storage.py

ENTRYPOINT ["python", "/opt/math-agent/runtime_env.py"]
