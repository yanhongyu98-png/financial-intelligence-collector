# 给执行端 AI 的调用协议

Python 3.11+，运行时无第三方依赖、无模型 API key。代码维护者负责工具；调用时间、中文分析、晨报交付由用户指定的执行端负责。工具不会自行设置定时器或发送消息。

**用户阅读偏好见 [REPORT_STYLE.md](REPORT_STYLE.md)：先给对具体对象偏利好/偏利空的判断，再解释传导、受益/受损行业与改判条件；每条只用简短的机构来源链接，正文不附运行日志或来源清单。** 分析输入使用完整 JSON/JSONL；`report.md` 与可离线打开的 `report.html` 是最多20条的简洁速览，不能拿其展示条数当作采集总数。衍生分析由下游 AI 在核对原文后完成，采集器本身不会自动给出投资结论。

公开发言/社交来源及价格预测台账新增接口见 [MARKET_LEDGER.md](MARKET_LEDGER.md)。公开帖的 `brief_candidate` 只是检索提示，`brief_review_required=true` 表示仍需读原文；不能直接写成晨报结论。研究台账新增 `assets`、`fetch-prices`、`price-csv`、`prices`、`assess-due`、`forecast-stats`、`adjusted` 等命令，数据与采集数据库分开持久保存。`fetch-prices` 无密钥时获取黄金现货快照和 ECB 汇率参考值；执行端可选设置 `FRED_API_KEY` 和 `ALPHAVANTAGE_API_KEY` 补指数及股票日线。看输出中的 `source_date` 与 `uncovered_assets`；缺价时应写明缺口。

发言重点可用 `brief-queue --after CURSOR --limit 100` 获取带入选理由和复核状态的增量候选，再读取原文，用 `brief-review` 追加 `approved` 或 `rejected` 及理由；命令示例见[市场台账说明](MARKET_LEDGER.md#重点候选原文复核)。此复核不自动生成预测，也不改变原始 `events` 事件游标。

## 路径与返回码

在仓库根目录执行，或显式提供配置和数据库绝对路径。全局参数 `--config`、`--db` 放在子命令前；Windows 的 `python3` 可替换为 `python`。

```bash
python3 -m fincollect --config config/sources.json --db .data/collector.sqlite3 collect --out .data/latest
```

固定保存数据库及下游事件游标；代码更新不能清空它们。`collect` 默认输出路径带唯一 run_id；使用 `--out .data/latest` 会替换该目录内的上次报告。若需留档，使用默认目录或每次指定不同目录。

| 命令 | 标准输出 | 返回码 |
|---|---|---|
| `sources` | 来源配置 JSON | 0 成功；1 本地错误 |
| `collect` | 本次状态、覆盖、计数、输出目录 JSON | 0 完整成功；2 部分成功；3 全部来源失败；1 本地错误 |
| `collect --retry-failed` | 本次重试的状态 JSON，或 `nothing_to_retry` | 同 collect；无需重试为 0 |
| `health` | 所有启用来源的状态及事件上限 JSON | 0 健康；2 降级；1 本地错误 |
| `audit --research-db FILE` | 只读核对指定的采集库与研究库，输出紧凑 JSON | 0 两库可读；1 缺失/损坏/本地错误 |
| `status` | 最近一次保存的采集运行 JSON | 0 查询成功；1 无运行/本地错误 |
| `events` | 每行一条事件 JSON；可能为空 | 0 成功；1 本地错误 |
| `export --out DIR` | 输出目录路径 | 0 成功；1 无运行/本地错误 |
| `backup` / `restore` | 来源、目标、大小及完整性结果 JSON | 0 成功；1 失败 |

参数语法错误由 argparse 返回 2 并写 stderr；不要只凭数字区分“部分成功”和命令拼错，还要读取有效 JSON 的 `status`。本地错误写 stderr，不能假定一定有 JSON 输出。输出使用 UTF-8。未知新增 JSON 字段可忽略，`schema_version` 用于识别报告、健康输出格式。

## 采集与来源诊断

正常调用 `collect`，保存标准输出、stderr、返回码和报告。返回 2 时可以使用已保存的成功结果，但向分析者传递 `sources` 中的失败与覆盖说明；返回 1 或 3 时保留故障记录。即使返回 1，先前提交的发现仍可能在事件表中，不应删除数据库重跑。

```bash
python3 -m fincollect health --stale-hours 36
python3 -m fincollect collect --retry-failed --out .data/retry
```

`health` 不联网，并执行数据库 quick_check。`check_overdue` 表示上次成功检查已超过指定小时数，与文章发布日期无关；`last_attempt_failed`、`baseline_required`、`never_checked` 等会逐源列明。`stored_items` 是本数据库保留的历史条目数，不是今天发现数。配置变化后 `baseline_required` 会提示先做完整采集。

核对长期记录时用 `python3 -m fincollect --db /persistent/collector.sqlite3 audit --research-db /persistent/research.sqlite3`。两个路径都须指向已有库；此命令不会创建空库、入库或联网，返回0只表示核对完成，不表示所有来源健康。结果分开列采集事件和经审查研究记录，`unsuperseded_versions` 排除已被显式修订的旧版，但不意味着内容已验证；`trial_named` 仅按 ID/路径提示试跑记录。预测准确率仍按机构、领域、期限和类型分组，少于30个到期且已验证样本不排名。`market_records` 的 `null` 表示旧库尚无该表，不能当作已保存零条价格。另一环境的库和游标不会通过 Git 同步；试跑库的 baseline 也不自动迁入长期库。

重试按每个来源最近一次**已记录**的结果选择，部分来源的后续成功不会遮住其他来源的失败。可叠加 `--source ID` 限定范围。它不检查从未运行的来源，不补做过期检查，不会恢复崩溃前尚未记录的请求；这些情况使用普通 `collect`。没有失败时不生成新报告，返回 `{"status":"nothing_to_retry","sources":[]}`。

重试报告只描述被重试的来源，`complete` 只表示本次选中的来源全部成功。检查整体状态请读 `health`，不能把一条重试成功等同于所有来源正常。不同来源的 RSS 窗口有限，目前未实现通用历史分页补查；停跑期间已经移出列表的资料可能遗漏，需明确保留覆盖缺口。

### 正文读取与代理环境

v0.2.2 起，正文按最多64KiB分段读取，单响应上限仍为5MB。读取中断、超时或 HTTP 分块不完整会重新请求整个 URL，最多重试 `--retries` 次（默认1，最大3）；不会把失败请求的半截正文拼接到下一次结果。已声明的 Content-Length 也必须与实际读取长度一致；304 没有正文，不按其 Content-Length 判缺失。耗尽重试后报告来源失败，不导入截断数据或推进该源条件缓存。

没有 Content-Length 且不是 chunked 的响应只能以连接结束判断完成，工具无法仅靠传输层识别这种响应是否被提前截断。

v0.2.3 起默认请求 gzip；服务器返回 identity/无编码也可正常读取。压缩传输字节和解压后字节分别限制为5MB；Content-Length 对照传输字节，gzip CRC/结束标记另行验证。压缩流截断、损坏会重试，超限或不支持的 Content-Encoding 明确失败。正文已解码，响应头仍是原始头，不要根据头再次解压 `Response.body`。304 即使附带 gzip/长度头也不解压。只用 Python 标准库，无 requests 兜底。

### 代理 DNS

如果执行环境将公网域名映射到 fake-IP 池，应由执行端明确确认代理可信，再指定实际网段：

```bash
python3 -m fincollect collect --fake-ip-cidr 198.18.0.0/15 --retries 2
python3 -m fincollect collect --retry-failed --fake-ip-cidr 198.18.0.0/15 --retries 2
```

`--fake-ip-cidr` 可重复，默认空，只允许 `198.18.0.0/15` 或其子网；若实际只用 `198.18.48.0/24`，可缩小到该池。CIDR 必须是规范网络地址，不能填写 `0.0.0.0/0`、私网、回环或 IPv6 段。该段是 [IANA 登记的非全球可达基准测试地址](https://www.iana.org/assignments/iana-ipv4-special-registry/)，并非公网；指定参数表示执行端信任其代理映射，不是把该段重新定义为公网。

额外放行只适用于 HTTPS 域名解析结果；HTTP 域名、直接 IP URL 及任意一个落在未许可非公网段的 DNS 答案仍被拒绝。TLS、robots、来源域名过滤和重定向限制继续执行。拒绝信息包含主机及解析地址，方便诊断；程序不能验证代理后的真实目的地址。此配置不写入 sources.json/数据库，执行端每次 `collect`（包括失败重试）均需传入；`health`、`events`、`backup` 无需传入。`scripts/run-daily.sh` 可转发同样的参数，既有调度时间无需变化。

### 从带本地 http.py 补丁的副本迁移

先保存旧工作区和补丁，备份现有数据库及下游游标。可从 `origin/main` 创建独立干净 worktree 试跑，避免直接 pull 覆盖或冲突：

```bash
git fetch origin
git worktree add --detach ../fincollect-upstream-check origin/main
cd ../fincollect-upstream-check
python3 -m unittest discover -s tests -v
python3 -m fincollect --db .data/proxy-check.sqlite3 collect \
  --source oaktree-memos --source jpmorgan-sitemap --source bis-research \
  --fake-ip-cidr 198.18.0.0/15 --retries 2
```

上述目录名须选未占用的位置；这是隔离测试数据库，首次条目为 baseline，不能接入生产消费游标。检查三个来源的状态和原始错误，再用同一测试库重跑检查重复发现；文章数量会随网站更新变化，不应硬编码为验收条件。确认通过后，让执行端已有桥接命令调用干净版本并显式指定原有生产数据库的绝对路径，保留原有流标识与游标，同一时刻仅运行一个生产采集进程。原补丁保留到复测和切换成功后，禁止用删库或重建游标解决升级问题。

我们已审查执行端提供的 diff，但上游测试及其他网络实测不能替代 Muse 沙箱复测。如果仍截断，记录新版提交号、失败源和完整错误交回维护，不将不完整内容算成功。移除本地 requests 兜底后是否稳定，须以该环境实测为准。

## 用事件游标接续，避免中断丢失发现

事件在单来源事务中持久保存，完整报告保存前程序中断时也可提取。最稳妥的下游增量输入是 `events`，而不是只读最近一次报告的 `items`。

1. 首次消费以 `after=0` 开始；读取 `health.event_cursor` 作为本批固定的 `until`。
2. 每页按下面示例提取最多500条。把已保存的游标替换示例中的0，把真实上限替换为123。
3. 读取整页并验证命令成功后，按 `event_id` 幂等写入下游；成功落盘后才保存本页最后一个 `event_id`。失败则使用旧游标重放。
4. 页满则继续，直到没有事件或到达本批上限；随后重新读取 health 获取下批上限。

```bash
python3 -m fincollect events --after 0 --until 123 --limit 500
```

`after` 不包含自身，`until` 包含自身，事件按 `event_id` 递增。`--limit` 为1至10000；不提供时保留原行为，输出所有匹配事件。并发采集中新产生的更大编号留给下批，编号有空隙也可正常接续。

`event_id` 只在同一数据库历史内唯一。每份持久数据库由执行端赋予固定的流标识，下游使用“流标识 + event_id”去重。切换到独立新数据库时更换流标识并重新建立消费基线。恢复旧快照后，上限可能小于已消费游标；遇到这种回退先停止消费并核对恢复点，不能机械推进游标。两台独立实例不应向同一个下游游标写入。

事件保留原始列表元数据。可选 `--enrich` 的文章元数据位于对应运行的 `report.json`，不写回原始事件或列表指纹；下游需要时按原文链接再次核实。`baseline` 不等于今日新闻，`new` 不保证今天发布，`updated` 不保证正文变化。同一 URL 的不同来源记录不能算作多份独立证据。

研究端若需自动发现明确目标价，可在单独的持久研究库执行 [`scan-forecast-events`](FORECAST_CANDIDATES.md)，按采集事件的 `after`/`until` 游标只处理新增和更新的受信 HTTPS 原文。候选只入待复核表，正式预测仍以核对后的原文日期、目标日、讲话人和情景为准。该命令自己返回 `next_after`；有页面失败时保持旧游标并以返回码2报告，不要把采集消费游标直接替换成它的值。

## 备份与恢复

```bash
python3 -m fincollect backup --out .data/backups/collector-unique-name.sqlite3
python3 -m fincollect --db .data/research.sqlite3 backup --out .data/backups/research-unique-name.sqlite3
python3 -m fincollect --db .data/recovered.sqlite3 restore --from .data/backups/collector-unique-name.sqlite3
python3 -m fincollect --db .data/recovered.sqlite3 health
```

将 unique-name 换成每次唯一标识。备份使用 SQLite backup API，包含已提交的 WAL 数据；快照通过 integrity_check 后才发布。任何已有目标文件都被拒绝，不会覆盖现有数据库。发布使用同目录硬链接，支持常见 Linux 文件系统和 Windows NTFS；不支持硬链接的存储会明确失败，请先备份到受支持的本地磁盘，再通过执行端的备份流程上传。

`backup`/`restore` 也支持研究台账这类普通 SQLite 数据库，但健康检查命令只支持采集数据库；不要对研究台账运行 `collect`。恢复到新路径，核对完整性、历史、游标和应用类型后，更新调用配置中的 `--db`。备份文件和与之对应的消费游标应由执行端存到持久存储并保留多个恢复点；本工具不代管云存储或自动清理备份。

状态查询、健康检查、事件导出及报告重导出都以只读方式打开已有采集数据库，路径写错会报错，不会悄悄新建一个空库。
