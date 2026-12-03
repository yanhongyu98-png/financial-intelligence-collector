# 从采集事件自动发现目标价候选

运行在已持久保存的**采集库**与独立**研究库**之间。不会把网页里的数字直接计入机构准确率；原文不明确的期限、讲话人、情景和价格口径必须复核。特别是“未来12个月 8,700 点”与“2027 年末 8,700 点”不能仅因数字相同就当成一条完全相同的预测。

```bash
python3 -m fincollect.ledger --db /persistent/research.sqlite3 \
  scan-forecast-events --collector-db /persistent/collector.sqlite3 \
  --after 123 --until 456 --limit 100
python3 -m fincollect.ledger --db /persistent/research.sqlite3 forecast-candidates
```

执行端保存 `next_after` 作为下次的 `--after`。取 `--until` 前先读采集器 `health.event_cursor` 固定本批上限。来源页面访问失败时 `next_after` 保持输入的旧游标，重跑是幂等的；每页最多检查500个事件、打开20篇网页。默认跳过 `baseline`，只处理配置中 public_figure、investment_bank、asset_manager 三类来源的新增/更新 HTTPS 网页，仍遵守域名、robots、TLS及大小限制。RSS/PDF/社交帖本身不自动变成目标价。HTML 日期缺失时保留 `published_at=null`，绝不使用发现日补造发布日期。

当前确定性提取器仅识别同一段文字里明确的 **S&P 500 + target/forecast/project/reach + 3,000–30,000 点**；把带上下文的原句、原文 URL、采集事件号、候选数值和待复核状态保存到追加式 `forecast_candidates`。这是一条可扩展的严格起点，不是对所有资产、语言、 PDF 或表格的完整覆盖。没有识别出目标价不代表原文没有预测。

复核者读原文后，可把符合标准的候选与正式 `asset_forecasts`、`forecast_candidate_reviews` 放在同一个 `ingest` JSON bundle 中。正式预测必须填写具名预测者、机构、实际发布时间、目标日、基础情景、原始目标价、同资产报价口径和原文链接；`accepted` 复核必须引用候选 ID 及同价同源的正式预测 ID。`rejected` 或 `needs_more_evidence` 只需候选 ID、结论、时间、理由和证据链接。纠错通过新复核记录 `supersedes` 上一个复核 ID，保留旧结论。`forecast-candidates` 展示最新复核状态；未复核候选不会出现在 `consensus` 或准确率分母。

2026-12-03 实测摩根士丹利官方[2027 年股票展望播客文字稿](https://www.morganstanley.com/insights/podcasts/thoughts-on-the-market/2027-stock-market-outlook-sp-500-equities-mike-wilson)：提取器找到一条 8,700 点候选，原句是“未来12个月”口径；该页面元数据未给可靠发布日期。因此保留候选、不自动指派 2027-12-31 到期日，也不把它冒充另一篇年末展望的独立样本。此实测没有写入用户的持久研究库。
