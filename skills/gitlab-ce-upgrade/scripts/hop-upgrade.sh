#!/bin/bash
# hop-upgrade.sh - 执行 GitLab CE 单跳升级与门禁校验（含 Boot-Complete 双重等待）
# 用法:
#   bash hop-upgrade.sh <compose_file> <container> <registry_repo> <target_tag> [pg_target_major_or_empty] [prev_tag_or_empty] [keep_prev|remove_prev]
set -euo pipefail

if [ $# -lt 4 ]; then
  echo "Usage: $0 <compose_file> <container> <registry_repo> <target_tag> [pg_target_major] [prev_tag] [keep_prev|remove_prev]" >&2
  exit 2
fi

COMPOSE_FILE="$1"
CONTAINER="$2"
REGISTRY_REPO="$3"
TARGET_TAG="$4"
PG_TARGET="${5:-}"
PREV_TAG="${6:-}"
PREV_ACTION="${7:-keep_prev}"
COMPOSE_DIR=$(dirname "$COMPOSE_FILE")
TARGET_IMAGE="${REGISTRY_REPO}:${TARGET_TAG}"

if ! docker image inspect "$TARGET_IMAGE" >/dev/null 2>&1; then
  echo "ERROR: Local image $TARGET_IMAGE not found. Pull it before stopping GitLab." >&2
  exit 1
fi

DATA_MOUNT=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/var/opt/gitlab"}}{{.Source}}{{end}}{{end}}' "$CONTAINER" 2>/dev/null || echo "/data")
FREE_DATA_MB=$(df -Pm "$DATA_MOUNT" | awk 'NR==2{print $4}')
if [ -n "$FREE_DATA_MB" ] && [ "$FREE_DATA_MB" -lt 15360 ]; then
  echo "ERROR: Insufficient free space on $DATA_MOUNT (${FREE_DATA_MB}MB < 15360MB)." >&2
  exit 1
fi

export TARGET_IMAGE
python3 - "$COMPOSE_FILE" <<'PY'
from pathlib import Path
import os, re, sys
p = Path(sys.argv[1])
img = os.environ["TARGET_IMAGE"]
text = p.read_text(encoding="utf-8")
new_text, count = re.subn(r"^(\s*image:\s*).*$", rf"\1'{img}'", text, flags=re.MULTILINE)
assert count == 1, f"Expected 1 image line in {p}, updated {count}"
p.write_text(new_text, encoding="utf-8")
PY

cd "$COMPOSE_DIR"
docker compose -f "$COMPOSE_FILE" config -q
echo "[$(date -Is)] Recreating $CONTAINER -> $TARGET_IMAGE ..."
docker compose -f "$COMPOSE_FILE" stop
docker compose -f "$COMPOSE_FILE" up -d --force-recreate

wait_boot_complete() {
  local stable=0
  local i st procs down_cnt status_state restarts
  for i in $(seq 1 240); do
    status_state=$(docker inspect -f '{{.State.Status}}' "$CONTAINER" 2>/dev/null || echo "missing")
    restarts=$(docker inspect -f '{{.RestartCount}}' "$CONTAINER" 2>/dev/null || echo "999")
    if [ "$status_state" != "running" ] || [ "$restarts" -gt 0 ]; then
      echo "ERROR: Container abnormal status=$status_state RestartCount=$restarts" >&2
      docker logs --tail 100 "$CONTAINER" >&2 || true
      return 1
    fi
    st=$(docker inspect -f '{{.State.Health.Status}}' "$CONTAINER" 2>/dev/null || echo "unknown")
    if [ "$st" = "unhealthy" ]; then
      echo "ERROR: Container became unhealthy" >&2
      docker logs --tail 100 "$CONTAINER" >&2 || true
      return 1
    fi
    procs=$(docker exec "$CONTAINER" pgrep -fc 'pg-upgrade|pg_upgrade|cinc-client|gitlab-ctl reconfigure' 2>/dev/null || true)
    procs=$(printf '%s' "$procs" | tr -d '[:space:]')
    [ -z "$procs" ] && procs=0
    down_cnt=$(docker exec "$CONTAINER" gitlab-ctl status 2>/dev/null | grep -c '^down:' || true)
    if [ "$st" = "healthy" ] && [ "$procs" -eq 0 ] && [ "$down_cnt" -eq 0 ]; then
      stable=$((stable + 1))
      if [ "$stable" -ge 2 ]; then
        echo "[$(date -Is)] Boot-Complete confirmed (${i}x5s, RestartCount=$restarts)"
        return 0
      fi
    else
      stable=0
    fi
    sleep 5
  done
  echo "ERROR: Timed out waiting for Boot-Complete" >&2
  docker logs --tail 100 "$CONTAINER" >&2 || true
  return 1
}

wait_boot_complete

if [ -n "$PG_TARGET" ]; then
  PG_VER=$(docker exec "$CONTAINER" gitlab-psql -tAc "SHOW server_version;" -d gitlabhq_production | tr -d '[:space:]')
  echo "[$(date -Is)] PG version after Boot-Complete = $PG_VER (want ${PG_TARGET}.*)"
  case "$PG_VER" in
    "${PG_TARGET}".*) ;;
    *)
      if docker exec "$CONTAINER" test -d "/opt/gitlab/embedded/postgresql/${PG_TARGET}"; then
        echo "[$(date -Is)] Running gitlab-ctl pg-upgrade -V ${PG_TARGET} ..."
        if ! docker exec "$CONTAINER" gitlab-ctl pg-upgrade -V "$PG_TARGET"; then
          docker exec "$CONTAINER" tail -n 80 /var/log/gitlab/postgresql/current >&2 || true
          docker exec "$CONTAINER" gitlab-ctl revert-pg-upgrade || true
          exit 1
        fi
        wait_boot_complete
      fi
      ;;
  esac
  PG_VER=$(docker exec "$CONTAINER" gitlab-psql -tAc "SHOW server_version;" -d gitlabhq_production | tr -d '[:space:]')
  case "$PG_VER" in
    "${PG_TARGET}".*) ;;
    *)
      echo "ERROR: Expected PG ${PG_TARGET}.*, got $PG_VER" >&2
      exit 1
      ;;
  esac
  echo "[$(date -Is)] Running ANALYZE VERBOSE ..."
  docker exec "$CONTAINER" gitlab-psql -d gitlabhq_production -c "SET statement_timeout = 0; ANALYZE VERBOSE;" >/dev/null
fi

docker exec "$CONTAINER" head -n 5 /opt/gitlab/version-manifest.txt
docker exec "$CONTAINER" gitlab-ctl status
DOWN_CNT=$(docker exec "$CONTAINER" gitlab-rake db:migrate:status | grep -cE '^\s*down' || true)
echo "db:migrate down count = $DOWN_CNT"
[ "$DOWN_CNT" -eq 0 ]

PENDING_BBM=$(docker exec "$CONTAINER" gitlab-psql -tAc "SELECT count(*) FROM batched_background_migrations WHERE status NOT IN (3, 6);" -d gitlabhq_production | tr -d '[:space:]')
echo "pending_bbm before drain = $PENDING_BBM"
if [ "$PENDING_BBM" -gt 0 ]; then
  docker exec -i "$CONTAINER" gitlab-rails runner - <<'RUBY'
  require "timeout"
  Gitlab::Database::SharedModel.using_connection(ApplicationRecord.connection) do
    runner = Gitlab::Database::BackgroundMigration::BatchedMigrationRunner.new(connection: ApplicationRecord.connection)
    Gitlab::Database::BackgroundMigration::BatchedMigration.where.not(status: [3, 6]).order(:id).each do |m|
      puts "Finalizing BBM #{m.id}: #{m.job_class_name} (#{m.table_name})..."
      $stdout.flush
      Timeout.timeout(180) do
        runner.finalize(m.job_class_name, m.table_name, m.column_name, m.job_arguments)
      end
      m.reload
      puts "  -> status=#{m.status_name}"
      raise "BBM #{m.id} ended in #{m.status_name}" unless m.finished? || m.finalized?
    end
  end
RUBY
  PENDING_BBM=$(docker exec "$CONTAINER" gitlab-psql -tAc "SELECT count(*) FROM batched_background_migrations WHERE status NOT IN (3, 6);" -d gitlabhq_production | tr -d '[:space:]')
  echo "pending_bbm after drain = $PENDING_BBM"
  [ "$PENDING_BBM" -eq 0 ]
fi

if [ "$PREV_ACTION" = "remove_prev" ] && [ -n "$PREV_TAG" ] && [ "$PREV_TAG" != "$TARGET_TAG" ]; then
  docker rmi "${REGISTRY_REPO}:${PREV_TAG}" || true
fi
df -h / "$DATA_MOUNT"
echo "[$(date -Is)] HOP ($TARGET_TAG) COMPLETE!"
