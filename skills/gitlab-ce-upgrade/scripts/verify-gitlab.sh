#!/bin/bash
# verify-gitlab.sh - 只读执行 GitLab CE 升级后全量健康、数据与协议验收
# 用法: bash verify-gitlab.sh [container] [https_sign_in_url] [ssh_port]
set -euo pipefail

CONTAINER="${1:-gitlab_web_1}"
SIGN_IN_URL="${2:-https://gitlab.example.com/users/sign_in}"
SSH_PORT="${3:-2222}"

echo "=== 1. Container & Versions ==="
docker inspect -f 'Image={{.Config.Image}} Status={{.State.Status}} RestartCount={{.RestartCount}} Health={{.State.Health.Status}} Privileged={{.HostConfig.Privileged}}' "$CONTAINER"
docker exec "$CONTAINER" head -n 5 /opt/gitlab/version-manifest.txt
docker exec "$CONTAINER" grep -E '^(gitlab-rails|gitaly|git |gitlab-shell|nginx|ruby|openssl|postgresql|postgresql_new|redis |prometheus|alertmanager) ' /opt/gitlab/version-manifest.txt || true
docker exec "$CONTAINER" /opt/gitlab/embedded/bin/openssl version
docker exec "$CONTAINER" gitlab-psql -tAc "SELECT version();" -d gitlabhq_production

echo "=== 2. Services, Migrations, BBMs, Secrets & Gitaly ==="
docker exec "$CONTAINER" gitlab-ctl status
DOWN_CNT=$(docker exec "$CONTAINER" gitlab-rake db:migrate:status | grep -cE '^\s*down' || true)
echo "db_migrate_down=$DOWN_CNT"
[ "$DOWN_CNT" -eq 0 ]

PENDING_BBM=$(docker exec "$CONTAINER" gitlab-psql -tAc "SELECT count(*) FROM batched_background_migrations WHERE status NOT IN (3, 6);" -d gitlabhq_production | tr -d '[:space:]')
echo "pending_bbm=$PENDING_BBM"
[ "$PENDING_BBM" -eq 0 ]

docker exec "$CONTAINER" gitlab-rake gitlab:doctor:secrets
docker exec "$CONTAINER" gitlab-rake gitlab:gitaly:check

echo "=== 3. DB Inventory Reconciliation ==="
CI_TBL="ci_builds"
ART_TBL="ci_job_artifacts"
if [ "$(docker exec "$CONTAINER" gitlab-psql -tAc "SELECT to_regclass('public.p_ci_builds') IS NOT NULL;" -d gitlabhq_production | tr -d '[:space:]')" = "t" ]; then
  CI_TBL="p_ci_builds"
  ART_TBL="p_ci_job_artifacts"
fi
docker exec "$CONTAINER" gitlab-psql -d gitlabhq_production -v ON_ERROR_STOP=1 -c "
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
  (SELECT count(*) FROM keys) AS total_keys,
  (SELECT count(*) FROM web_hook_logs_daily) AS web_hook_logs_daily,
  (SELECT count(*) FROM web_hook_logs_daily WHERE num_nonnulls(organization_id, group_id, project_id) != 1) AS web_hook_logs_violating;
"

echo "=== 4. HTTPS / TLS 1.3 / Legacy TLS Rejection ==="
curl -skI --max-time 10 "$SIGN_IN_URL" | head -n 5
curl -skI --tlsv1.3 --max-time 10 "$SIGN_IN_URL" | head -n 5
if curl -sk --tls-max 1.1 --max-time 5 "$SIGN_IN_URL" -o /dev/null; then
  echo "ERROR: Legacy TLS <= 1.1 unexpectedly succeeded!" >&2
  exit 1
else
  echo "OK: TLS <= 1.1 rejected"
fi

echo "=== 5. SSH Host Keys ==="
if command -v ssh-keyscan >/dev/null 2>&1; then
  ssh-keyscan -p "$SSH_PORT" 127.0.0.1 2>/dev/null || true
fi
echo "VERIFY_GITLAB_PASSED"
