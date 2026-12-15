#!/usr/bin/env bash
# 仅供已验证提交和归档、持有 deployment/production.lock 的服务端入口调用。
set -euo pipefail
umask 077
[[ $# == 2 && $1 =~ ^[0-9a-f]{40}$ && $2 == /* && -f $2 && ! -L $2 ]] || exit 64
sha=$1
archive=$2
root=$HOME/mathagent-migration
cd "$root/deployment"
docker_cmd=(sudo -n docker)
compose=("${docker_cmd[@]}" compose -p mathagent-node -f compose.yaml)
apps=(api web worker beat)
backend=mathagent-release-backend:$sha
frontend=mathagent-release-frontend:$sha
mkdir -p "$root/backups/releases"
release=$(mktemp -d "$root/backups/releases/$sha.XXXXXXXX")
previous=$release/previous.yaml
candidate=$release/candidate.yaml

fail() { echo "Deployment stopped: $*" >&2; exit 1; }
container_id() {
    local id
    id=$("${compose[@]}" ps --status running -q "$1") || return 1
    [[ $id =~ ^[0-9a-f]{12,64}$ ]] || return 1
    printf '%s' "$id"
}
db=$(container_id db)
container_id redis >/dev/null
db_query() {
    "${docker_cmd[@]}" exec -i "$db" sh -ec \
        'exec psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -qAt -v ON_ERROR_STOP=1'
}
check_idle() {
    local busy
    busy=$(db_query <<'SQL'
SELECT EXISTS(SELECT FROM import_jobs WHERE status IN ('queued','running'))
    OR EXISTS(SELECT FROM import_batches WHERE execution_status='running' OR discovery_status='running')
    OR EXISTS(SELECT FROM question_processing_runs WHERE status IN ('queued','running'))
    OR EXISTS(SELECT FROM question_metadata_runs WHERE status IN ('queued','running'))
    OR EXISTS(SELECT FROM embedding_rebuild_jobs WHERE status IN ('queued','running'));
SQL
    )
    [[ $busy == f ]] || fail 'unfinished background jobs'
}
check_http() {
    local url
    for url in 8001/api/v1/health 3001/api/v1/health 3001/imports; do
        [[ $(curl -sS --noproxy '*' --max-time 15 -o /dev/null -w '%{http_code}' \
            "http://127.0.0.1:$url") == 200 ]] || return 1
    done
}

# 从容器运行时取得上一版的不可变镜像 ID，兼容首次从手工部署切换。
echo 'services:' > "$previous"
echo 'services:' > "$candidate"
for svc in "${apps[@]}"; do
    cid=$(container_id "$svc")
    image=$("${docker_cmd[@]}" inspect -f '{{.Image}}' "$cid")
    [[ $image =~ ^sha256:[a-f0-9]{64}$ ]] || fail 'unknown live image'
    rollback_tag=mathagent-rollback-$svc:${image#sha256:}
    "${docker_cmd[@]}" image tag "$image" "$rollback_tag"
    next=$backend
    if [[ $svc == web ]]; then next=$frontend; fi
    printf '  %s:\n    image: %s\n' "$svc" "$rollback_tag" >> "$previous"
    printf '  %s:\n    image: %s\n' "$svc" "$next" >> "$candidate"
done
worker=$(container_id worker)
check_http

# 归档只交给 Docker 构建，不能解包覆盖主机上的 source、配置或持久卷。
echo "Building release $sha"
# Phoenix 未启用 IPv4 转发，构建阶段通过宿主网络获取依赖。
"${docker_cmd[@]}" build --network host -t "$backend" -f backend/Dockerfile \
    --build-arg PIP_INDEX_URL=https://pypi.org/simple \
    --build-arg NPM_REGISTRY=https://registry.npmjs.org \
    --build-arg DEBIAN_MIRROR=https://deb.debian.org/debian \
    --build-arg DEBIAN_SECURITY_MIRROR=https://deb.debian.org/debian-security \
    - < "$archive"
"${docker_cmd[@]}" build --network host -t "$frontend" -f frontend/Dockerfile --target runner \
    --build-arg NPM_REGISTRY=https://registry.npmjs.org \
    --build-arg BACKEND_INTERNAL_URL=http://127.0.0.1:8001 - < "$archive"
"${compose[@]}" -f "$candidate" config --quiet

# 应用回滚不恢复用户数据。需修改表结构的版本由单独的兼容迁移先行。
head=$("${docker_cmd[@]}" run --rm --network none --read-only --entrypoint python "$backend" \
    -c 'from alembic.script import ScriptDirectory; print(ScriptDirectory("alembic").get_current_head())')
[[ $head =~ ^[a-zA-Z0-9_]+$ && $head != None ]] || fail 'invalid migration head'
[[ $(db_query <<< 'SELECT version_num FROM alembic_version') == "$head" ]] \
    || fail "database migration required for $head"
check_idle

up() {
    local override=$1
    shift
    "${compose[@]}" -f "$override" up -d --no-deps --no-build --pull never \
        --wait --wait-timeout 180 "$@"
}
publish_override() {
    local temp
    temp=$(mktemp ./live-images.yaml.XXXXXXXX) || return 1
    cp "$1" "$temp" && mv -f "$temp" live-images.yaml
}
phase=draining
recover() {
    local result=$?
    trap - EXIT
    trap '' HUP INT TERM
    if [[ $phase == draining ]]; then
        # 尚未替换镜像，不重建仍可能持有任务的 worker。
        "${compose[@]}" start "${apps[@]}" || echo 'Old services require attention' >&2
    elif [[ $phase == switching ]]; then
        echo "Restoring prior images from $previous" >&2
        if ! { up "$previous" "${apps[@]}" && check_http && publish_override "$previous"; }; then
            echo "Rollback failed; inspect $release" >&2
        fi
    fi
    exit "$result"
}
trap recover EXIT
trap 'exit 130' HUP INT TERM
"${compose[@]}" stop -t 90 beat web api
check_idle
# 暂停新请求和定时投递后再核实实际 worker，无法确认空闲时保持原版本。
"${docker_cmd[@]}" exec -i "$worker" python - <<'PY'
from app.tasks.celery_app import celery_app

# 此部署只有一个 worker，收到一份应答即可，避免每项检查都等待超时。
inspector = celery_app.control.inspect(timeout=4, limit=1)
for query in (inspector.active, inspector.reserved, inspector.scheduled):
    replies = query()
    if not replies or len(replies) != 1 or list(replies.values()) != [[]]:
        raise SystemExit("Worker busy or unavailable")
with celery_app.connection_for_read() as connection:
    # Redis 在最后一条消息出队时删除列表，SimpleQueue.qsize() 的被动
    # 声明会将空队列误报为不存在。Redis transport 普通声明仅统计各优先级长度。
    queued = connection.default_channel.queue_declare(queue=celery_app.conf.task_default_queue)
    if queued.message_count:
        raise SystemExit("Worker queue has pending tasks")
PY
check_idle
"${compose[@]}" stop -t 90 worker
"${docker_cmd[@]}" exec "$db" sh -ec \
    'exec pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > "$release/before.dump"
"${docker_cmd[@]}" exec -i "$db" pg_restore --list < "$release/before.dump" > /dev/null

phase=switching
up "$candidate" api web
check_http
up "$candidate" worker beat
check_http
publish_override "$candidate"
phase=complete
echo "Deployed $sha"
