"""Build an immutable, curated test image; never send .env or host venvs to Docker."""
import io
import tarfile

from . import test_build_identity as build

DOCKERFILE = b'''FROM python:3.14-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends libmagic1 && rm -rf /var/lib/apt/lists/*
WORKDIR /workspace/backend
COPY backend/requirements-dev.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY . /workspace/
ENV PYTHONDONTWRITEBYTECODE=1
RUN mkdir /test-storage && chmod 777 /test-storage
CMD ["python", "-c", "import time; time.sleep(86400)"]
'''


def image_context(root):
    """组装镜像构建上下文 tar，回填 build_context_sha256 后返回已校验的构建身份。"""
    recipe = build._read(root, 'backend-java/Dockerfile')
    files, identity, inventory = build.capture(root, recipe)
    files['Dockerfile'] = recipe
    files['test-build-identity.json'] = build.encoded(dict(identity=identity, inputs=inventory))
    data = pack(files)
    identity['build_context_sha256'] = build.sha(data)
    return data, build.validate(identity)


def pack(files):
    """把文件字典按名排序打成无压缩 tar；mtime 固定为 1，避免被 Maven 资源过滤跳过。"""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w') as archive:
        for name, data in sorted(files.items()):
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode = len(data), 0o644
            # Maven resource filtering treats absent destination mtime as zero.
            # Epoch-zero source files can therefore be incorrectly skipped.
            entry.mtime = 1
            archive.addfile(entry, io.BytesIO(data))
    return out.getvalue()


def verify_unchanged(root, identity):
    """重新生成构建上下文并比对身份，不一致时抛 TEST_DOCKER_SOURCE_CHANGED。"""
    _, current = image_context(root)
    if current != identity:
        from .model import ToolError
        raise ToolError('TEST_DOCKER_SOURCE_CHANGED')
