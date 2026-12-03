# 机构目标价：先回测，再给自己的判断

以标普 500 的 **2027 年底指数点位** 为例。下表只取机构公开的基准价格目标；总回报率、2027 年中或发布后滚动 12 个月目标、牛熊情景均不混入。摩根大通私人银行的区间取中点，这是我们的汇总口径，原区间仍须保存。

| 机构团队 | 2027 年底基准目标 | 原文 |
|---|---:|---|
| J.P. Morgan Private Bank Global Investment Strategy | 8,500–8,700，中点 8,600 | [The View，2026 年 11 月，第 17 页](https://privatebank.jpmorgan.com/content/dam/jpm-pb-aem/global/en/documents/the-november-view.pdf#page=18) |
| Morgan Stanley Research | 8,700 | [2027 Global Investment Outlook，2026-11-18](https://www.morganstanley.com/insights/articles/stock-market-investment-outlook-2027) |
| Goldman Sachs Research US Equity Strategy | 8,700 | [US Stocks Are Predicted to Extend Their Historic Rally，2026-11-19](https://www.goldmansachs.com/insights/articles/us-stocks-predicted-to-extend-historic-rally-as-gains-moderate) |
| UBS GWM CIO | 8,200 | [Refocus equity exposure，2026-11-18](https://www.ubs.com/us/en/wealth-management/insights/market-news/article.4025375.html) |

四家未经历史校正的简单均值为 **8,550 点**。它只是机构原始目标的算术平均，不是本工具的独立预测或可交易建议。高盛文章同时写有“18% 总回报”，不能把总回报直接当指数点位；此处的 8,700 来自该文明确标示的年末价格目标。

历史回测先固定“前一年 11 月左右的年展望”这一观察时点，再与目标年最后一个交易日的指数收盘价比较。以下仅是已经找到并核对的两个年份的**初始年展望**，期间修订要另行追踪，不能把初始预测误称为机构最终预测。2024 年末标普 500 为 **5,881.63**，2025 年末为 **6,845.50**，均见[圣路易斯联储 FRED 的 S&P 500 日度表](https://fred.stlouisfed.org/data/SP500)。

| 团队 | 2024 年初始目标 → 实际 | 有符号偏差 | 2025 年初始目标 → 实际 | 有符号偏差 |
|---|---|---:|---|---:|
| Goldman Sachs Research | [4,700（2023-11-20）](https://www.goldmansachs.com/insights/articles/the-sp-500-index-is-forecast-to-return-six-percent.html) → 5,881.63 | −20.09% | [6,500（2024-11-26）](https://www.goldmansachs.com/insights/articles/the-s-and-p-500-is-forecast-to-return-10-percent-in-2025) → 6,845.50 | −5.05% |
| UBS GWM CIO | [4,700（2023-11-16）](https://www.ubs.com/content/news/en/2023/11/16/cio-2024/_jcr_content/root/contentarea/mainpar/toplevelgrid/col_2/linklistnewlook/actionbutton.0144185446.file/PS9jb250ZW50L2RhbS9hc3NldHMvbmV3cy8yMDIzLzExLzE2LzIwMjMxMTE2LW1yLXllYXJhaGVhZDI0LWVuLnBkZg%3D%3D/20231116-mr-yearahead24-en.pdf#page=2) → 5,881.63 | −20.09% | [6,600（2024-11-21）](https://www.ubs.com/global/en/media/display-page-ndp/en-20241121-year-ahead-2025.html) → 6,845.50 | −3.59% |

这两个年份的简单平均有符号偏差，高盛为 **−12.57%（n=2）**，瑞银为 **−11.84%（n=2）**；两者都低估了实际收盘。由于只覆盖连续上涨的两个年份，这些数字只能展示回测算法，不能代表稳定的长期准确度。

`有符号偏差 = 原目标价 ÷ 实际收盘价 − 1`。正数代表历史上预测偏高，负数代表预测偏低；`绝对误差 = |有符号偏差|`。例如高估实际 30% 的机构，修正时把其新目标除以 `1.30`，同时较大的历史绝对误差会降低汇总权重。低估 20% 时除以 `0.80`。这衡量的是特定团队、资产和期限的**可核实预测误差**，不是对个人品格的判断。

`python -m fincollect.ledger --db <持久数据库> consensus` 会按同资产、同目标日期、同币种和报价口径汇总，每家机构最多一票。单个团队须有至少 **5 个不同目标日**的同资产、同期限档且预测跨度相差不超过 60 天、已到期并经过回评的可比预测，才可输出其偏差修正价 `原目标价 ÷ (1 + 历史平均有符号偏差)`。同一目标日有多条记录时仅取预测跨度最接近的一条。至少两家独立机构都满足条件，才输出 `own_estimate`；机构权重正比于 `[样本数/(样本数+10)]/[0.05+历史平均绝对百分比误差]`。因此长期预测偏高者先向下修正；绝对误差较大者在均价中占比更小。5% 的误差底数避免一段偶然的零误差使权重失控；公式是透明的启发式规则，不保证预测胜过市场。`adjusted` 和 `consensus` 可加 `--as-of 2026-12-02T00:00:00+09:00`，只读取该时点已经入库的信息，输出同时注明计算时点。

**当前不能报出已经达到台账门槛的“2027 年底校正目标”。** 上表每家只有两条初始年展望样本，而且仅覆盖两家团队；摩根大通私人银行和 Morgan Stanley Research 的可比历史链尚未逐条核实，样本也未导入持久研究台账。不能拿摩根大通全球研究部门代替私人银行，或把 2024、2025 年同一上涨环境下的两次低估机械外推到 2027 年。约 8,600 点可以作为明确标注**低置信度、未经样本外验证的阶段性分析判断**，不能写入 `own_estimate` 冒充正式校正值。晨报同时显示 8,550 点的**未校正机构均值**和各机构原始目标，说明两者的区别及缺少哪些历史证据。小于 30 条回评样本不排名；之后随证据补齐再重算，保留每次预测原文、修订链和回评记录。提高可信度的回测方案见[方法研究](FORECAST_METHOD_RESEARCH.md)。
