# GitLab CE 跨大版本升级 pitfalls（现象 → 原因 → 处理）

以下全部来自真实 262 仓库生产环境 `17.6.2-ce.0 → 19.6.2-ce.0` 升级及宿主机全站 Nginx TLS 加固实战（2026-12-08）。

### P1. PG 自动升级未完成 Docker 就显示 `healthy`，抢跑校验直接撞车

- **现象**：Hop 2（`17.11.7`）或 Hop 6（`18.11.15`）容器重建后，`docker inspect` 状态已显示 `healthy`，紧接着执行 `SHOW server_version;` 或 `db:migrate` / BBM 时发现 PostgreSQL 仍在重启甚至报 `Connection refused`。
- **原因**：GitLab Omnibus Docker 入口 `/assets/wrapper` 是在执行完 `gitlab Reconfigured!`（此时 healthcheck 已能通）**之后**，才异步拉起 `gitlab-ctl pg-upgrade -w --skip-disk-check`；而 `pg-upgrade` 执行期间会切换停服页面、重启 PostgreSQL 并再跑一次 `cinc-client` 收尾。
- **处理**：升级门禁绝不单独以 `State.Health.Status == healthy` 为准，必须等待 **Boot-Complete**：每 5 秒轮询，同时满足 `State.Status == running`、`RestartCount == 0`、`State.Health.Status == healthy`、`pgrep -fc 'pg-upgrade|pg_upgrade|cinc-client|gitlab-ctl reconfigure' == 0`、`gitlab-ctl status | grep -c '^down:' == 0`，且连续两次间隔 5 秒确认，才允许查询 `SHOW server_version;` 或跑 Rails 命令。
- **预防**：已固化进 `scripts/hop-upgrade.sh` 的 `wait_boot_complete()`；只有在 Boot-Complete 之后仍处于旧 PG 大版本且新 PG 目录存在时，才手工执行 `gitlab-ctl pg-upgrade -V <目标主版本>`。

### P2. 在生产容器用 `run_entire_migration` 排干 BBM 报错，直接 `finalize` 又可能无限重试卡死

- **现象**：按某些网上教程在 `gitlab-rails runner` 里调用 `BatchedMigrationRunner#run_entire_migration`，直接抛出 `RuntimeError: this method is not intended for use in real environments`；改用状态字符串比较 `m.status_name == 'finished'` 也漏判；而当某个迁移因业务数据异常反复失败时，`run_migration_while` 会陷入死循环直至命令超时。
- **原因**：生产环境禁用 `run_entire_migration`；Rails 中 `m.status_name` 返回的是 Symbol（如 `:finished`），且 `finalize` 内部带重试循环。
- **处理**：统一使用 `BatchedMigrationRunner#finalize(m.job_class_name, m.table_name, m.column_name, m.job_arguments)` 包裹在 `Gitlab::Database::SharedModel.using_connection(ApplicationRecord.connection)` 内，每条加上 `Timeout.timeout(180)`，并通过 `m.finished? || m.finalized?` 校验终态；失败即中断输出完整异常堆栈而不是无限挂起。
- **预防**：已内置到 `scripts/hop-upgrade.sh`。

### P3. 起点版本早已存在历史卡死的 BBM 与脏外键，带入升级链必炸

- **现象**：在 `17.6.2` 起点勘察时即发现 36 个自去年以来停滞在 active/failed 状态的 BBM，如 `FixInconsistentCiBuildsRunnerIds`、`BackfillMissingNamespaceDetails`、`BackfillProjectSettings`、`BackfillProjectsStarCount` 以及 11 个在后续版本源码中已被删除类名的 BBM；同时个别迁移子任务（如 job `id=26`）死锁报错。
- **原因**：长期运行未及时处理的孤儿记录（已删除 runner 仍被 `ci_builds` 引用）、缺失子表行（历史项目缺 `namespace_details`/`project_settings`），以及早年跨版本遗留的已下线 BBM 定义。
- **处理**：**在升级第 1 跳之前于原版本上解决**：按真实业务外键清理或补齐数据（清理 71 条孤儿 `runner_id`、补齐 98 条 `namespace_details` 和 81 条 `project_settings`、重算 43 个 `projects.star_count`），将源代码中已无对应类的历史 BBM 及无法自愈的僵尸记录置为 `status=3`（finished），再对可重跑的游标 BBM 逐一 `finalize` 直至 `status NOT IN (3, 6)` 为 `0`。
- **预防**：`scripts/survey-gitlab.sh` 在勘察阶段将卡死 BBM 标为 `BLOCKER`，禁止带病启跳。

### P4. 系统时间距历史数据超过 1 年，被拆离的日期分区阻塞回填

- **现象**：Hop 3（`18.2.8`）执行 `BBM 597 (BackfillSentNotificationsAfterPartition)` 时抛出：`PG::CheckViolation: no partition of relation "sent_notifications" found for row`。
- **原因**：表中存在去年日期（例如 2025-04-02）的历史行，超过 1 年保留窗后被 GitLab `PartitionManager` 自动从父表 DETACH 并写入 `detached_partitions` 表，后续建分区 `CREATE TABLE IF NOT EXISTS` 跳过但父表已不路由该月份。
- **处理**：将 `gitlab_partitions_dynamic.<目标月份分区>` 重新 `ATTACH PARTITION` 回父表（确认 `OWNER TO gitlab`，若不存在则按规范范围建表并赋权），删除 `detached_partitions` 中对应记录，重置该 BBM 与失败 job 后重跑 `finalize` 即通过。
- **预防**：`scripts/survey-gitlab.sh` 升级前即巡检 `detached_partitions` 表数量及明细，提前给出 `MEDIUM`/`HIGH` 预警。

### P5. `web_hook_logs_daily` 毫秒游标截断漏行，在 `19.6.x` 约束校验阶段引发崩溃重启循环

- **现象**：升至 `19.6.2` 后 `db:migrate` 在 `20261015120914 RevalidateWebHookLogsDailyShardingKeyConstraint` 失败并导致容器反复崩溃重启（`RestartCount` 持续增长）：
  `PG::CheckViolation: ERROR: check constraint "check_19dc80d658" of relation "web_hook_logs_daily_YYYYMMDD" is violated by some row`
- **原因**：三环叠加所致——（1）当日某行日志的 `created_at` 带微秒小数（`.688665`），早先 `18.11` 执行的 `BackfillWebHookLogsDailyShardingKeys` 记录的 `max_cursor` 将时间戳截断到毫秒（`.688Z`），以 **665 微秒之差** 漏掉了这条最新记录的 `project_id` 回填；（2）其父级 `web_hooks` 真实存在，因此 `19.5` 的 `CleanupWebHookLogsDailyShardingKeyOrphans` 依法保留了该非孤儿记录；（3）到 `19.6` 执行 `VALIDATE CONSTRAINT` 时要求每行恰有 1 个非空分片键（`num_nonnulls(group_id, organization_id, project_id) = 1`），于是报错中断。
- **处理**：连接 PostgreSQL，使用与 `BackfillWebHookLogsDailyShardingKeys` 完全一致的关联逻辑从 `web_hooks` 回填缺省分片键（仅当父级不存在时才清理真正孤儿行），确认违例行数为 `0` 后执行 `docker compose up -d --force-recreate`（将 `RestartCount` 归零重跑），迁移一次性通过。
- **预防**：`scripts/survey-gitlab.sh` 直接检查 `web_hook_logs_daily` 是否存在 `num_nonnulls(organization_id, group_id, project_id) != 1` 行；`scripts/hop-upgrade.sh` 对 `RestartCount > 0` 立即失败报警。

### P6. GitLab 18/19 将 `ci_builds` 变为分区父表 `p_ci_builds`，沿用老对账 SQL 报错

- **现象**：升级前后资产数量对账时执行 `SELECT count(*) FROM ci_builds;` 返回 `ERROR: relation "ci_builds" does not exist`。
- **原因**：GitLab 18/19 完成了 CI 分区重构，主表由 `p_ci_builds`、`p_ci_job_artifacts` 接管，`ci_builds` 视图/旧表下线。
- **处理**：校验脚本先查 `to_regclass('public.p_ci_builds')`，若存在则统计 `p_ci_builds` 与 `p_ci_job_artifacts`，仅在老版本不存在时回退至 `ci_builds` / `ci_job_artifacts`。
- **预防**：已内置在 `scripts/survey-gitlab.sh` 和 `scripts/verify-gitlab.sh` 中。

### P7. 宿主机外层 Nginx 已有站点定义 `$connection_upgrade` 导致重复冲突，且老站点仍开着 `TLSv1`

- **现象**：仅修改 `gitlab.example.com` 的外层 Nginx 配置增加 `map $http_upgrade $connection_upgrade` 时，`nginx -t` 可能因同目录下已有站点（如 n8n）定义了全局 `$connection_upgrade` 而报 `duplicate "connection_upgrade" variable`；同时排查 `/etc/nginx/conf.d/*.conf` 常发现同机托管的 Jenkins、Nexus、Verdaccio、Nacos、WAF 等十余个配置文件长期仍停留在 `ssl_protocols TLSv1 TLSv1.1 TLSv1.2;` 与弱密码套件。
- **原因**：Nginx 的 `conf.d/*.conf` 均被主配置 `include` 在同一个 `http {}` 上下文中，站点里的 `map` 变量实际属于全局作用域；且历史业务 vhost 配置往往多年未统一基线。
- **处理**：各站点需要自包含 WebSocket 映射时使用唯一变量名（如 `$gitlab_connection_upgrade`、`$jenkins_connection_upgrade`）；借 GitLab 升级窗口全量备份 `/etc/nginx/conf.d/`，按两轮探测基线一次性将所有活跃站点收敛到 `TLSv1.2 TLSv1.3` + 纯前向保密 AEAD 套件 + 全局 `ssl_session_cache`，`nginx -t && nginx -s reload` 后逐域名实测通过 TLS 1.2/1.3 并拒绝 TLS 1.0/1.1。
- **预防**：模板 `assets/nginx-gitlab.conf.tmpl` 采用独立 `$gitlab_connection_upgrade` 变量命名；`scripts/survey-gitlab.sh` 会顺带巡检同机全部 Nginx `.conf` 的旧 TLS 配置。

### P8. 老 Compose 的三大隐患：`privileged: true`、`gitlab.rb` 双头配置与默认 `10s` 强杀

- **现象**：旧版 Compose 常见 `version: '3'`、`privileged: true`、无 `stop_grace_period`、缺少 `shm_size`、配置一半写在 `gitlab.rb` 一半写在 `GITLAB_OMNIBUS_CONFIG`，以及升级到 `19.6` 后外层反向代理流量被内置限流误伤。
- **原因**：Docker 默认停止超时仅 `10s`，来不及让内置 PostgreSQL 干净落盘就发 `SIGKILL` 容易残留锁文件；缺少 `shm_size: '256m'` 会使内置 Prometheus 共享内存不足；不设置 `real_ip_trusted_addresses` 会让 GitLab 只看到反代宿主机内网 IP。
- **处理**：升级收口阶段切换至 `assets/docker-compose.yml.tmpl`：移除 `version:` 与 `privileged: true`（在 `19.6.2-ce.0` 上实测无 `privileged` 完全健康运行），加上 `stop_grace_period: 5m` 与 `shm_size: '256m'`，配置全部集中到 `GITLAB_OMNIBUS_CONFIG` 并补全 `real_ip_*` 透传、显式关闭未用的 Registry/Pages/Mattermost；保留原有卷挂载、端口映射与 `container_name`（保障夜间 cron 备份脚本无感兼容）。
- **预防**：升级收尾时逐项核对 `RestartCount=0` 与外层 cron 备份脚本自检。

### P9. 9 跳累计拉取 > 30 GB 镜像塞满磁盘，导致中间跳或 PG 升级失败

- **现象**：若不边升级边删除中间版本镜像，30+ GB 的 Docker overlay2 层叠加 `gitlab-backup` 与跨盘冷备，极易把系统盘或 `/data` 打满，触发 `pg-upgrade` 磁盘检查报错或容器异常。
- **处理**：每跳验收门禁（`db:migrate` 0 down、`pending_bbm == 0`）通过后，**立即 `docker rmi` 删除上一跳的中间镜像**（例如升完 18.2 删 17.11，唯独留着起点镜像 `17.6.2` 直到终点全面验收通过），并检查 `df -h / /data` 保持 ≥ 15 GB 可用空间；终验收通过后再按用户约定清理起点旧镜像与私仓旧 Tag（用 Harbor API v2.0 保留目标 Tag 并删尽旧 artifact）。
- **预防**：已强制固化为 `scripts/hop-upgrade.sh` 参数与每一跳后的磁盘断言。

### P10. PostgreSQL 14 → 16 → 17 → 18 与 OS 跃迁后的 collation / 统计信息问题

- **现象**：跨多个 PostgreSQL 主版本并历经 `Ubuntu 22.04 (glibc 2.35) → Ubuntu 24.04` 后，若数据库未提前检查 collation 或升级后不重算统计信息，可能出现索引排序异常或查询计划退化，且 `19.6` 会同时并存 `postgresql`（兼容槽位 17.x）与 `postgresql_new`（18.x）。
- **处理**：起点勘察时先确认 `datcollate`、`datctype`（若非 `C`/`C.UTF-8` 且 glibc 跨代，须评估 `reindexdb` 窗口）；每次 PG 主版本跃迁（`14→16`、`16→17`、`17→18`）之后均执行 `SET statement_timeout = 0; ANALYZE VERBOSE;`；确认服务版本以 `SELECT version();` 为准而非只看 `version-manifest.txt` 的旧 `postgresql` 字段。
- **预防**：`scripts/survey-gitlab.sh` 升级前输出编码/排序规则；`scripts/hop-upgrade.sh` 支持 `--pg-major <V>` 自动校验并执行 `ANALYZE VERBOSE`。
