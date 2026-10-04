# S1-02 isolated test image. The adapter supplies a curated tar, never the repository root.
FROM maven:3.9.9-eclipse-temurin-21 AS toolchain
FROM python:3.14-slim-bookworm
COPY --from=toolchain /opt/java/openjdk /opt/java/openjdk
COPY --from=toolchain /usr/share/maven /usr/share/maven
ENV JAVA_HOME=/opt/java/openjdk
ENV PATH=/opt/java/openjdk/bin:/usr/share/maven/bin:$PATH
ENV PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends libmagic1 && rm -rf /var/lib/apt/lists/*
WORKDIR /workspace/backend
COPY backend/requirements-dev.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY . /workspace/
RUN mkdir /test-storage && chmod 777 /test-storage
# Resolve IT dependencies at image build time; execution has no external network.
RUN python -c "import json,pathlib; p=pathlib.Path('/workspace'); (p/'backend-java/src/main/resources/isolated-build.properties').write_text('build_sha='+json.loads((p/'test-build-identity.json').read_text())['identity']['head']+'\\n')"
RUN --mount=type=cache,target=/root/.m2 mvn -f /workspace/backend-java/pom.xml -B -ntp verify && \
    mvn -f /workspace/backend-java/pom.xml -B -ntp -Ppostgres-it org.apache.maven.plugins:maven-dependency-plugin:3.8.1:go-offline && \
    chmod -R a+rX /root/.m2 && cp -a /root/.m2 /opt/maven-cache
CMD ["python", "-c", "import time; time.sleep(86400)"]
