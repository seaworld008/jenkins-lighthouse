---
name: gitlab-ce-upgrade
description: Safely upgrade legacy Dockerized GitLab CE (14.x/15.x/16.x/17.x/18.x) across required stop releases to the latest stable 19.6.x (updating PostgreSQL 14->16->17->18, Omnibus NGINX, OpenSSL 3.5, Ruby, Gitaly, and OS) with zero data loss. Covers read-only survey, official path planning, parallel registry prefetch via skopeo + proxy, three-layer backup, pre-upgrade stuck BBM & SQL invariant repairs, Boot-Complete waiting race guards, partition/sharding fixes, Compose centralization without privileged mode, external Nginx TLS 1.2/1.3 & WebSocket hardening, full acceptance checks, rollback, and old image pruning.
---

# GitLab CE 跨大版本升级与配置加固

把运行在 Docker Compose 上的老版本 GitLab CE 安全、不丢数据地逐跳升级到最新稳定版（含 PostgreSQL 14 → 16 → 17 → 18、Ubuntu 24.04、OpenSSL 3.5、内置 NGINX、Ruby、Gitaly 全栈更新），并同步完成 Compose 配置收口与外层 Nginx TLS 1.2/1.3 加固。本技能沉淀自一次 262 个仓库生产实例（`17.6.2-ce.0 → 19.6.2-ce.0`）的真实升级，见 `../../case-studies/`。

## 原则

1. **严格按官方 Required Stop 路径逐跳升级，禁止跳版本直跨。** 每跳必须等所有数据库迁移（`db:migrate`）与后台迁移（BBM）清零后才能进入下一跳。
2. **先三层备份，再动任何一行数据或镜像。** 在线配置备份（`backup-etc`）+ 在线全量备份（`gitlab-backup create`）+ 停服跨盘冷备（含 PG 数据目录与 Git 仓库），保留原镜像直至终验收通过。
3. **并行预拉镜像，但绝不改动辅助跳板机的 Docker 守护进程。** 用 `skopeo copy` 经代理流式把全部中间版本镜像预先推入内网私仓，主宿主机直接内网拉取，大幅压低停服窗口。
4. **以 Boot-Complete 为准，不被 Docker `healthy` 欺骗。** PG 大版本升级由镜像入口脚本在 `reconfigure` 之后异步拉起；必须同时确认容器健康、`RestartCount=0`、无 `pg-upgrade|cinc-client|reconfigure` 进程且无 `down:` 服务（连续两次间隔 5 秒通过），再检查 DB 与 BBM。
5. **在起点先清零历史卡死 BBM，再开启第 1 跳。** 先做只读排查与一致性修复（孤儿外键、缺失明细、已移除迁移类、游标对齐），不把旧账带进跨大版本迁移。
6. **配置与 TLS 优化可验证、可回滚。** Compose 改动先过 `docker compose config -q`；外层 Nginx 改造覆盖全部活跃虚拟主机、先采集两轮基线、`nginx -t` 通过后再 `reload`，任一域名异常即刻自动还原。
7. **会改变服务可用性或删除资产的操作必须先向用户确认：** 停服窗口、是否直接升至最新 PostgreSQL 大版本、是否删除旧镜像与私仓历史 Tag、回滚决策；绝不打印任何密码、Token、`gitlab-secrets.json` 或 Harbor 凭据。

## 流程

按阶段推进，详细操作手册见 `references/playbook.md`：

| 阶段 | 做什么 | 产出 |
|---|---|---|
| 0 约定 | 确认维护窗口、PostgreSQL 目标大版本（如 18）、私仓保留策略 | 书面约定 |
| 1 勘察（只读） | `scripts/survey-gitlab.sh` 查版本、 collation、磁盘、历史 BBM、外层 Nginx | 风险等级清单 |
| 2 路径规划与预拉 | `scripts/plan_upgrade_path.py` 计算停靠链；`scripts/prefetch-images.sh` 并行推私仓 | 停靠表、私仓就绪 |
| 3 三层备份 | `backup-etc` → `gitlab-backup create` → 停服跨盘冷备 | 三层独立备份 |
| 4 起点清理 | 修复历史卡死 BBM 与数据一致性，排干待处理 BBM 至 `0` | 起点门禁清零 |
| 5 逐跳升级与门禁 | `scripts/hop-upgrade.sh` 逐跳执行 + PG `14→16→17→18` + `ANALYZE VERBOSE` | 每跳零残留报告 |
| 6 Compose 与 Nginx 加固 | `assets/docker-compose.yml.tmpl` 收口配置；`assets/nginx-gitlab.conf.tmpl` 思路加固全部站点 TLS 1.2/1.3 | 安全基线达成 |
| 7 全量验收 | `scripts/verify-gitlab.sh` + 资产对账 + `doctor:secrets` + `gitaly:check` + TLS/SSH + 定时备份复核 | 验收矩阵全绿 |
| 8 收尾与沉淀 | 验证全过后再按需清理旧镜像与私仓旧 Tag、归档案例与 `CHANGELOG.md` | 脱敏实战案例 |

回滚设计见 `references/rollback.md` 与 `assets/rollback.sh.tmpl`。

## 关键做法

- **升级路径计算**：用 `scripts/plan_upgrade_path.py --from 17.6.2-ce.0 --to 19.6.2-ce.0` 生成完整停靠链与里程碑（含加密密钥首次生成、OS/OpenSSL 跃迁、PG 大版本节点及强制门槛）。
- **生产环境排干 BBM**：禁止在生产环境调用 `BatchedMigrationRunner#run_entire_migration`（会直接报 `RuntimeError`）；改用 `BatchedMigrationRunner#finalize` 包裹 `Timeout.timeout(180)`，状态用 `m.finished? || m.finalized?` 判断（`status_name` 是 Symbol）。
- **日期分区与分片键兜底**：若跨年升级遇到历史 `sent_notifications` 等分区被 `PartitionManager` 拆离导致 `PG::CheckViolation`，先重挂分区并从 `detached_partitions` 清除记录；若遇到毫秒截断导致的分片键漏行（如 `web_hook_logs_daily`），按父表关联回填后再重建。
- **跨大版本核对表名演变**：GitLab 18/19 起 `ci_builds`、`ci_job_artifacts` 已演变为分区表 `p_ci_builds`、`p_ci_job_artifacts`，对账 SQL 必须兼容表名变化。
- **外层 Nginx 批量收敛**：同一台宿主机的其余反代站点往往仍开着 `TLSv1 TLSv1.1 TLSv1.2`，务必顺带排查全部活跃 `.conf`；注意避免重复定义全局 `$connection_upgrade` 映射变量冲突，先采样基线再重载。

## 参考

- `references/playbook.md`：分阶段可执行检查清单（阶段 0–8）
- `references/upgrade-path.md`：GitLab CE 官方停靠路径矩阵、PG 升级说明与并行预拉流程
- `references/pitfalls.md`：10 个真实踩坑（现象 → 原因 → 处理 → 预防）
- `references/verification.md`：全量验收矩阵与通过标准
- `references/rollback.md`：三层备份回滚与 `pg-upgrade` 回退步骤
- `scripts/survey-gitlab.sh`：只读勘察与风险分级脚本
- `scripts/plan_upgrade_path.py`：官方停靠路径规划 CLI（纯标准库，支持 `--json`）
- `scripts/prefetch-images.sh`：经代理用 `skopeo` 并行向私仓同步停靠镜像
- `scripts/hop-upgrade.sh`：单跳门禁升级器（含 Boot-Complete、PG、db:migrate、BBM finalize）
- `scripts/verify-gitlab.sh`：只读全量验收脚本
- `assets/docker-compose.yml.tmpl`：优化后的集中式 `docker-compose.yml` 模板
- `assets/nginx-gitlab.conf.tmpl`：外层 Nginx TLS 1.2/1.3 + 自包含 WebSocket 模板
- `assets/rollback.sh.tmpl`：冷备恢复回滚脚本模板

## 结束时

按 `../../case-studies/TEMPLATE.md` 写一份脱敏实战案例并登记到 `../../case-studies/README.md`；将新坑补入 `references/pitfalls.md`，在案例中标注 `promoted`，并更新 `CHANGELOG.md`。
