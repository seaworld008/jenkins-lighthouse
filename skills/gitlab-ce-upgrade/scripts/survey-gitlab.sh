#!/bin/bash
# survey-gitlab.sh - 只读勘察 Docker 化 GitLab CE 实例与宿主机外层 Nginx（不修改任何状态）
# 用法: bash survey-gitlab.sh [container_name] > gitlab-survey.txt
export LC_ALL=C
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

CONTAINER="${1:-gitlab_web_1}"
FLAGS=""

flag() {
  FLAGS="${FLAGS}[$1] $2"$'\n'
}

sec() {
  echo
  echo "===== $* ====="
}

has() {
  command -v "$1" >/dev/null 2>&1
}

sec CONTAINER_AND_COMPOSE
if ! has docker; then
  echo "docker command not found"
  exit 1
fi
docker ps -a --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}'
if ! docker inspect "$CONTAINER" >/dev/null 2>&1; then
  echo "Container $CONTAINER not found"
  exit 1
fi

IMAGE=$(docker inspect -f '{{.Config.Image}}' "$CONTAINER" 2>/dev/null)
PRIV=$(docker inspect -f '{{.HostConfig.Privileged}}' "$CONTAINER" 2>/dev/null)
STOP_GRACE=$(docker inspect -f '{{.Config.StopTimeout}}' "$CONTAINER" 2>/dev/null)
SHM_SIZE=$(docker inspect -f '{{.HostConfig.ShmSize}}' "$CONTAINER" 2>/dev/null)
COMPOSE_DIR=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$CONTAINER" 2>/dev/null)
echo "container=$CONTAINER image=$IMAGE privileged=$PRIV stop_timeout=$STOP_GRACE shm_size=$SHM_SIZE compose_dir=${COMPOSE_DIR:-unknown}"
[ "$PRIV" = "true" ] && flag INFO "容器启用了 privileged=true：升级收口可在 compose 中移除后验证兼容性"
[ -z "$SHM_SIZE" ] || [ "$SHM_SIZE" -lt 268435456 ] 2>/dev/null && flag MEDIUM "容器 shm_size 小于 256MB（${SHM_SIZE:-unknown}）：建议在 compose 设置 shm_size: '256m'"
[ -z "$STOP_GRACE" ] || [ "$STOP_GRACE" -lt 120 ] 2>/dev/null && flag MEDIUM "容器 stop_grace_period 偏小（${STOP_GRACE:-10}s）：建议设 5m 避免强杀导致 PG 锁残留"

if docker ps -a --format '{{.Names}} {{.Status}}' | grep -iE 'gitlab-runner.*exited'; then
  flag INFO "宿主机存在退出态僵尸 gitlab-runner 容器，可确认业务确认无需后清理"
fi

if [ -n "$COMPOSE_DIR" ] && [ -f "$COMPOSE_DIR/docker-compose.yml" ]; then
  if grep -qE '^version:' "$COMPOSE_DIR/docker-compose.yml"; then
    flag INFO "docker-compose.yml 含已废弃的 version: 字段，可移除"
  fi
fi

CFG_MOUNT=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/etc/gitlab"}}{{.Source}}{{end}}{{end}}' "$CONTAINER" 2>/dev/null)
DATA_MOUNT=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/var/opt/gitlab"}}{{.Source}}{{end}}{{end}}' "$CONTAINER" 2>/dev/null)
echo "config_mount=${CFG_MOUNT:-unknown} data_mount=${DATA_MOUNT:-unknown}"
if [ -n "$CFG_MOUNT" ] && [ -f "$CFG_MOUNT/gitlab.rb" ]; then
  ACTIVE_RB=$(grep -cvE '^\s*(#|$)' "$CFG_MOUNT/gitlab.rb" || true)
  echo "gitlab.rb active lines=$ACTIVE_RB"
  [ "$ACTIVE_RB" -gt 0 ] && flag INFO "gitlab.rb 仍有 $ACTIVE_RB 行有效配置：收口时可评估迁移进 docker-compose.yml GITLAB_OMNIBUS_CONFIG"
fi

sec DISK_AND_MEMORY
df -hT / "${DATA_MOUNT:-/data}" 2>/dev/null || df -hT /
ROOT_AVAIL_MB=$(df -Pm / 2>/dev/null | awk 'NR==2{print $4}')
DATA_AVAIL_MB=$(df -Pm "${DATA_MOUNT:-/}" 2>/dev/null | awk 'NR==2{print $4}')
echo "root_avail_mb=${ROOT_AVAIL_MB:-0} data_avail_mb=${DATA_AVAIL_MB:-0}"
[ -n "$ROOT_AVAIL_MB" ] && [ "$ROOT_AVAIL_MB" -lt 15360 ] && flag BLOCKER "根分区剩余不足 15GB（${ROOT_AVAIL_MB}MB）：不足以安全保留跨盘冷备"
[ -n "$DATA_AVAIL_MB" ] && [ "$DATA_AVAIL_MB" -lt 15360 ] && flag BLOCKER "数据盘剩余不足 15GB（${DATA_AVAIL_MB}MB）：不足以完成 PostgreSQL 就地升级与临时解压"
free -h 2>/dev/null || true

sec GITLAB_AND_PG_VERSIONS
docker exec "$CONTAINER" cat /opt/gitlab/version-manifest.txt 2>/dev/null | head -n 5 || true
docker exec "$CONTAINER" grep -E '^(gitlab-rails|gitaly|git |gitlab-shell|nginx|ruby|openssl|postgresql|postgresql_new|redis |prometheus) ' /opt/gitlab/version-manifest.txt 2>/dev/null || true
docker exec "$CONTAINER" cat /etc/os-release 2>/dev/null | grep -E '^(PRETTY_NAME|VERSION_ID)=' || true
docker exec "$CONTAINER" gitlab-ctl status 2>/dev/null || true

PG_VER=$(docker exec "$CONTAINER" gitlab-psql -tAc "SHOW server_version;" -d gitlabhq_production 2>/dev/null | tr -d '[:space:]')
PG_COLL=$(docker exec "$CONTAINER" gitlab-psql -tAc "SELECT encoding||'|'||datcollate||'|'||datctype FROM pg_database WHERE datname='gitlabhq_production';" -d gitlabhq_production 2>/dev/null | tr -d '[:space:]')
DB_SIZE=$(docker exec "$CONTAINER" gitlab-psql -tAc "SELECT pg_size_pretty(pg_database_size('gitlabhq_production'));" -d gitlabhq_production 2>/dev/null | tr -d '[:space:]')
echo "pg_version=${PG_VER:-unknown} collation=${PG_COLL:-unknown} db_size=${DB_SIZE:-unknown}"
case "$PG_COLL" in
  *"|C|C"*|*"|C.UTF-8|C.UTF-8"*|*"|C.utf8|C.utf8"*) ;;
  "") flag HIGH "无法读取 PostgreSQL collation，先确认数据库状态" ;;
  *) flag BLOCKER "PostgreSQL collation 为 $PG_COLL（非 C）：跨 glibc 升级后必须评估全库 reindexdb" ;;
esac

sec MIGRATION_AND_PARTITION_HEALTH
DOWN_MIG=$(docker exec "$CONTAINER" gitlab-rake db:migrate:status 2>/dev/null | grep -cE '^\s*down' || true)
PENDING_BBM=$(docker exec "$CONTAINER" gitlab-psql -tAc "SELECT count(*) FROM batched_background_migrations WHERE status NOT IN (3, 6);" -d gitlabhq_production 2>/dev/null | tr -d '[:space:]')
DETACHED_CNT=$(docker exec "$CONTAINER" gitlab-psql -tAc "SELECT count(*) FROM detached_partitions;" -d gitlabhq_production 2>/dev/null | tr -d '[:space:]')
WH_VIOL=$(docker exec "$CONTAINER" gitlab-psql -tAc "SELECT count(*) FROM web_hook_logs_daily WHERE num_nonnulls(organization_id, group_id, project_id) != 1;" -d gitlabhq_production 2>/dev/null | tr -d '[:space:]')
echo "db_migrate_down=${DOWN_MIG:-unknown} pending_bbm=${PENDING_BBM:-unknown} detached_partitions=${DETACHED_CNT:-unknown} web_hook_logs_sharding_violations=${WH_VIOL:-unknown}"

[ -n "$DOWN_MIG" ] && [ "$DOWN_MIG" -gt 0 ] 2>/dev/null && flag BLOCKER "存在 $DOWN_MIG 个未完成 db:migrate（down），升级前必须处理"
[ -n "$PENDING_BBM" ] && [ "$PENDING_BBM" -gt 0 ] 2>/dev/null && {
  flag BLOCKER "存在 $PENDING_BBM 个未完成/卡死 batched_background_migrations，必须先在当前版本清零"
  docker exec "$CONTAINER" gitlab-psql -d gitlabhq_production -c "SELECT id, job_class_name, table_name, status, updated_at FROM batched_background_migrations WHERE status NOT IN (3, 6) ORDER BY id;" 2>/dev/null || true
}
[ -n "$DETACHED_CNT" ] && [ "$DETACHED_CNT" -gt 0 ] 2>/dev/null && flag HIGH "存在 $DETACHED_CNT 个 detached_partitions，跨年旧分区回填（如 sent_notifications）可能需要先重挂"
[ -n "$WH_VIOL" ] && [ "$WH_VIOL" -gt 0 ] 2>/dev/null && flag HIGH "web_hook_logs_daily 存在 $WH_VIOL 条分片键空行，升至 19.6.x 约束校验前需从 web_hooks 回填或清理孤儿"

sec ASSET_INVENTORY
CI_TBL="ci_builds"
ART_TBL="ci_job_artifacts"
if [ "$(docker exec "$CONTAINER" gitlab-psql -tAc "SELECT to_regclass('public.p_ci_builds') IS NOT NULL;" -d gitlabhq_production 2>/dev/null | tr -d '[:space:]')" = "t" ]; then
  CI_TBL="p_ci_builds"
  ART_TBL="p_ci_job_artifacts"
fi
docker exec "$CONTAINER" gitlab-psql -d gitlabhq_production -c "
SELECT
  (SELECT count(*) FROM projects) AS projects,
  (SELECT count(*) FROM projects WHERE pending_delete = false) AS projects_active,
  (SELECT count(*) FROM namespaces WHERE type = 'Group') AS groups,
  (SELECT count(*) FROM users) AS users_total,
  (SELECT count(*) FROM users WHERE state = 'active' AND user_type = 0) AS users_active_human,
  (SELECT count(*) FROM $CI_TBL) AS ci_builds,
  (SELECT count(*) FROM $ART_TBL) AS ci_artifacts,
  (SELECT count(*) FROM uploads) AS uploads,
  (SELECT count(*) FROM web_hooks) AS web_hooks,
  (SELECT count(*) FROM oauth_applications) AS oauth_apps,
  (SELECT count(*) FROM keys WHERE type = 'DeployKey') AS deploy_keys,
  (SELECT count(*) FROM keys) AS total_keys;
" 2>/dev/null || true

sec EXTERNAL_NGINX_AND_BACKUP
NGINX_DIR=""
for cand in /etc/nginx /data/nginx; do
  if [ -d "$cand/conf.d" ]; then
    NGINX_DIR="$cand"
    break
  fi
done
if [ -n "$NGINX_DIR" ]; then
  echo "Detected host nginx config dir: $NGINX_DIR"
  for f in "$NGINX_DIR"/conf.d/*.conf; do
    [ -e "$f" ] || continue
    if grep -qE 'ssl_protocols.*(TLSv1([^.]|$)|TLSv1\.1)' "$f"; then
      flag HIGH "宿主机 Nginx $(basename "$f") 仍允许 TLSv1/TLSv1.1，建议统一收紧为 TLSv1.2 TLSv1.3"
    fi
  done
  if grep -rn 'map \$http_upgrade \$connection_upgrade' "$NGINX_DIR"/conf.d/*.conf "$NGINX_DIR/nginx.conf" 2>/dev/null; then
    flag INFO "Nginx 中已有 \$connection_upgrade 全局映射：新增站点请使用独立映射名（如 \$gitlab_connection_upgrade）防冲突"
  fi
fi

echo "--- root known_hosts gitlab entries ---"
grep -i 'gitlab' /root/.ssh/known_hosts 2>/dev/null | cut -d' ' -f1-2 || echo "(none)"
echo "--- cron gitlab jobs ---"
grep -rn 'gitlab' /etc/cron* /var/spool/cron/ 2>/dev/null || true

sec RISK_FLAGS
if [ -n "$FLAGS" ]; then
  printf '%s' "$FLAGS"
else
  echo "(none)"
fi
