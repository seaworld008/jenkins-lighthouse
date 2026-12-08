# GitLab CE 与外层 Nginx 回滚方案

> **铁律：** 未完成“三层备份”（在线配置/密钥 tar + 在线全量备份 + 停服跨盘冷备）前，禁止启动任何镜像升级。回滚动作在真实改变现网前应先在非核心时段预演或逐行核对备份完整性。

---

## 场景 A：仅在终点版本执行 PostgreSQL 17 → 18 失败时的快速就地回退

如果 `19.6.2-ce.0` 在 `pg-upgrade -V 18` 阶段失败（尚未提交业务写入）：

```bash
# 查看升级日志定位原因后，回退 PG 数据目录至升级前（PG 17）
docker exec gitlab_web_1 tail -n 80 /var/log/gitlab/postgresql/current
docker exec gitlab_web_1 gitlab-ctl revert-pg-upgrade
docker exec gitlab_web_1 gitlab-ctl restart
docker exec gitlab_web_1 gitlab-psql -tAc "SHOW server_version;" -d gitlabhq_production
```

确认数据库回到 `17.x`、服务正常且先排查根本原因，不要在未查清前反复重试升级。

---

## 场景 B：跨版本升级中途失败或终验收不通过 — 从跨盘冷备全量回退到起点版本

假设冷备目录位于 `/root/gitlab-pre-upgrade-<起点版本>-<日期>/`，起点版本为 `<OLD_TAG>`（使用 `assets/rollback.sh.tmpl`）：

1. **停服当前容器**
   ```bash
   cd /data/docker/gitlab && docker compose stop
   ```
2. **保留当前现场（避免盲删导致不可诊断）**
   ```bash
   mv /data/docker/gitlab/config "/data/docker/gitlab/config.failed-$(date +%s)"
   mv /data/docker/gitlab/data "/data/docker/gitlab/data.failed-$(date +%s)"
   ```
3. **确保起点版本镜像存在**
   - 若升级途中尚未清理起点镜像，直接使用本地镜像；
   - 若已在尾声清理或需要重拉，先确保从私仓/归档重新拉回 `<OLD_TAG>` 再启动，绝不要用高版本镜像挂载老版本 PG 数据目录。
4. **恢复冷备目录与 Compose 文件**
   ```bash
   rsync -a /root/gitlab-pre-upgrade-<起点版本>-<日期>/config/ /data/docker/gitlab/config/
   rsync -a /root/gitlab-pre-upgrade-<起点版本>-<日期>/data/ /data/docker/gitlab/data/
   # 如原 backups 目录仍需保留：可从 *.failed-* 移回或按原路径保留
   cp -a /root/gitlab-pre-upgrade-<起点版本>-<日期>/docker-compose.yml /data/docker/gitlab/docker-compose.yml
   ```
5. **启动并验证回滚结果**
   ```bash
   cd /data/docker/gitlab && docker compose up -d
   # 等待 Boot-Complete 后验证 PG 版本回到原版本、gitlab-ctl status 全 run、repositories 完整
   ```

---

## 场景 C：外层宿主机 Nginx TLS / WebSocket 加固回滚

外层 Nginx 变更不涉及 GitLab 内部数据，回滚仅需数秒：

```bash
BK="/root/nginx-confd-backup-YYYYMMDD"
cp -a "$BK/nginx.conf" /etc/nginx/nginx.conf
cp -a "$BK/conf.d/"*.conf /etc/nginx/conf.d/
docker exec nginx nginx -t && docker exec nginx nginx -s reload
```

然后重跑 TLS 与 HTTPS 状态对比确认恢复基线。
