# AGENTS.md — token 定价项目约定

## 红线

1. **不要手改 `site/index.html`**：一律改 `core/site.py` 再 `build_site`。
2. ModelMesh 展示名永远是 **胜算云**，内部 id 仍为 `modelmesh`。
3. 海外主力列表保持「热门精简」，**GPT-4o 必须在榜**；不要批量塞 mini/nano/lite。
4. **只抓官方原厂价**（2026-12-23 用户拍板）：`openrouter` 与 `modelmesh`（胜算云）在 `sources.yml` 中 `enabled: false`，禁止恢复抓取；`config/openrouter.yml` 白名单仅保留作「官方模型 id → canonical」映射，不再抓 OpenRouter、不再跑 `openrouter_verify`。新模型以官网解析器 + `auto_register.register_official_models` 自动登记。
5. 官网小字的优惠截止日由 `scrapers/gemini.py` 附 `promo_until`/`promo_after`，`core/promo_watch.py` 在 ≤30 天时产出调价提醒，禁止静默忽略。

## 常用命令

```bash
.venv\Scripts\python.exe main.py --dry-run
.venv\Scripts\python.exe -c "from core.site import build_site; print(build_site('data'))"
.venv\Scripts\python.exe -c "from core import promo_watch; print(promo_watch.scan([]))"
```

## 配置入口

| 文件 | 用途 |
|------|------|
| config/sources.yml | 数据源 |
| config/models.yml | 国内匹配别名 |
| config/openrouter.yml | 官方模型 id → canonical 映射（不再抓 OpenRouter） |
| config/new_models.yml | 新品监听 |

## 模块地图

- scrapers/* — 解析器
- core/site.py — 站点
- core/audit.py — 全源核对
- core/openrouter_verify.py — OpenRouter 专用验证
- main.py — 编排

详细：docs/architecture.md
