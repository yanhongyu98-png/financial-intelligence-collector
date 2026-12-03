# Financial Intelligence Collector

仓库：[yanhongyu98-png/financial-intelligence-collector](https://github.com/yanhongyu98-png/financial-intelligence-collector)（公开可读；推送修改需要授权）。

可在 Linux / Windows 上运行的金融研究资料采集工具，Python 3.11+，**运行时只用标准库，无需模型服务**。基础采集与黄金/汇率参考价无需账号或密钥；股票和指数日线可选用执行端自行配置的数据服务密钥。

本工具负责发现、留存和导出公开资料索引。分析者读取输出、检查原文后，再形成晨报、机构共识和影响评分。仓库附带可单独使用的机构预测台账。

**当前分工：本仓库维护采集工具及接入接口；每天日本时间08:00的调用、分析和晨报交付由用户指定的另一 AI 负责。** 接入方先看 [`docs/INTEGRATION.md`](docs/INTEGRATION.md)。

## 当前能做什么

- RSS / Atom 增量采集，普通 HTML 链接巡检，官方 sitemap 监测。
- 专门处理橡树资本公开页面内嵌的 `data-items` 文章列表，无需执行网页脚本。
- 摩根大通精选页与官方 US English sitemap 双通道；动态列表未做浏览器模拟，站点地图可能有延迟。
- URL 规范化、来源内去重、首次基线、后续新增/更新、历史版本、发现事件游标。
- SQLite 持久化、ETag / Last-Modified、超时、有限重试、请求间隔、robots.txt 检查、验证 TLS。
- 有大小限制的 gzip 传输/解压；受信任 fake-IP 代理环境可显式配置 DNS 网段，默认仍只允许公网。
- 欧洲央行入口缺少的公开中间证书已随包提供；系统根证书信任与主机名验证继续生效。
- 离线来源健康检查、仅重试失败来源、事件分页与固定游标、经完整性校验的数据库备份/恢复。
- 一个来源失败不阻断其他来源；空列表、网络错误、robots 限制与“没有变化”分别报告。
- JSON、JSONL、Markdown 输出；可选有限数量的文章标题/摘要/发布日期补取。
- 预测台账保留原始记录，到期再评分；待验证和无法评分的预测不算入命中率，历史回填和前瞻记录分开统计。
- 索引公开讲话、采访及官网核对过的公开社交账号帖子；全量事件留存，速览仅标待复核的重点候选。
- 新增日本央行讲话、摩根士丹利策略师播客文字稿索引和黄仁勋官方署名博客；候选记录保存标题入选理由、优先级和原文复核状态。X/Twitter 尚未接通，不把官网新闻当成 X 帖子。
- `brief-queue` 只列新增或更新的高关注发言候选；`brief-review` 把原文核对后的纳入/排除理由追加到采集数据库，保留复核历史。通过复核只代表适合简报，不代表目标价预测已验证。
- 可导入带原文链接的关注资产每日价格，记录具名分析师目标价、到期回评和有样本门槛的历史偏向修正；口径见[公开发言与关注资产台账](docs/MARKET_LEDGER.md)。
- `fetch-prices` 自动保存公开黄金现货时间点报价与欧洲央行 USD/CNY 交叉参考汇率；设置可选的 `FRED_API_KEY` 与 `ALPHAVANTAGE_API_KEY` 后也尝试标普/纳指及十只美股/ADR 日线。输出每个资产的来源日期、失败状态和未覆盖资产；缺密钥时仍能部分运行。
- 可按同资产、同目标日汇总机构目标价；历史样本不足时只显示未校正均值，满足门槛后再给偏差修正加权值。公开来源的[标普 500 示例与算法](docs/FORECAST_CONSENSUS.md)说明两者区别。
- `scan-forecast-events` 能从新增的公开原文中自动提取明确的标普 500 点位目标，写入持久候选队列；复核原文中的讲话人、期限和情景后，才可进入正式预测及准确率计算。接入见[预测候选流程](docs/FORECAST_CANDIDATES.md)。
- 可按指定时间重建当时已入库的目标价证据，并避免同一目标日重复计入校正样本；[算法可信度研究](docs/FORECAST_METHOD_RESEARCH.md)列明样本外回测要求和当前限制。

**未实现**：自动下载/解析完整 PDF、登录/付费研报、通用 JavaScript 浏览器爬取、语义共识聚类、自动投资建议、邮件/微信推送。所有原文仍需由下游分析者核实。

## 立即运行

```bash
python3 --version                     # 3.11 或更高
python3 -m unittest discover -s tests -v
python3 -m fincollect sources         # 只验证配置，不联网
python3 -m fincollect collect --out .data/latest
```

Windows 将 `python3` 换成 `python`。在仓库根目录执行，不要求 `pip install`；若需要命令行入口，可以 `python3 -m pip install .` 后使用 `fincollect`。

只检查你提到的两个来源：

```bash
python3 -m fincollect collect \
  --source oaktree-memos \
  --source jpmorgan-featured \
  --source jpmorgan-sitemap \
  --enrich 3 --out .data/latest
```

`--enrich 3` 最多额外访问三篇文章，补取 HTML 元数据，不下载 PDF。运行结果中 `article_metadata` 和原来的列表信息分开保留；补取失败不抹去已发现的链接。

使用 `198.18.0.0/15` fake-IP 代理池的执行环境，给 `collect` 加上 `--fake-ip-cidr 198.18.0.0/15`；普通网络无需此参数。该选项仅对 HTTPS 域名有效，不放行私网或回环地址，也不关闭 TLS/robots。具体范围、旧补丁迁移和复测步骤见[代理接入说明](docs/INTEGRATION.md#代理-dns)。

输出：

| 文件 | 用途 |
|---|---|
| `.data/latest/report.json` | 一次运行的完整状态、来源覆盖与变更条目 |
| `.data/latest/items.jsonl` | 一行一条发现，适合交给另一环境/模型处理 |
| `.data/latest/report.md` | 简洁采集速览（最多20条），不是投资分析报告 |
| `.data/latest/report.html` | 可离线打开的简洁卡片版，来源为可点击机构名称 |
| `.data/collector.sqlite3` | 持久发现状态、历史版本、事件与运行记录 |

展示规范见 [`docs/REPORT_STYLE.md`](docs/REPORT_STYLE.md)。正文使用简短来源链接，完整条目与诊断保留在 JSON/JSONL，展示数量不代表实际采集数量。

**保留数据库才能持续去重。** 第一次运行标为 `baseline`；这表示首次看到，绝不等于今天发布。以后才产生 `new` / `updated`。同一 URL 出现在两个来源时保留两条来源记录，`id` 相同可供下游跨来源归并，不能当成两份独立证据。

返回码：`0` 全部成功；`2` 部分来源失败但已保留其他结果；`3` 全部来源失败；`1` 参数/配置/本地执行错误。

以上是 `collect` 的返回码。`health` 返回 `0` 表示健康、`2` 表示有来源需要处理；命令参数及各命令输出约定见[接入说明](docs/INTEGRATION.md)。

## 维护与失败恢复

```bash
python3 -m fincollect health --stale-hours 36
python3 -m fincollect --db /persistent/collector.sqlite3 audit --research-db /persistent/research.sqlite3
python3 -m fincollect collect --retry-failed --out .data/retry
python3 -m fincollect backup --out .data/backups/collector-unique-name.sqlite3
# 恢复到新路径，核对结果后让调用方切换 --db；不覆盖当前数据库。
python3 -m fincollect --db .data/restored.sqlite3 restore --from .data/backups/collector-unique-name.sqlite3
```

健康检查报告最新失败、距上次成功检查的时间、配置是否需要新基线以及事件游标；不会因为机构长期没有发文章就判定它故障。重试只选各来源最近一次已记录的失败，没有失败时返回 `nothing_to_retry`，不访问网络。恢复后的去重历史和事件编号保留。备份文件名必须唯一，恢复目标必须不存在。

`audit` 只读核对**明确指定的两个现有数据库**：采集条目/事件/来源状态，研究台账原始条数、未被修订替代的版本、试跑命名提示、预测验证样本和市场数据表。不会联网、创建空库、迁移或合并试跑数据。`trial_named` 只根据 ID/报告路径识别，不能代替证据审查；缺失的市场表显示 `null`，不伪装成已录入零条。两边 AI 的本地数据库不会经 Git 自动同步。

## 当前配置来源

| ID | 来源与覆盖 |
|---|---|
| `fed-press` | 美联储公告 RSS |
| `ecb-press` | 欧洲央行公告 RSS |
| `boj-news` | 日本央行英文更新 RSS |
| `nvidia-news` | NVIDIA 官方新闻及财务公告 RSS |
| `oaktree-memos` | Howard Marks 备忘录文章/PDF 索引，排除音频副本 |
| `jpmorgan-featured` | 摩根大通页面上静态精选文章 |
| `jpmorgan-sitemap` | 摩根大通官方站点地图中的研究/展望文章 |
| `gold-research` | 世界黄金协会研究列表 |
| `a16z-content` | a16z 文章和播客列表 |
| `sec-press` | SEC 新闻 RSS，若 robots 或访问受限会报错 |
| `sec-federal-register` | 美国《联邦公报》SEC 规则与通知，官方 API 最新 100 条；不等同于 SEC 新闻稿，发布日期可能晚于 SEC 原始行动 |
| `bis-research` | BIS / FSI 研究出版物 RSS |
| `fed-speeches` | 美联储官方讲话 RSS |
| `boj-speeches` | 日本央行英文 RSS 中的官员讲话页 |
| `morganstanley-strategists` | 摩根士丹利 Thoughts on the Market 公开播客/文字稿索引 |
| `nvidia-jensen-author` | 黄仁勋在 NVIDIA 博客的官方署名文章 RSS |
| `ecb-voices` | 欧洲央行官方公开讲话与采访 RSS |
| `fed-bluesky` | 美联储官网所列官方 Bluesky 账号公开帖子 |

来源配置在 [`config/sources.json`](config/sources.json)。SEC 官网若拒绝自动访问，`sec-press` 仍明确显示失败；《联邦公报》只补充监管文件索引，不能填补新闻稿覆盖。这些入口不是原方案全部机构的完整覆盖，后续可以逐项增加，不把未接通机构宣称为已接通。`fetch-prices` 的基础来源无需密钥；可选密钥能补标普、纳指和十只股票/ADR 的每日收盘价，具体配置和口径见[市场台账说明](docs/MARKET_LEDGER.md)。缺价不以旧值充当今天价格。

本站地图标题可能从 URL 推断（`title_source=url_slug`），`modified_at` 是修改时间，不是发布日期。没有可靠发布日期时 `published_at=null`，不使用首次发现时间代替。

已验证情况见 [`docs/VALIDATION.md`](docs/VALIDATION.md)。来源随时可能改版、改变 TLS 或限流，运行报告是判断本次可用性的依据。

## 交给另一边审查和接入

两边共同修改仓库时，先看 [`CONTRIBUTING.md`](CONTRIBUTING.md) 的连接与分支流程，以及给代码助手的 [`AGENTS.md`](AGENTS.md)。各环境需要自己的仓库连接，分享链接不会自动获得写入权限。

先阅读 [`docs/SECURITY.md`](docs/SECURITY.md) 和 [`docs/ANALYST_HANDOFF.md`](docs/ANALYST_HANDOFF.md)，再运行离线测试。另一边可以直接使用整个代码压缩包，或者只读 clone 此公开仓库。推送能力需要在执行端另行验证；不要把访问令牌贴在对话里。

```bash
# 离线查看上次运行
python3 -m fincollect status
# 重新生成上次报告（不联网）
python3 -m fincollect export --out .data/reexport
# 按事件游标提取，包含运行中断前已入库的发现
python3 -m fincollect events --after 0 > discoveries.jsonl
```

分析者确认可评分预测后才写入独立研究台账：

```bash
python3 -m fincollect.ledger init
python3 -m fincollect.ledger ingest reviewed-bundle.json
python3 -m fincollect.ledger context
python3 -m fincollect.ledger stats
```

两类数据库分开：`collector.sqlite3` 存原始采集元数据，`research.sqlite3` 存分析者审查后的情报、预测、趋势、机会风险。采集器不会自行把文章标题猜成预测。

## Linux 定时运行与 GitHub Actions

详见 [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)。支持常开服务器 cron、Docker 持久卷以及 GitHub Actions 的手动运行；Actions 日程模板预设日本时间08:00，需显式设置仓库变量 `ENABLE_SCHEDULE=true` 才运行计划采集，方便先审查再启用。

Actions 的数据库快照保存在有期限的 artifact，**不应作为长期预测台账的唯一备份**。长期使用建议在下游 Linux 环境固定保存 `.data/` 并定期备份。Actions 产出在 GitHub，不会自动向 ChatGPT 对话发送晨报。

## 添加来源

复制同类型源，给唯一 `id`、名称、类别、HTTPS `url`；`kind` 选 `feed`、`sitemap`、`html` 或 `oaktree`。联邦公报 SEC API 使用受限的专用 `federal_register` 类型。HTML 使用 `include_url` / `exclude_url` 正则及可选 `link_class` 精确过滤，避免把导航菜单当文章。先单源试跑并核查输出，再纳入日程。

默认只接受源站同域的文章 URL；确有公开 CDN/PDF 链接时在 `allowed_hosts` 显式列出。配置是可信维护者输入，不能允许不可信网页修改配置。修改源配置会清除该源的 HTTP 条件缓存并重新建立覆盖基线。

## 后续迭代

1. 增加机构适配器、财报 IR 和更多风投源，并补录每家机构的覆盖边界。
2. 对页面零匹配、标题质量退化、长期未更新做趋势告警。
3. 加入经审查的 PDF 解析和语义主题归并，保留引用证据。
4. 根据实际运行环境连接长期云存储与用户指定的晨报交付方式。
