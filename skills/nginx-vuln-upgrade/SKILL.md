---
name: nginx-vuln-upgrade
description: Upgrade nginx across a mixed fleet (Docker Compose, docker run, rpm, source-compiled, OpenResty, Harbor proxy, K8s frontend base images) to patched releases, audit CVE exposure (including ssl_early_data triage), and perform baseline-gated TLS 1.2/1.3 & AEAD cipher hardening with 5-check OpenSSL 3.x verification, exception preservation, and post-upgrade legacy cleanup.
---

# nginx 漏洞批量升级与全站 TLS 加固

把混合形态的 nginx（容器 / rpm / 源码 / OpenResty / 私仓入口 / K8s 底镜像）安全地升到修复版本并收敛全站 TLS 与密码套件：**每一步有门禁、可自动回滚、以真实流量与现代 OpenSSL 五项握手验证**。本技能沉淀自两次覆盖双云全量主机的真实实践（2026-11-19 漏洞批量升级与 2026-12-08 全量复检、TLS 收敛及残留清理），见 `../../case-studies/`。

## 原则

1. **变更有门禁、可自动回滚。** 切换或改 TLS 前先跑 `nginx -t`、起试运行容器对比、探测两轮基线；任何基线变化自动还原，不允许"看起来正常"就切。
2. **试运行容器与现网逐项对比后再切。** 同挂载、同网络起临时实例，逐 (协议, 端口, server_name, 路径) 对比状态码、跳转地址、正文 md5，全一致才动现网。
3. **版本切换与 TLS 修改分开做。** 各自有独立门禁与回滚，一次只变更一个维度。
4. **探测基线 = 两轮一致。** 对 `/` 与不存在路径各探测两轮，取两轮一致的结果作为基线；一轮噪声不进门禁。
5. **以真实流量与真实握手验证。** 除 HTTPS 五项握手（1.0/1.1/1.2/1.3 + 弱 CBC）与 `Server` 头检查外，容器场景核对 `docker exec nginx -v`，私仓场景真实 `docker pull` + 全流程。
6. **影响业务的事问人。** 移除 Lua WAF、改动刻意放行旧客户端或 `Java/1.8.0_172` 回调的 TLS 例外、OpenResty 过渡升级、内嵌底镜像重建、删除旧容器/镜像，先向用户确认再执行。
7. **不碰凭据。** 不代输密码、不在输出中打印 token/凭据；SSH 凭据只进内存不落盘。

## 流程

按阶段推进，每个阶段的详细检查清单在 `references/playbook.md`。

| 阶段 | 做什么 | 产出 |
|---|---|---|
| 1 勘察（只读） | `nginx -T` + `tls_harden.py audit` 解析配置；核查 CVE 暴露前提（如 `ssl_early_data`）、`/proc/1/cmdline` 的 `-p/-c`、共享缓存 zone 与兼容性例外 | 实例清单、CVE 暴露评估、TLS 隐患表 |
| 2 基线探测 | 每 server 两轮探测 `/` 与不存在路径，输出状态码 + 跳转地址 + 正文 md5 | 两轮一致的基线表 |
| 3 目标镜像准备 | 官方镜像按 digest 拉取（内容校验）、推私仓、image ID 核对 | 私仓镜像 + digest 记录 |
| 4 试运行对比 | 同挂载同网络起临时容器，逐项对比基线 | 对比记录，0 差异才继续 |
| 5 门禁切换 | compose 改镜像 `up -d --no-deps`；docker run 先 rename 旧容器；rpm `dnf upgrade`；源码 USR2/WINCH/QUIT | 切换日志 + 自动回滚兜底 |
| 6 TLS/套件收紧 | `tls_harden.py harden` 统一收敛 `TLSv1.2 TLSv1.3` + AEAD 套件 + `server_tokens off`，`--skip` 保留已确认例外并核对 SHA-256，单独 reload | TLS 变更 diff、0 差异记录 |
| 7 验证 | 探测对比 + `tls_scan.py` 五项握手（含 `OPENSSL_CONF=/dev/null` 与 `WEAK_CBC`）+ 真实业务/Pod 日志检查 | 验证矩阵，差异 0 |
| 8 回滚演练 | `references/rollback.md` 核对一次性备份可用与恢复命令 | 回滚确认记录 |
| 9 收尾与清理 | 批量归档、确认后清理停止的 `-old-` 容器/旧镜像/无引用 `/usr/local/nginx` 与 `example/` 样例并重跑 `-t`、写案例报告 | 案例报告、清理复核记录、遗留确认项 |

## 关键做法

- **批量执行**用 `scripts/fleet_exec.py`：inventory 从 JSON 读，每台输出落盘 `outdir/<host>.<tag>.txt`（首行带 rc），失败自动停，先灰度单台再批量。
- **TLS 审计与无冲突收敛**用 `scripts/tls_harden.py`：括号跟踪逐 SSL `server {}` 块重写（支持单文件多端口双块、安全去注释），自动识别已声明 `ssl_session_cache shared:...` 避免主配置追加冲突，`--skip` 保护并校验 SHA-256。
- **正确做五项握手验证**用 `scripts/tls_scan.py`：测试 TLS 1.0/1.1 与 `WEAK_CBC` 时注入 `OPENSSL_CONF=/dev/null` 与 `@SECLEVEL=0`，区分客户端策略拦截（`client-blocked`）、OpenSSL 3.5 `invalid digest`（实为服务端放行 `accepted(legacy-sig)`）与真正拒绝（`New, (NONE)`）。
- **OpenResty 转换容器管理**：必须沿用 `/proc/1/cmdline` 中的 `-p <prefix> -c <conf>` 跑 `-t` / `-s reload`；CentOS 7 + Docker 19.03 若 `-s reload` 受旧 seccomp 限制可回退 `docker kill -s HUP <container>`。
- **门禁口径**：只对 2xx 比较正文；3xx 只比状态码 + 跳转地址（不同 nginx 版本默认重定向页正文长度差 1 字节属预期）。
- **OpenResty 分流 / 私仓 / 内嵌业务镜像**：无实际 Lua 的转纯 nginx；有 Lua 路由/JWT/限流的跟 OpenResty 修复版；Harbor proxy 注意 uid 10000；内嵌底镜像走 `references/image-chain.md`。

## 参考

- `references/playbook.md`：分阶段详细检查清单
- `references/pitfalls.md`：现象 → 原因 → 处理（P1–P15 来自真实双云排查）
- `references/verification.md`：验证矩阵、五项握手与证据口径
- `references/rollback.md`：各形态回滚方法
- `references/image-chain.md`：内嵌 nginx 业务镜像升级链路
- `scripts/tls_harden.py`：TLS/CVE 配置只读审计与无冲突加固工具（`audit` / `harden`）
- `scripts/tls_scan.py`：TLS 1.0/1.1/1.2/1.3 与弱 CBC 五项握手扫描
- `scripts/fleet_exec.py`：批量执行器（inventory 见 `scripts/inventory.example.json`，依赖 paramiko）
- `scripts/trial_swap.sh`：试运行对比 + 门禁切换 + 自动回滚模板

## 结束时

写一份脱敏的案例报告（格式参照 `../../case-studies/` 既有报告的前置元数据 + 编号章节），把新坑补进 `references/pitfalls.md`，更新 `CHANGELOG.md`。
