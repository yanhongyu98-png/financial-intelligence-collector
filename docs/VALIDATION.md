# v0.1 实测记录

测试日期：2026-11-30（日本时间）。本机环境：Windows、Python3.11.9。

## 离线测试

`python -m unittest discover -s tests -v`：24项通过。覆盖 RSS/Atom/sitemap/HTML/橡树内嵌JSON、日期来源、URL规范化、XML实体拒绝、首次基线、重复运行去重、修订历史、条件请求、空列表不推进状态、配置变化清缓存、失败识别、导出/事件游标、运行锁、公网地址和robots检查、预测到期规则、统计分母、回填区分、重复预测家族、原预测保护、事务回滚和评估纠错；另验证Windows默认输出编码不影响台账JSON的UTF-8交接。

## 真实网络采集

| 来源 | 首次匹配条目 | 本机结果 |
|---|---:|---|
| 美联储 | 20 | 成功 |
| 日本央行 | 47 | 成功 |
| NVIDIA 新闻室 | 6 | 成功；feed中14条blogs.nvidia.com链接未包含在此源的同域过滤内 |
| 橡树备忘录 | 37 | 成功 |
| 摩根大通精选 | 1 | 成功 |
| 摩根大通研究站点地图 | 91 | 成功；初始标题来自URL，需后续读取原文 |
| 世界黄金协会 | 11 | 成功 |
| a16z | 44 | 成功 |
| BIS / FSI | 20 | 成功 |
| 欧洲央行 | 0 | 此环境证书链验证失败；未关闭TLS验证 |
| SEC | 0 | robots.txt访问受限；按默认策略停止采集 |

共277条来源记录、276个唯一URL。摩根大通同一原文在两个入口出现时保留两份来源记录，不把它们当独立机构。

随后完整重跑全部11个入口：新发现0、更新0、基线0；7个源返回HTTP304，两个成功源重新解析后仍无重复记录，其余两源继续明确报错。未发布任何预测准确率排名，研究台账没有填入模拟数据。

11月30日08:03—08:04日本时间再次实际运行：9个源成功/未修改、ECB及SEC仍失败；新发现0、更新0。此结果只针对上述入口，不能推断整个互联网没有新闻。最终交付压缩包解压后再次运行离线测试，24项通过。

## GitHub云端验证

- 2026-11-30已上传私有仓库。最终工作流使用官方Node24版Actions并固定到commit SHA。
- [Linux/Windows、Python3.11/3.13测试](https://github.com/yanhongyu98-png/financial-intelligence-collector/actions/runs/46412594503)：四个组合全部通过，每个组合运行24项测试和来源配置检查。
- [首次云端采集](https://github.com/yanhongyu98-png/financial-intelligence-collector/actions/runs/46412300956)：10/11来源成功，共295条来源记录、294个唯一URL。ECB在云端正常；SEC仍受robots访问限制。首次条目均为baseline，不是当日新闻。
- [恢复数据库后复跑](https://github.com/yanhongyu98-png/financial-intelligence-collector/actions/runs/46412594399)：成功恢复上一轮artifact，baseline/new/updated均为0；下载检查数据库含2次运行、295条来源记录，SQLite quick_check为ok。JSON、JSONL、Markdown报告及SQLite快照均已上传artifact。
- 两次采集的业务状态均为partial，因为SEC未接通；工作流绿色表示成功保存部分结果，不表示全部来源可用。

## 尚未验证或启用

- GitHub定时开关ENABLE_SCHEDULE尚未设置；以上两次为手动触发的真实云端验证。日本时间08:00的定时配置已具备，按部署说明启用后不依赖个人电脑开机，但开始时间可能延迟。
- 未接入云端中文分析或消息推送；采集结果供下游审查使用。已有本机晨报流程没有迁移或停用。
- Docker镜像仍未实际运行验证。
- 未验证所有机构所有分页、付费全文或JavaScript加载内容；初版覆盖以 sources.json 的说明为准。
- 以上数字是本次测试结果，不保证每次运行相同。不能把首次基线当作当日新发文章。
