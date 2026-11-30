# 部署与定时

用户已将08:00定时调用和晨报交付交给另一 AI。本文的 cron、Actions 是可选部署参考；维护此工具不会自动启用它们。执行端日常接入以 [INTEGRATION.md](INTEGRATION.md) 为准。

## 已有 Linux 环境

Python3.11+。从仓库根目录运行 `python3 -m fincollect collect --out .data/latest` 即可，不要求安装依赖。把整个目录交给下游审查后，可用其现成定时器执行；数据库需位于持久磁盘。

若服务器时区是 UTC，以下 cron 对应日本时间每天08:00。将 `/opt/financial-intelligence-collector` 改成真实安装位置，并先创建可写的 `.data` 目录：

```cron
0 23 * * * cd /opt/financial-intelligence-collector && python3 -m fincollect collect --out .data/latest >> .data/cron.log 2>&1
```

任务完成后由下游分析者读取 JSONL；若希望08:00前拿到分析报告，需要另把采集安排到更早时段。日志需轮转，SQLite需备份。使用 `python3 -m fincollect backup --out /persistent/backups/unique-name.sqlite3` 创建经过校验的快照；不要直接复制正在写入的数据库文件。

## Docker

```bash
docker build -t financial-intelligence-collector .
docker volume create financial-intelligence-data
docker run --rm -v financial-intelligence-data:/data financial-intelligence-collector
```

容器以 UID10001 运行。若用宿主机目录替代 named volume，要让该用户可以写入挂载目录。Dockerfile 已提供，是否在你的运行环境可用应在部署时测试。

## GitHub Actions

仓库默认分支为 main。上传后 `Tests` 工作流在 Linux/Windows、Python3.11/3.13运行离线测试。

当前仓库：[financial-intelligence-collector](https://github.com/yanhongyu98-png/financial-intelligence-collector)。2026-11-30已完成四个环境组合测试、首次云端采集及跨运行数据库恢复；详见[实测记录](VALIDATION.md)。定时开关尚未启用，中文分析和推送需由下游接入。

首次联网试跑：Actions → Collect public research → Run workflow。查看 Summary，下载 `research-discovery`（JSON/JSONL/Markdown）及 `collector-state`（SQLite）。

确认结果后，在 Settings → Secrets and variables → Actions → Variables 新建 `ENABLE_SCHEDULE=true`，开启每日23:00 UTC（日本08:00）的计划采集。无需提供 API key。暂不启用时只会执行你手动触发的采集。

工作流尝试恢复最近 main 分支的有效 `collector-state` artifact，采集结束保存新快照。恢复失败会停止，避免悄悄重新建立基线；根本没有快照时明确警告并建立首次基线。状态快照保留90天、报告30天，仓库/组织策略可能缩短期限。

这是便于试跑的状态保存方式，不是永久数据库：artifact会过期或被删除，停跑超过保留期后可能重新建立基线。长期机构准确率必须由下游保存独立 research.sqlite3 并备份。此工作流不上传研究台账。

GitHub Actions 的计划任务可能延迟，甚至在高负载时被丢弃；公开仓库长期无活动还可能自动停用计划工作流。精确到点的生产晨报应使用可靠的云定时器及持久存储，而不是承诺 GitHub 准点送达。

官方参考：[计划任务限制](https://docs.github.com/en/actions/how-tos/troubleshoot-workflows)、[artifact下载与保留](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts)、[公开仓库自动停用](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows)。

## 迁移旧版

已有的预测台账可以先备份，再作为 `python3 -m fincollect.ledger --db /path/to/research.sqlite3 ...` 的数据库。新采集器数据库另建，不覆盖旧台账。本仓库不修改已有本机 Codex 日程；是否切换由用户/下游在验证完成后决定。
