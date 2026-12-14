## 🔔 Token 定价变动（2026-12-14 16:58:53）

| 模型 | 源 | 字段 | 旧值 | 新值 | 货币 |
| --- | --- | --- | ---: | ---: | --- |
| DeepSeek V4 Pro | openrouter | 输入 | 0.89 | 0.762212 | USD |
| DeepSeek V4 Pro | openrouter | 输出 | 1.5069 | 1.5028 | USD |
| DeepSeek V4.1 Flash | openrouter | 输入 | 0.14 | 0.05 | USD |
| DeepSeek V4.1 Flash | openrouter | 输出 | 0.42 | 0.48 | USD |

## 🆕 新模型雷达（未登记候选，待人工确认）

扫描 OpenRouter 全量 469 个模型，发现 **11** 个未登记候选（疑似旗舰 **7** 个）：

| 模型 | 厂商 | 上架 | 距今 | 输入 $/1M | 输出 $/1M | 判定 |
|---|---|---|---|---|---|---|
| `mistralai/pixtral-large-2502`（Pixtral Large 2502） | Mistral | 2026-11-20 | 24 天 | $2 | $6 | 疑似旗舰 |
| `qwen/qwen4-max`（Qwen4 Max） | 通义千问 | 2026-11-16 | 28 天 | $1.425 | $4.275 | 疑似旗舰 |
| `anthropic/claude-fable-5.2`（Claude Fable 5.2） | Anthropic | 2026-11-09 | 34 天 | $8 | $40 | 疑似旗舰 |
| `anthropic/claude-mythos-5.2`（Claude Mythos 5.2） | Anthropic | 2026-11-09 | 35 天 | $8 | $40 | 疑似旗舰 |
| `anthropic/claude-mythos-5`（Claude Mythos 5） | Anthropic | 2026-10-29 | 46 天 | $10 | $50 | 疑似旗舰 |
| `anthropic/claude-mythos-5.1`（Claude Mythos 5.1） | Anthropic | 2026-10-29 | 46 天 | $10 | $50 | 疑似旗舰 |
| `openai/gpt-5.6-cyber`（GPT-5.6 Cyber） | OpenAI | 2026-10-29 | 46 天 | $12.5 | $75 | 疑似旗舰 |
| `openai/gpt-6.3-astra`（GPT-6.3 Astra） | OpenAI | 2026-12-11 | 3 天 | $8 | $40 | 新增档位 |
| `openai/gpt-6.2-astra-pro`（GPT-6.2 Astra Pro） | OpenAI | 2026-11-17 | 26 天 | $8 | $40 | 新增档位 |
| `openai/gpt-6.2-sol-pro`（GPT-6.2 Sol Pro） | OpenAI | 2026-11-17 | 26 天 | $2 | $10 | 新增档位 |
| `openai/gpt-6.1-terra-pro`（GPT-6.1 Terra Pro） | OpenAI | 2026-10-26 | 48 天 | $1 | $5 | 新增档位 |

<details><summary>待登记 YAML（粘贴到 <code>config/new_models.yml</code>）</summary>

```yaml
models:
  - canonical: Pixtral Large 2502
    family: Mistral
    region: overseas
    status: tracking
    priority: high
    aliases: [Pixtral Large 2502, pixtral-large-2502, mistralai/pixtral-large-2502]
    note: 雷达自动发现（OpenRouter 2026-11-20 上架，$2/$6）；确认后补官网抓取/白名单并转 active
  - canonical: Qwen4 Max
    family: 通义千问
    region: domestic
    status: tracking
    priority: high
    aliases: [Qwen4 Max, qwen4-max, qwen/qwen4-max]
    note: 雷达自动发现（OpenRouter 2026-11-16 上架，$1.425/$4.275）；确认后补官网抓取/白名单并转 active
  - canonical: Claude Fable 5.2
    family: Anthropic
    region: overseas
    status: tracking
    priority: high
    aliases: [Claude Fable 5.2, claude-fable-5.2, anthropic/claude-fable-5.2]
    note: 雷达自动发现（OpenRouter 2026-11-09 上架，$8/$40）；确认后补官网抓取/白名单并转 active
  - canonical: Claude Mythos 5.2
    family: Anthropic
    region: overseas
    status: tracking
    priority: high
    aliases: [Claude Mythos 5.2, claude-mythos-5.2, anthropic/claude-mythos-5.2]
    note: 雷达自动发现（OpenRouter 2026-11-09 上架，$8/$40）；确认后补官网抓取/白名单并转 active
  - canonical: Claude Mythos 5
    family: Anthropic
    region: overseas
    status: tracking
    priority: high
    aliases: [Claude Mythos 5, claude-mythos-5, anthropic/claude-mythos-5]
    note: 雷达自动发现（OpenRouter 2026-10-29 上架，$10/$50）；确认后补官网抓取/白名单并转 active
  - canonical: Claude Mythos 5.1
    family: Anthropic
    region: overseas
    status: tracking
    priority: high
    aliases: [Claude Mythos 5.1, claude-mythos-5.1, anthropic/claude-mythos-5.1]
    note: 雷达自动发现（OpenRouter 2026-10-29 上架，$10/$50）；确认后补官网抓取/白名单并转 active
  - canonical: GPT-5.6 Cyber
    family: OpenAI
    region: overseas
    status: tracking
    priority: high
    aliases: [GPT-5.6 Cyber, gpt-5.6-cyber, openai/gpt-5.6-cyber]
    note: 雷达自动发现（OpenRouter 2026-10-29 上架，$12.5/$75）；确认后补官网抓取/白名单并转 active
```

</details>
