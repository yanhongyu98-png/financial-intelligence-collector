# 公开发言与关注资产台账

采集器现可索引美联储和日本央行官员讲话、欧洲央行公开发言/采访、摩根士丹利策略师公开播客文字稿、黄仁勋在 NVIDIA 官方博客的署名文章，以及美联储官网指向的官方 Bluesky 账号帖子。配置见 [`config/sources.json`](../config/sources.json)。全部符合过滤规则的条目进入采集数据库与事件流；速览只显示高权重来源且标题命中关键主题与实质变化词的**候选**。每条人物材料保存 `brief_priority`、`brief_selection_reasons`、`brief_review_status` 和 `brief_review_required`；`pending_original_review` 表示尚待阅读原文，不等于已核实观点或预测。执行端必须检查原文、具体讲话人、发布日期及上下文后才写入晨报。摩根士丹利列表页没有可靠发布日期，采集日不能冒充发表日；页面 TLS 链偶发失败时保留失败状态并重试，不关闭验证。Bluesky 只读公开 API，不使用登录、密钥或付费内容；目前一次最多取最近 100 条，长期停跑造成的旧帖缺口不能保证补全。日本央行讲话与 `boj-news`、欧洲央行发言与 `ecb-press` 有重叠，下游应按 URL 合并。X/Twitter 目前没有经过核对且可公开读取的接口，不宣称已接通。

关注资产表见 [`config/assets.json`](../config/assets.json)，包括标普 500、纳斯达克综合、英伟达和另外九只美国上市股票/ADR、美元/盎司现货黄金、美元/人民币汇率、折算人民币/克现货黄金。台积电和 ASML 使用**美股 ADR**口径。股票是未复权收盘价；指数是指数点位；现货金及汇率使用明确的参考报价。不同报价口径不能互相比涨跌。人民币/克黄金只是同日 XAU/USD × USD/CNY ÷ 31.1034768 的换算值，**不是国内零售金价**。

## 重点候选原文复核

`python3 -m fincollect --db .data/collector.sqlite3 brief-queue --after 0 --limit 100` 只列**新增或更新**且标题筛选为高关注的公开发言；首次基线与未入选条目不会出现在队列。每条保留来源、原文链接、入选理由和最新复核状态。输出 `next_after` 用于下一页；默认只列 `pending`，加 `--status approved|rejected|all` 可核对已复核记录。所有发现事件仍完整保存在原事件流。

阅读原文后，执行端可运行 `brief-review --event-id 123 --decision approved --reason "原文涉及具体政策路径" --original-url "https://机构原文链接" --reviewer analyst-id`；`rejected` 表示排除本次简报。原文链接必须与事件一致，理由和复核人必填。复核是追加记录，纠正决定也追加新记录，原决定不被覆盖；SQLite 原库及备份需要持续保存。`approved` 只表示可以纳入简报候选，**不表示讲话中的目标价格和期限已进入正式预测台账**；预测仍须走[预测候选流程](FORECAST_CANDIDATES.md)的单独核实。

## 日常调用

所有命令从仓库根目录运行，数据库路径应指向一个持续保存的文件。以下命令只演示协议，示例 CSV 里的数值不能当真实行情使用。

```bash
python3 -m fincollect.ledger --db .data/research.sqlite3 assets
python3 -m fincollect.ledger --db .data/research.sqlite3 fetch-prices
python3 -m fincollect.ledger --db .data/research.sqlite3 price-csv verified-prices.csv
python3 -m fincollect.ledger --db .data/research.sqlite3 derive-gold
python3 -m fincollect.ledger --db .data/research.sqlite3 prices
python3 -m fincollect.ledger --db .data/research.sqlite3 assess-due
python3 -m fincollect.ledger --db .data/research.sqlite3 forecast-stats
python3 -m fincollect.ledger --db .data/research.sqlite3 adjusted
python3 -m fincollect.ledger --db .data/research.sqlite3 consensus
python3 -m fincollect.ledger --db .data/research.sqlite3 record-adjusted
python3 -m fincollect.ledger --db .data/research.sqlite3 context
```

`fetch-prices` 默认尝试两个无需密钥、可按 robots 规则访问的公开入口：[Gold API 的 XAU/USD 即时现货](https://gold-api.com/faqs)和[欧洲央行欧元汇率参考价](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html)。黄金记录为带 `updatedAt` 的**当日首次运行快照**，不是交易日收盘；USD/CNY 为 ECB 同日 EUR/CNY ÷ EUR/USD 的交叉参考价，不是银行即期成交价。两项来源日期相同才会自动生成人民币/克参考换算值。重复执行不会覆盖当日已有数值；黄金现货日内波动不当作修订，若 ECB 同日参考值变化则报告 `same_day_change_needs_review`，由执行端核实更正。

可选地，在执行端设置 `FRED_API_KEY` 与 `ALPHAVANTAGE_API_KEY` 环境变量后再运行相同命令。[FRED](https://fred.stlouisfed.org/docs/api/fred/series_observations.html) 提供标普 500 与纳斯达克综合的有日期收盘指数；[Alpha Vantage](https://www.alphavantage.co/documentation/) 的 `TIME_SERIES_DAILY` 提供十只美股/ADR 的未复权日线收盘价。两者的密钥申请与调用限额由服务方管理；变量只存在执行环境，不能提交仓库或贴在聊天中。无密钥时相应资产标为 `skipped_missing_key`；API 限流、数据不符或超过五个日历日的旧价标为失败，不伪装成今日收盘价。密钥接口尚无生产密钥实测，启用后须检查首次运行的各资产日期、报价口径与限流状态。

命令输出 `uncovered_assets`。`status=partial`、返回码2表示价格表仍不完整；访问或解析失败也会逐源列明，全部来源失败返回3。代理环境可加 `--fake-ip-cidr 198.18.0.0/15`，执行端须确认该网段由受信代理控制。已存旧价不能写成今日价。

`verified-prices.csv` 需要列 `asset,trade_date,close,currency,unit,quote_type,source_url`，可选 `source_asof,supersedes`。一行对应一个资产与交易日；`source_url` 必须是能核对该报价的原始 HTTPS 页面。首次导入后重复执行不会重复计数。发现来源修订价时，写新行并在 `supersedes` 填同资产同日当前记录 ID；旧值保留。自动接口缺价时可由执行端供给经核对的 CSV，并在仍缺价时如实留空。`prices` 会给出已存最新交易日、对上一个**已存交易日**的变化及 `missing`，不能把它误写为今天收盘。

预测可用原有 `ingest` JSON bundle 追加到 `asset_forecasts`。每条要保留 `id,family_id,forecaster_id,forecaster_name,institution,claim,published_at,target_date,asset,direction,target_price,currency,unit,quote_type,scenario_kind,source_urls`。`scenario_kind` 为 `base_target` 或 `scenario_parameter`；后者另带 `scenario_label`，不会进入主目标价回评或修正。目标日期用 `YYYY-MM-DD`，发布时间用带时区 ISO 时间，价格口径必须和资产注册表一致。修正同一预测家族须用新 ID、更新的发布时间及 `supersedes` 指向上版，旧版不能覆盖、不能重复计样本。原文只说“看好”而没有明确目标价和时点时，不要捏造资产预测。

目标日结束后才回评，只使用台账中同资产、同口径且在目标日或其之前最多 5 日的核实收盘价。缺价则 `assess-due` 返回 skipped，不判对错；情景参数也不回评。价格后续修订会追加新的回评版本，旧值保留。误差定义为 `可比目标价 / 实际价 - 1`（未复权股票须先核对拆股倍数），历史平均偏向按预测者、资产、预测期限分别计算；前瞻记录与历史回填分开显示，样本少于 30 不排名。修正价仅在同一预测者/资产/期限至少 **5 条已回评**历史记录时计算：`原目标价 / (1 + 平均有符号偏向)`。误差带按历史平均绝对百分比误差给示意范围，**不是概率或置信区间**。`record-adjusted` 将修正快照及所用回评 ID 入库，可审计且不会覆盖原始预测。未获得并逐条核对执行端原有历史准确率档案，因此此仓库**没有预置任何“高盛最准”等排名或黄金平均误差数字**。

`consensus` 在同资产、同目标日期、同报价口径下列出各机构原始目标及未经修正的均值；只有至少两家独立机构各有不少于 5 条可比的已回评样本，才给出独立校正估值。偏差修正和权重公式及一组公开来源的实际例子见[机构目标价回测示例](FORECAST_CONSENSUS.md)。同一家银行的不同团队不能冒充独立机构；跨部门历史准确率不能混用。

若要减少访谈目标价逐条抄录，执行端可对采集事件运行 `scan-forecast-events`。它自动存入带原句、链接与事件号的**待复核候选**，并提供 `forecast-candidates` 查看最新复核状态；正式 `asset_forecasts` 只在原文的讲话人、发布时间、目标日和情景经确认后写入。命令、游标及限制见[预测候选流程](FORECAST_CANDIDATES.md)。

`adjusted`、`consensus` 可用 `--as-of` 指定带时区的 ISO 时间，重建该时点已经入库的证据；未指定时按当前时点计算。历史回填材料不能倒填成过去已经知道的预测结果。同一预测者对同一个目标日的多条可比预测，在校正样本里最多计一个实际收盘结果。具体的样本外检验要求见[预测算法可信度研究](FORECAST_METHOD_RESEARCH.md)。

执行端晨报只摘取当天重点：最新有来源的价格、真正新增或修订的目标预测、到期回评及修正价变化；没有真实价格/样本时明确写缺口。采集事件和研究台账是两套数据库，不能因为社交帖子入库就自动把它当成可验证预测。此工具不设置每日 08:00 调度，也不发送晨报。

工作日目标日若缺当天收盘价，自动回评会跳过；节假日需人工核对适用的上一个交易日。对于未复权股票，拆股等公司行动会改变每股价格口径，执行端在回评前还须核对并调整原目标价的可比性，不能把拆股造成的价差当成分析师误差。

因此 `assess-due` **不会自动评估未复权股票/ADR**。核实公司行动后，可手动向 `price_assessments` 导入一条记录，包含 `id,forecast_id,price_id,assessed_at,actual_close,actual_trade_date,comparison_factor,comparable_target,signed_bias,absolute_percentage_error,source_urls,comparison_source_urls`。`comparison_factor` 是从原预测每股口径换算到目标日每股口径的拆股倍数（无拆股填 1），`comparable_target = 原目标价 / comparison_factor`，误差用可比目标价计算；`comparison_source_urls` 须指向可核对拆股或未发生拆股的公开资料。自动回评的指数和现货参考价使用倍数 1。节假日及交易停牌也需人工核查实际适用日期，不能依赖旧收盘价自动结算。
