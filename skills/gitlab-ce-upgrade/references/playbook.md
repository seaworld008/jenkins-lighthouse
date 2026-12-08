# GitLab CE 跨大版本升级详细操作清单（Stage 0–8）

## 阶段 0：维护约定

与业务方 / 用户书面确认：
- 停服维护窗口与通知范围（9 跳 + 三层备份 + 验证约需 50–75 分钟，有代理预拉可稳定控制在 70 分钟内）。
- 目标 GitLab CE 版本（如最新稳定 `19.6.2-ce.0`）与目标 PostgreSQL 大版本（建议与新装默认一致升至 `18`）。
- 升级前禁用写入业务、CI 触发控制；确认升级后私仓与本机镜像保留策略（仅留最新或保留回滚标签）。

## 阶段 1：只读勘察

```bash
bash scripts/survey-gitlab.sh > /tmp/gitlab-survey.txt
cat /tmp/gitlab-survey.txt
```

重点复核 `RISK FLAGS`：
- `BLOCKER`：系统盘或数据盘可用空间 < 15 GB；存在 `db:migrate` `down` 迁移；存在卡死的 `batched_background_migrations`；非 C collation 跨 glibc 大版本未预留索引重建方案。
- `HIGH`：`web_hook_logs_daily` 存在分片键全空行；存在 `detached_partitions`；`gitlab.rb` 与 Compose 配置分裂；外层宿主机 Nginx 站点仍允许 `TLSv1` / `TLSv1.1`。
- `MEDIUM` / `INFO`：Compose 含 `privileged: true` / 缺 `stop_grace_period` / 缺 `shm_size`；遗留退出态 `gitlab-runner`。

## 阶段 2：路径规划与并行镜像预拉

1. 计算升级停靠路径：
```bash
python3 scripts/plan_upgrade_path.py --from 17.6.2-ce.0 --to 19.6.2-ce.0
```
2. 在拥有外网 / 代理的辅助主机流式推送全部所需版本镜像到内网私仓：
```bash
HTTP_PROXY=http://10.0.0.20:7890 HTTPS_PROXY=http://10.0.0.20:7890 \
  bash scripts/prefetch-images.sh registry.example.com/ops/gitlab/gitlab-ce \
  17.8.7-ce.0 17.11.7-ce.0 18.2.8-ce.0 18.5.7-ce.0 18.8.11-ce.0 \
  18.11.15-ce.0 19.2.11-ce.0 19.5.9-ce.0 19.6.2-ce.0
```
3. 在 GitLab 宿主机上开后台并行从内网私仓拉取待用镜像，避免在升级每跳等待拉包；注意单次只提前拉当前可用磁盘能承受的镜像数（保证至少 15 GB 裕量）。

## 阶段 3：三层备份（不可省略）

1. **配置与密钥（含 `gitlab-secrets.json` 与 SSH 主机密钥）**：
   ```bash
   docker exec gitlab_web_1 gitlab-ctl backup-etc
   ls -lht /data/docker/gitlab/config/config_backup | head -n 3
   ```
2. **应用全量备份**：
   ```bash
   docker exec gitlab_web_1 gitlab-backup create
   ```
3. **停服跨盘冷备（最可靠的分钟级回滚底牌）**：
   ```bash
   cd /data/docker/gitlab && docker compose stop
   BK="/root/gitlab-pre-upgrade-17.6.2-$(date +%Y%m%d)"
   mkdir -p "$BK/data"
   cp -a /data/docker/gitlab/config "$BK/config"
   rsync -a --exclude='backups/' --exclude='prometheus/' /data/docker/gitlab/data/ "$BK/data/"
   cp -a /data/docker/gitlab/docker-compose.yml "$BK/"
   cp -a /etc/nginx/conf.d/gitlab.example.com.conf "$BK/"
   cat "$BK/data/postgresql/data/PG_VERSION"
   docker compose up -d
   ```

## 阶段 4：起点版本历史 BBM 与数据一致性清零

在**原版本**先确认 `pending_bbm == 0`：
1. 若存在长期停滞 BBM，先查表内不一致数据（孤儿外键、缺失子表、计数偏差）并在数据库安全修复；
2. 对源码中已删除类的古早 BBM，仅在确认其目标数据已兼容或无用时，按 `UPDATE batched_background_migrations SET status = 3 WHERE id IN (...)` 标记完成；
3. 对仍有源码类的游标 BBM，在 `gitlab-rails runner` 中逐个 `finalize`（加 `Timeout.timeout(180)`），直到 `SELECT count(*) FROM batched_background_migrations WHERE status NOT IN (3, 6);` 为 `0`。

## 阶段 5：逐跳升级与每跳门禁

依次对 `plan_upgrade_path.py` 给出的每个停靠点执行 `scripts/hop-upgrade.sh`：
```bash
# 示例：一般跳
bash scripts/hop-upgrade.sh /data/docker/gitlab/docker-compose.yml gitlab_web_1 \
  registry.example.com/ops/gitlab/gitlab-ce 17.8.7-ce.0 "" 17.6.2-ce.0 keep_prev

# 示例：含 PG 14->16 跳（等待 Boot-Complete + 若仍为 14 则手动 pg-upgrade -V 16 + ANALYZE VERBOSE）
bash scripts/hop-upgrade.sh /data/docker/gitlab/docker-compose.yml gitlab_web_1 \
  registry.example.com/ops/gitlab/gitlab-ce 17.11.7-ce.0 16 17.8.7-ce.0 remove_prev
```
- **中途避坑速查**：
  - 第 1 跳（如 `17.8.7`）之后检查 `gitlab-secrets.json` 已补充 `active_record_encryption_*` 并再做一次 `backup-etc`。
  - 遇到历史日期分区拆离导致的 `PG::CheckViolation`：重挂 `gitlab_partitions_dynamic.<分区>`（`OWNER TO gitlab`）并删除 `detached_partitions` 行，再重跑 `finalize`。
  - 遇到 `19.6.x` `web_hook_logs_daily` 分片键校验失败：按 `web_hooks` 回填缺失分片键，再用 `docker compose up -d --force-recreate` 清零重启计数重跑。
  - 最后一跳完成常规 `db:migrate` 与 BBM 后，执行 `docker exec gitlab_web_1 gitlab-ctl pg-upgrade -V 18`，再次等待 Boot-Complete 并全库执行 `SET statement_timeout = 0; ANALYZE VERBOSE;`。

## 阶段 6：Compose 集中化与宿主机外层 Nginx 加固

1. 用 `assets/docker-compose.yml.tmpl` 替换生产 `docker-compose.yml`（先对照原卷挂载、端口映射、容器名及 `external_url`）：移除 `version:`、`privileged: true`，补全 `stop_grace_period: 5m`、`shm_size: '256m'`、`real_ip_trusted_addresses`、关闭不用组件，保留容器名以便定时备份脚本继续工作。
2. 清理历史停运僵尸容器（如多年前退出态 `gitlab-runner`）。
3. 备份宿主机 `/etc/nginx/`，采样全部活跃 `.conf` 站点的两轮 HTTP/HTTPS 基线，然后参考 `assets/nginx-gitlab.conf.tmpl` 统一收敛：
   - 主配置 `http {}` 加 `ssl_session_cache shared:SSL:10m;` 与 `ssl_session_timeout 10m;`；
   - 全部 `443 ssl` 虚拟主机统一 `ssl_protocols TLSv1.2 TLSv1.3;`、强 AEAD `ssl_ciphers`、`ssl_prefer_server_ciphers off;`；
   - 为 GitLab、Jenkins 等站点补齐独立命名的 `$gitlab_connection_upgrade` / `$jenkins_connection_upgrade` WebSocket 头，防止与其他站点的 `$connection_upgrade` 冲突；
   - `nginx -t` → `nginx -s reload` → 全域名 `--tlsv1.2` / `--tlsv1.3` / `--tls-max 1.1` 逐项对比基线。

## 阶段 7：全量验收

```bash
bash scripts/verify-gitlab.sh gitlab_web_1 https://gitlab.example.com/users/sign_in 2222
```
并与升级前基准表逐项比对，确认 0 数据丢失、密钥全可解密、Gitaly OK、SSH 主机公钥一致、定时备份脚本文档检查通过。

## 阶段 8：收尾与镜像清理

1. 终验收全部通过后，再清理本机起点旧镜像并核对磁盘空间。
2. 若用户要求私仓“仅保留最新”，通过私仓 API（如 Harbor v2.0 `/api/v2.0/projects/<proj>/repositories/<repo>/artifacts`，注意 URL 双重编码 `%252F`）删除除目标版本外的所有历史 artifact，注意若同一 digest 下有其它 tag 时仅删额外 tag。
3. 编写脱敏案例报告并更新 `CHANGELOG.md`。
