---
date: 2026-12-08
cloud: huawei+aliyun
profile: "全量双云边缘 nginx/OpenResty TLS 收敛与历史残留清理（含外部兼容回调校验）"
source_version: "nginx 1.30.7 / 1.31.9 / openresty 1.31.9.1 (含遗留 TLSv1/1.1 与弱 CBC 配置)"
target_version: "TLSv1.2 TLSv1.3 + AEAD 套件基线"
result: success
duration_hours: 1.5
skill_version: 0.3.0
operator: agent+human
---

# 双云 42 主机 NGINX 全量巡检、11 节点门禁 TLS 加固与残留清理

## 0. 背景与 CVE 暴露面评估

距 2026-11-19 全量漏洞升级近三周后，再次对两大云全部主机（阿里云 15 台 Linux、华为云去重后 27 台 Linux；另有 4 台 Windows 跳过，3 台超时与 2 台鉴权失败主机未改动）开展全量 NGINX / OpenResty 复检，同步核查新披露漏洞及配置合规度：

1. **上游版本与 `CVE-2026-132779` 排查**：
   - 双云活跃边缘代理已全部处于已修 11-18 10 CVE 的 `nginx 1.30.7`、`nginx 1.31.9` 或 `openresty 1.31.9.1`。
   - 针对后续安全公告 `CVE-2026-132779`（`Excessive CPU usage in TLS 1.3 with ssl_early_data`，在 `nginx 1.30.8` / `1.31.10` 修复），全网 19 处边缘配置目录搜索 `ssl_early_data` **全部 0 命中**，无实际漏洞暴露，按变更最小原则未做无意义停服换镜像。
2. **核心隐患在 TLS 协议与密码套件配置**：
   - 部分前期未统一收敛的站点仍配置 `TLSv1 TLSv1.1 TLSv1.2`（在 Debian Trixie/OpenSSL 3.5 容器下，底层虽默认拦截 TLS 1.0/1.1，却把 TLS 1.3 一并阻塞）、部分站点仅写 `TLSv1.2`、且多达 11 台边缘主机仍在允许弱 CBC / 静态 RSA 套件（如 `:AES:HIGH:`、`HIGH:!aNULL:!MD5` 或缺省配置）。

---

## 1. 全量分级分流与刻意兼容保留

| 类别 | 处理策略 | 说明 |
|---|---|---|
| 11 台隐患边缘主机（77 个配置文件） | 本轮门禁改造 | 阿里云 edge-01/edge-05/edge-11/edge-13 + 华为云 gateway-06/ops-08/elb-20/elb-22/biz-23/app-29/cb-30 |
| 已有合规边缘主机（8 处） | 只读验证保留 | 含源码已配全局 AEAD 的节点、已完成改造的 GitLab 宿主机、Harbor 入口、内部 80 节点（其中网关 gateway-14 已限 1.2/1.3 但缺省 cipher，实测仍放 `AES256-SHA`，登记待确认） |
| 两个刻意兼容例外站点 | `--skip` 跳过 + SHA-256 不变 + 业务日志验证 | ① 测试网关兼容站显式启用 `@SECLEVEL=0` 与 `MinProtocol TLSv1`；② 生产税务回调入口 `taxcallback.example.com` 经历史 access log 核实外部调用端为 `Java/1.8.0_172`，必须保留 RSA-CBC 兜底 |
| 第三方安全产品 / 内嵌应用镜像 | 只读盘点上报 | WAF 内置 `Tengine 2.3.3` / `nginx 1.18.0`、内网旧 Harbor `nginx 1.22.0`、K8s Ingress 插件 `nginx 1.27.1`，以及内网部分仍含 `nginx 1.30.6` 的后端应用容器（近期已换底的新前端 Pod 实测均为 `nginx 1.30.7`） |

---

## 2. 门禁 TLS 收紧与五项握手验证

使用统一自动化编排（逻辑现已沉淀为 `tls_harden.py` 与升级版 `tls_scan.py`）：

1. **灰度先行 + 一次性备份**：每台变更前把原主配置与完整站点目录保存至 `/root/nginx-tls-backup-20261208/`，先跑 `ali` 侧 `edge-05` 单台灰度，通过后再推进同云及另一云主机。
2. **两轮基线门禁**：从具有现代 OpenSSL（3.0.13 / 3.5.8）的跳板节点按 `(协议, 端口, server_name)` 对 `/` 与不存在路径连测两轮，342 项中 340 项两轮一致进入门禁，**全部 11 台变更后基线差异 = 0**，且未发现 `Server` 响应头泄漏版本号。
3. **现代 OpenSSL 五项握手测试（覆盖 82 个 HTTPS 目标，0 失败）**：
   - 测 TLS 1.0 / 1.1 与 `WEAK_CBC` 时注入 `OPENSSL_CONF=/dev/null` 与 `@SECLEVEL=0`，避开 OpenSSL 3.x 客户端默认策略拦截假阴性；
   - 全部 82 个加固后 HTTPS 目标均达到：**TLS 1.0 拒绝、TLS 1.1 拒绝、TLS 1.2 成功（AEAD）、TLS 1.3 成功、WEAK_CBC 拒绝**。
4. **生产业务回调复查**：变更完成后在 CCE 控制机排查支付中心 `paycenter-server` 双副本最近 2 小时日志，**0 条 ERROR/WARN、0 条非税回调失败**；同时 `taxcallback.example.com` 对应网关 error log 保持 `0` 字节且 SHA-256 完全一致。

---

## 3. 踩坑总结与技能沉淀

本次新踩出并验证的 5 个通用坑已全部提升至 `skills/nginx-vuln-upgrade/references/pitfalls.md`（**P11–P15**）：

1. **P11（OpenSSL 3.x 验证误判）**：无 `OPENSSL_CONF=/dev/null` 会在客户端直接报 `no protocols available` 掩盖服务端风险；若在 TLS 1.0/1.1 阶段遇到 `tls_process_key_exchange:invalid digest`，实为服务端已经放行了旧协议（`accepted(legacy-sig)`）。
2. **P12（OpenResty 转换容器 `-p/-c` 缺失）**：直接跑 `nginx -t` 会报 `/etc/nginx/logs/error.log` 不存在，必须复用 `/proc/1/cmdline` 中 master 进程的前缀与配置参数；EL7 + Docker 19.03 可回退 `docker kill -s HUP`。
3. **P13（共享缓存区大小冲突）**：主配置 `http {}` 加 `ssl_session_cache shared:SSL:10m` 会与 vhost 已有的 `20m/50m/100m` 冲突，必须先跨文件扫描避让。
4. **P14（外部 `Java/1.8.0_172` 回调与 `@SECLEVEL=0` 例外保护）**：改前核查历史 `User-Agent` 与 `@SECLEVEL` 指令，`--skip` 保护并验证 SHA-256，改后核对业务 Pod 日志。
5. **P15（OS 拦截旧协议却关死 TLS 1.3 与遗漏弱 CBC）**：只依靠运行库禁 1.0/1.1 或只加协议不限套件仍会导致 TLS 1.3 不可用或 TLS 1.2 接受静态 RSA `AES256-SHA`。

---

## 4. 确认后历史残留清理

在确认加固稳定且不影响业务回滚需要后，对经确认无活跃引用及进程依赖的 6 台主机历史残留执行清理：

- 3 台主机清理已停 `openresty-old-v1.7.7.2`（原旧版遗留容器）及多年来始终处于退出状态的 `openresty` 容器与对应旧镜像（`openresty-dev`、`openresty 1.7.7.2` 镜像），单台释放约 427 MB–831 MB；
- 1 台早先已切换到 RPM `nginx 1.30.7` 的主机，归档 `/usr/local/nginx/{conf,sbin}`（保留约 7.2 MB 压缩包）后移除 203 MB 遗留源码目录 `nginx 1.16.1`；
- 2 台源码编译主机清理不再引用的历史 `conf/example/*.conf`（消除静态扫出的旧 `TLSv1` 示例噪音）。
- 全部 6 台清理后立即重跑 `nginx -t`（带正确 `-p/-c`）及服务状态检查，全部正常；3 台连接超时主机跳过未动。
