"""Kimi 开放平台 Token 定价解析器。

定价页（2026-12 改版后合并为 https://platform.kimi.com/docs/pricing/chat 单页）：
- 页面含多张 <table>（K3 系列表、K2 系列表）。
- K3 表首行是合并分组表头「模型 | 基础 tokens | 上下文缓存」，第二行才是列名：
  「名称 | 输入 | 输出 | 缓存命中 | 缓存写入（5min） | 缓存写入（1h）」。
- K2 表列名为「名称 | 输入 | 输出 | 缓存命中」。
- 旧版子页（chat-k3 / chat-k26 等）为单层表头：
  「模型 | 计费单位 | 输入价格（缓存命中） | 输入价格（缓存未命中） | 输出价格 | 上下文窗口」。

兼容中英文表头与上述版式：按表头关键词定位列，价格单元格形如「¥13.00 / MTok」
或「¥1.10」，取首个金额数字；缓存命中只取「缓存命中 / Cache Hit」列（不与缓存写入混淆）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from scrapers.base import BaseScraper, clean_price

_MODEL_EXACT = {"名称", "模型", "model", "model name", "name"}
_OUT_EXACT = {"输出", "output"}


def _header_cells(row: Any) -> List[str]:
    return [
        " ".join(c.xpath("string(.)").get(default="").split())
        for c in row.css("td,th")
    ]


def _find_col(header: List[str], exact: set, contains: tuple, exclude: tuple = ()) -> int:
    for i, h in enumerate(header):
        hl = h.lower()
        if hl in exact or h in exact:
            return i
    for i, h in enumerate(header):
        hl = h.lower()
        if any(k in h or k in hl for k in contains) and not any(k in h or k in hl for k in exclude):
            return i
    return -1


def _locate_columns(header: List[str]) -> Optional[Dict[str, int]]:
    i_model = _find_col(header, _MODEL_EXACT, ("模型", "model"))
    i_output = _find_col(header, _OUT_EXACT, ("输出价格", "output price"), exclude=("缓存", "cache"))
    if i_output < 0:
        for i, h in enumerate(header):
            if ("输出" in h or "output" in h.lower()) and ("缓存" not in h and "cache" not in h.lower()):
                i_output = i
                break
    i_input = _find_col(header, set(), ("缓存未命中", "cache miss", "cache_miss"))
    if i_input < 0:
        i_input = _find_col(header, {"输入", "input"}, ("输入价格", "input price"), exclude=("缓存", "cache"))
    if i_input < 0:
        i_input = _find_col(header, set(), ("输入", "input"), exclude=("缓存", "cache"))
    if i_model < 0 or i_input < 0 or i_output < 0:
        return None
    i_cache = _find_col(header, set(), ("缓存命中", "cache hit", "cache_hit", "cached input"))
    i_ctx = _find_col(header, set(), ("上下文", "context window", "context"))
    return {
        "model": i_model,
        "input": i_input,
        "output": i_output,
        "cache": i_cache,
        "ctx": i_ctx,
    }


class KimiScraper(BaseScraper):
    """解析 Kimi 平台模型价格表（单页多表 / 旧版多 URL 单表均可）。"""

    def parse(self, html: str) -> List[Dict[str, Any]]:
        from parsel import Selector

        sel = Selector(text=html)
        records: List[Dict[str, Any]] = []
        seen: set = set()

        for table in sel.css("table"):
            rows = table.css("tr")
            if len(rows) < 2:
                continue
            header_idx = -1
            cols: Optional[Dict[str, int]] = None
            for r_idx in range(min(4, len(rows))):
                found = _locate_columns(_header_cells(rows[r_idx]))
                if found is not None:
                    header_idx = r_idx
                    cols = found
                    break
            if cols is None or header_idx < 0:
                continue

            for row in rows[header_idx + 1:]:
                cells = [
                    " ".join(c.xpath("string(.)").get(default="").split())
                    for c in row.css("td,th")
                ]
                max_idx = max(cols["model"], cols["input"], cols["output"])
                if len(cells) <= max_idx:
                    continue
                model = cells[cols["model"]].strip()
                if not model or model.lower() in _MODEL_EXACT or model in seen:
                    continue
                seen.add(model)
                rec = self._rec(
                    model_raw=model,
                    input=clean_price(cells[cols["input"]]),
                    output=clean_price(cells[cols["output"]]),
                    cache_hit=clean_price(cells[cols["cache"]]) if 0 <= cols["cache"] < len(cells) else None,
                    context=cells[cols["ctx"]].strip() if 0 <= cols["ctx"] < len(cells) else None,
                    condition=None,
                )
                records.append(rec)
        return records
