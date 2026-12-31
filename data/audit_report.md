# 数据核对报告（自我检查机制）

> 生成时间：2026-12-31 08:51:54

## 一、核对统计

- 门禁状态：**✅ 通过**
- 校验记录总数：**202**
- 可疑项总数：**26**（high 4 / med 20 / low 2）
- Tier1 结构性校验可疑：**15**
- Tier2 源页面核对可疑：**11**

## 二、核对维度

| 层级 | 维度 | 说明 |
| --- | --- | --- |
| Tier1 | EMPTY_MODEL/INPUT/OUTPUT | 关键字段空值 |
| Tier1 | NEG_PRICE / OUTLIER_PRICE | 负值或超 1000 ¥/1M 的离谱价 |
| Tier1 | RATE_MISMATCH | USD 换算 input_rmb ≠ input×rate（容差 1%） |
| Tier1 | DUPLICATE | 同源同模型同价重复 |
| Tier1 | LOWEST_MISMATCH | is_lowest_input 标注与实际不符 |
| Tier1 | DIVERGE | 同模型跨源输入价 >10× 离散 |
| Tier2 | MODEL_NOT_FOUND | 静态源页面未找到模型名（疑似幻觉） |
| Tier2 | PRICE_NOT_FOUND | 静态源页面未找到价格数值（疑似解析错） |
| Tier2 | SPA_NEED_RENDER | SPA 源需 Playwright 渲染才能核对 |
| Tier2 | SRC_UNREACHABLE | 源页面抓取失败 |

## 三、可疑项明细（按严重度排序）

| 严重度 | 层级 | 代码 | 源 | 模型 | 说明 |
| --- | --- | --- | --- | --- | --- |
| high | T2 | PRICE_NOT_FOUND | aliyun | Qwen3.7 Max | 静态源页面未找到input价数值「14.4」，疑似解析/幻觉错误 |
| high | T2 | PRICE_NOT_FOUND | aliyun | Qwen3.7 Max | 静态源页面未找到output价数值「43.2」，疑似解析/幻觉错误 |
| high | T2 | PRICE_NOT_FOUND | aliyun | Qwen3.7 Plus | 静态源页面未找到input价数值「2.4」，疑似解析/幻觉错误 |
| high | T2 | PRICE_NOT_FOUND | aliyun | Qwen3.7 Plus | 静态源页面未找到output价数值「9.6」，疑似解析/幻觉错误 |
| med | T1 | CACHE_RATIO_ANOMALY | aliyun_bailian | DeepSeek V4 Pro | 缓存/输入比率(20%) 偏离同模型基准(8%) 超 15%，疑似缓存价缺失/估算口径不一致 |
| med | T1 | CACHE_RATIO_ANOMALY | deepseek | DeepSeek V4 Pro | 缓存/输入比率(3%) 偏离同模型基准(8%) 超 15%，疑似缓存价缺失/估算口径不一致 |
| med | T1 | CACHE_RATIO_ANOMALY | deepseek_us | DeepSeek V4 Pro | 缓存/输入比率(3%) 偏离同模型基准(8%) 超 15%，疑似缓存价缺失/估算口径不一致 |
| med | T1 | CACHE_RATIO_ANOMALY | aliyun_bailian | DeepSeek V4.1 Flash | 缓存/输入比率(20%) 偏离同模型基准(10%) 超 15%，疑似缓存价缺失/估算口径不一致 |
| med | T1 | CACHE_RATIO_ANOMALY | deepseek | DeepSeek V4.1 Flash | 缓存/输入比率(2%) 偏离同模型基准(10%) 超 15%，疑似缓存价缺失/估算口径不一致 |
| med | T1 | CACHE_RATIO_ANOMALY | deepseek_us | DeepSeek V4.1 Flash | 缓存/输入比率(2%) 偏离同模型基准(10%) 超 15%，疑似缓存价缺失/估算口径不一致 |
| med | T1 | CACHE_RATIO_ANOMALY | model_garden_partner | GLM-5.2 | 缓存/输入比率(10%) 偏离同模型基准(19%) 超 15%，疑似缓存价缺失/估算口径不一致 |
| med | T1 | CACHE_RATIO_ANOMALY | bigmodel | GLM-5.3-Flash | 缓存/输入比率(29%) 偏离同模型基准(20%) 超 15%，疑似缓存价缺失/估算口径不一致 |
| med | T1 | CACHE_RATIO_ANOMALY | bigmodel | GLM-5.4 | 缓存/输入比率(25%) 偏离同模型基准(20%) 超 15%，疑似缓存价缺失/估算口径不一致 |
| med | T1 | CACHE_RATIO_ANOMALY | aliyun_bailian | Kimi K2.6 | 缓存/输入比率(20%) 偏离同模型基准(17%) 超 15%，疑似缓存价缺失/估算口径不一致 |
| med | T1 | CACHE_RATIO_ANOMALY | atlascloud | Kimi K2.7 Code | 缓存/输入比率(17%) 偏离同模型基准(20%) 超 15%，疑似缓存价缺失/估算口径不一致 |
| med | T1 | CACHE_RATIO_ANOMALY | aliyun_bailian | Kimi K3 | 缓存/输入比率(20%) 偏离同模型基准(10%) 超 15%，疑似缓存价缺失/估算口径不一致 |
| med | T1 | CACHE_RATIO_ANOMALY | minimax | MiniMax M3.1 Flash | 缓存/输入比率(10%) 偏离同模型基准(20%) 超 15%，疑似缓存价缺失/估算口径不一致 |
| med | T1 | CACHE_RATIO_ANOMALY | minimax | MiniMax M4 | 缓存/输入比率(6%) 偏离同模型基准(20%) 超 15%，疑似缓存价缺失/估算口径不一致 |
| med | T1 | CACHE_RATIO_ANOMALY | model_garden_partner | GLM-4.7 | 缓存/输入比率(10%) 偏离同模型基准(18%) 超 15%，疑似缓存价缺失/估算口径不一致 |
| med | T2 | SRC_UNREACHABLE | kimi | Kimi K2.6 | 源页面抓取失败: https://platform.kimi.com/docs/pricing/chat |
| med | T2 | SRC_UNREACHABLE | kimi | Kimi K2.7 Code | 源页面抓取失败: https://platform.kimi.com/docs/pricing/chat |
| med | T2 | SRC_UNREACHABLE | kimi | Kimi K3 | 源页面抓取失败: https://platform.kimi.com/docs/pricing/chat |
| med | T2 | SRC_UNREACHABLE | kimi | Kimi K3.1 Pro | 源页面抓取失败: https://platform.kimi.com/docs/pricing/chat |
| med | T2 | SRC_UNREACHABLE | kimi | Kimi K3.2 Flash | 源页面抓取失败: https://platform.kimi.com/docs/pricing/chat |
| low | T2 | SPA_NEED_RENDER | bigmodel | GLM-5.3-Flash | SPA 源静态 HTML 未含模型名「GLM-5.3-Flas」，需 Playwright 渲染核对 |
| low | T2 | SPA_NEED_RENDER | bigmodel | GLM-5.4 | SPA 源静态 HTML 未含模型名「GLM-5.4」，需 Playwright 渲染核对 |

> ⚠️ high 级别需立即人工核对并修正；med 级别建议复核；low 级别多为 SPA 渲染提示。
