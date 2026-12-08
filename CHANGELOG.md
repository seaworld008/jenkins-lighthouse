# Changelog

本仓库遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [SemVer](https://semver.org/lang/zh-CN/)。每个版本的全部说明也会作为 GitHub Release 的发布说明。

## [0.3.0] - 2026-12-08

增强 **nginx-vuln-upgrade** 全站巡检、CVE 暴露面精准排查、TLS 1.2/1.3 与 AEAD 套件门禁收敛及残余清理能力，并补齐 OpenSSL 3.x 客户端验证与兼容性回调保护。

### Added

- 升级 `skills/nginx-vuln-upgrade/scripts/tls_scan.py`（核心判定与命令行构建已覆盖单元测试 `unit-tested`；五项握手逻辑已在 82 个双云 HTTPS 站点实测验证 `verified-on-real-run`）：
  - 探测 `TLS 1.0` / `TLS 1.1` / `WEAK_CBC` 时注入 `OPENSSL_CONF=/dev/null` 与 `-cipher DEFAULT:@SECLEVEL=0`，彻底消除 OpenSSL 3.x 默认策略导致的客户端假阴性；
  - 区分客户端策略拦截（`client-blocked`）、OpenSSL 3.5 在密钥交换验签阶段触发的 `invalid digest`（实为服务端放行 `accepted(legacy-sig)`）与真正握手拒绝（`New, (NONE)`）；
  - 新增第 5 项 `WEAK_CBC` 探测与 `--json` 结构化输出。
- 新增 `skills/nginx-vuln-upgrade/scripts/tls_harden.py`（核心审计、括号级重写、`--skip` SHA-256 校验证明与缓存区避让逻辑已通过全部单元测试 `unit-tested`；等效门禁编排已在阿里云与华为云 11 台边缘主机 77 个配置文件实跑零差异通过 `verified-on-real-run`）：
  - `audit` 子命令识别 `TLSv1/1.1`、仅 `TLSv1.2`、弱 CBC/缺省套件、`ssl_early_data`（用于 `CVE-2026-132779` 等新漏洞暴露面排查）、`@SECLEVEL=0`/`ssl_conf_command` 兼容性例外、`ssl_session_cache` 既有大小与 `server_tokens off` 缺失；
  - `harden` 子命令逐 SSL `server {}` 块收敛 `TLSv1.2 TLSv1.3` + AEAD 套件 + `ssl_prefer_server_ciphers off;`，支持 `--dry-run`、一次性备份、`--skip` 保护与共享内存 zone 冲突自动避让。
- 新增 **pitfalls P11–P15**（[pitfalls.md](skills/nginx-vuln-upgrade/references/pitfalls.md)）与双云 42 主机全量巡检实战案例 [2026-12-08-nginx-fleet-audit-tls-hardening.md](case-studies/2026-12-08-nginx-fleet-audit-tls-hardening.md)（`verified-on-real-run`），涵盖：OpenResty 转换容器 `-p/-c` 前缀坑、`shared:SSL` 冲突、`Java/1.8.0_172` 外部税务回调与 `@SECLEVEL=0` 保护、以及确认后安全清理已停旧容器与遗留 `/usr/local/nginx` 目录流程。
- 新增单元测试 [tests/test_nginx_tls_tools.py](tests/test_nginx_tls_tools.py)（覆盖 `tls_scan.py` 与 `tls_harden.py` 全部核心分支）。

## [0.2.0] - 2026-12-08

新增 GitLab CE 跨大版本升级技能、Jenkins 升级后运维排障实战与宿主机全站 Nginx TLS 加固案例。

### Added

- 技能 **gitlab-ce-upgrade**：把 Docker 化老版本 GitLab CE（14.x～18.x）安全、零丢数地逐跳升级至最新稳定版 `19.6.2-ce.0`（同步完成 PostgreSQL `14 → 16 → 17 → 18`、Ubuntu 24.04 / OpenSSL 3.5.9 / 内置 NGINX 1.31.9 / Ruby 3.3.14 全栈更新）（核心升级路径、三层备份、BBM 修复与全量验收已通过 262 仓库真实生产 `verified-on-real-run`；参数化独立封装脚本 `survey-gitlab.sh`、`hop-upgrade.sh`、`prefetch-images.sh`、`verify-gitlab.sh` 尚待后续跨主机独立复跑，标记为 `untested-as-standalone`；路径规划脚本 `plan_upgrade_path.py` 已通过全部单元测试）：
  - 并行镜像预拉 + 三层备份（`backup-etc`、`gitlab-backup create`、停服跨盘冷备）+ 起点历史卡死 BBM / 孤儿外键预先清零；
  - `Boot-Complete` 双稳态门禁（防止 Docker `healthy` 早于入口 `pg-upgrade` 完成引发抢跑）与 `BatchedMigrationRunner#finalize` 超时保护；
  - 历史日期分区 `detached_partitions` 重挂、微秒游标截断导致 `web_hook_logs_daily` 分片键约束阻断的回填修复；
  - `docker-compose.yml` 集中化模板（去 `version:` 与 `privileged: true`、增 `stop_grace_period: 5m` 与 `shm_size: '256m'`、配齐 `real_ip_*`）；
  - 宿主机同批外层 Nginx 全部活跃站点统一收敛至 `TLSv1.2 TLSv1.3` + AEAD 套件 + 自包含 WebSocket `$*_connection_upgrade` 映射防冲突，以及终验收后私仓与本机旧镜像收敛方案。
- GitLab 实战案例 1 篇（脱敏）：[2026-12-08-gitlab-ce-17.6-to-19.6.md](case-studies/2026-12-08-gitlab-ce-17.6-to-19.6.md)（`verified-on-real-run`，含 19 个外层 Nginx 站点逐一基线核对通过）。
- GitLab 停靠路径规划单元测试：[tests/test_gitlab_upgrade_path.py](tests/test_gitlab_upgrade_path.py)（6 项单元测试全部通过）。
- 记录 H5 发布上传 OBS 时整批失败的诊断与共享持久凭据修复。已用实际发布账号验证两个目标前缀的写入、对象查询和探针清理，以及 obsutil 默认配置读取（verified-on-real-run）。
- 补充 Jenkins 宿主机根分区满盘案例。停止残留测试进程后，文件系统从 100% 降至 38%（verified-on-real-run）。勘察脚本增加根分区可用空间与已删除大文件检查。
- 记录迁移后 PHP 发布的 SSH 主机密钥补齐和生产重跑。SSH、代码同步和两节点镜像已用真实执行核对（verified-on-real-run），重跑在 JMeter 测试计划读取处失败。
- 记录恢复原业务测试计划并通过 Jenkins Credentials 动态获取登录令牌。实际发布 agent 将原有 16 个启用接口各跑 10 次，业务结果 150/160（verified-on-real-run）。
- 记录 Jenkins 发布日志中重复的 SSH 登录横幅、只读排查方法和启用任务的影响范围。真实构建日志已核对（verified-on-real-run），服务端生效配置及处理方案尚待现场验证（untested）。

## [0.1.0] - 2026-11-19

首个版本。内容来自 2026-11 阿里云 + 华为云两套生产环境的真实升级（开发环境 Jenkins 2.346.1、生产环境 Jenkins 2.275 均升级到 2.580.2 LTS；两个云十几台主机的 nginx 高危漏洞批量升级与私仓/前端镜像链路改造）。

### Added

- 技能 **jenkins-lts-upgrade**：把老 Jenkins（2.2xx/2.3xx/2.4xx，war/Tomcat/rpm，Java 8/11）升级或迁移到当前 LTS（2.580.x，Java 21/25）：
  - 只把控制器放进 Docker Compose，构建留在宿主机 agent，业务构建环境尽量不变；
  - 数据副本演练 → 一次性切换 → 回滚预案；
  - 勘察/批量触发/结果收集/全局 JDK 落盘复核脚本控制台片段；
  - 以真实构建为证据的逐任务验收方法。
- 技能 **nginx-vuln-upgrade**：nginx 高危漏洞的批量升级（2026-11-18 10 CVE，修复版本 1.30.7 stable / 1.31.9 mainline）：
  - fleet 勘察与基线门禁（两轮一致才作基线）、试运行容器逐项对比、切换自动回滚；
  - compose 容器、rpm、源码编译平滑替换、OpenResty 网关过渡、Harbor 私仓入口（uid 10000 + cap_drop 坑）各形态的处理；
  - TLS 1.2/1.3 收紧与验证矩阵（含 openssl 1.0.2 误判坑）；
  - 内嵌 nginx 的前端镜像升级链路：换底重建 → 推私仓/云仓 → kubectl 滚动 → Jenkins 任务 FROM 批量替换。
- 实战案例 4 篇（全部脱敏）：[case-studies/](case-studies/README.md)。
- 仓库自检 `tools/check_repo.py`（技能结构、版本一致性、敏感信息扫描）与 CI（bash -n、ShellCheck、py_compile、单测、gitleaks、Claude 插件清单校验）。

[0.3.0]: https://github.com/seaworld008/jenkins-lighthouse/releases/tag/v0.3.0
[0.2.0]: https://github.com/seaworld008/jenkins-lighthouse/releases/tag/v0.2.0
[0.1.0]: https://github.com/seaworld008/jenkins-lighthouse/releases/tag/v0.1.0
