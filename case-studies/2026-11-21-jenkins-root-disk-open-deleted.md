---
date: 2026-11-21
cloud: huawei
profile: 容器化 Jenkins 控制器与宿主机发布 Agent，系统盘和数据盘分开
source_version: Jenkins 2.275
target_version: Jenkins 2.580.2 LTS
result: success
skill_version: 0.1.0
operator: agent+human
---

# Jenkins 宿主机根分区被残留测试进程占满

## 1. 主机与授权

云监控报告生产 Jenkins 宿主机根分区达到 100%。用户授权通过已配置的 SSH 账号检查及修复。Jenkins 控制器容器的数据目录位于独立数据盘。

## 2. 检查和修复

| 检查或操作 | 结果 |
|---|---|
| 根分区与数据盘取样 | 根分区使用率 100%，可用空间为零，数据盘使用率 61% |
| 检查已删除的打开文件 | 两个残留 JMeter Java 进程仍持有 `/tmp` 下已删除的结果文件，实际分配约 118 GiB |
| 停止残留进程 | 先核对两个进程的运行身份、测试命令特征及文件 inode，再停止这两个进程 |
| 修复后复核 | 根分区使用率 38%，可用 119 GiB，数据盘使用率 61% |
| Jenkins 复核 | 控制器 healthy，登录页返回 HTTP 200，发布 Agent 服务处于 running |

## 3. 原因和沉淀

升级后的模拟验证中，独立模拟线程的循环配置错误。两次验证超时后，外层启动器退出，Java 子进程继续写入。清理临时结果时文件名被删除，之后的写入仍持续占用根分区。正式发布的工作目录和控制器数据目录在独立数据盘。

状态为 promoted → [C5. 已删除的测试结果文件由残留 Java 进程持续写入](../skills/jenkins-lts-upgrade/references/pitfalls.md#c5-已删除的测试结果文件由残留-java-进程持续写入)。
