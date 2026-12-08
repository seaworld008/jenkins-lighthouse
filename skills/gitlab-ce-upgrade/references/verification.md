# GitLab CE 升级全量验收矩阵

以下每项均通过，才允许删除本地起点旧镜像或私仓历史版本标签。

| 类别 | 检查项 | 执行命令 / 方法 | 通过标准 |
|---|---|---|---|
| **服务运行态** | 容器与健康状态 | `docker inspect gitlab_web_1` | `Status=running`、`Health=healthy`、`RestartCount=0`、`privileged` 已按要求关闭 |
| | 全部进程 | `docker exec gitlab_web_1 gitlab-ctl status` | 全部运行服务处于 `run:`，0 个 `down:`（含禁用掉无用服务后） |
| **数据库** | PG 主版本 | `SELECT version();` | 达到预期目标版本（如 `PostgreSQL 18.7`） |
| | Schema 迁移 | `gitlab-rake db:migrate:status` | 0 个 `down` 行 |
| | 后台迁移 | `SELECT count(*) FROM batched_background_migrations WHERE status NOT IN (3, 6);` | `0` |
| | 分片约束无违例 | 检查 `web_hook_logs_daily` 等新约束 | 违例行 `0`，`pg_constraint` 无新增意外 `NOT VALID` |
| **数据与加密** | 加密字段自检 | `gitlab-rake gitlab:doctor:secrets` | `Total: 0 row(s) affected`（全部 secrets 可被解密） |
| | 仓库引擎 | `gitlab-rake gitlab:gitaly:check` | `OK` |
| | 样本哈希仓库 | `git --git-dir=/var/opt/gitlab/git-data/repositories/@hashed/... rev-list --all --count` | 正常返回提交数 |
| | 资产对账 | 查 `projects`、`namespaces`、`users`、`p_ci_builds`、`p_ci_job_artifacts`、`uploads`、`web_hooks`、`keys` | 与升级前基线完全一致（或仅含版本内建增加，例如官方 OAuth 客户端，0 减少） |
| **网络与集成** | 登录页 HTTPS | `curl -skI https://gitlab.example.com/users/sign_in` | `HTTP/1.1 200 OK` |
| | 外层全站 TLS 基线 | 全域名 `--tlsv1.2 --tls-max 1.2`、`--tlsv1.3`、`--tls-max 1.1` | 1.2/1.3 与变更前基线一致，TLS ≤ 1.1 100% 拒绝（非 0 退出码），无遗留 `TLSv1`/`TLSv1.1` 配置 |
| | SSH 主机密钥 | `ssh-keyscan -p 2222 127.0.0.1` 对比下游 Jenkins `known_hosts` | Ed25519 / ECDSA / RSA 公钥指纹与升级前完全一致 |
| | 夜间备份兼容 | 跑原 cron 备份检查命令 + `gitlab-ctl backup-etc` | 只读检查通过，升级后新 `.tar` 配置备份已生成 |
| **镜像与空间** | 磁盘空间 | `df -h / /data` | 根分区与数据盘均留足安全空间（建议 ≥ 15 GB） |
| | 镜像收敛（如约定） | 本机 `docker images` + 私仓 API / `skopeo` | 仅保留目标 `19.6.2-ce.0`（或明确留存列表） |
