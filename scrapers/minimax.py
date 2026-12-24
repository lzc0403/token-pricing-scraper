"""MiniMax 开放平台 Token 定价解析器（CNY）。

2026-12 官网改版：定价页跳转至
https://platform.minimax.cn/docs/pricing/overview?tab=api-enterprise
语言模型价格回归标准 <table>（表头「模型 | 输入价格 | 输出价格 | 缓存读取」，单位元/百万 tokens）：
- 「官方模型」表：MiniMax-M4（5/20，缓存 0.3）、MiniMax-M3.1-Flash（1/4，缓存 0.1）等，
  高速版 MiniMax-M4-Highspeed 与内部模型 MiniMax-Internal-Model 不并入标准型号；
- M3 表：模型格形如「MiniMax-M3≤ 512k 输入 tokens 永久五折」，价格格含划线原价 + 实价
  两个数字（如「4.20 2.10」）→ 取最后一个数字即折后实价，基础档 2.1 / 8.4 / 0.42。
- 同名同档位只保留首次出现（标准服务表在前，避免被后续「优先」加价表覆盖）。

兼容旧版 CSS-grid 卡片行（fixtures / 历史快照回退分支）。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from scrapers.base import BaseScraper

_MODEL_RE = re.compile(r"^\s*(MiniMax-M\d+(?:\.\d+)?(?:-Flash)?)(?=\s|≤|＜|>|＞|$)")


def _cell_text(cell: Any) -> str:
    return " ".join(cell.xpath("string(.)").get(default="").split())


def _last_num(text: str) -> Optional[float]:
    nums = re.findall(r"\d+(?:\.\d+)?", text or "")
    return float(nums[-1]) if nums else None


class MinimaxScraper(BaseScraper):
    """解析 MiniMax 语言模型价格表 / 网格。"""

    def parse(self, html: str) -> List[Dict[str, Any]]:
        from parsel import Selector

        sel = Selector(text=html)
        records = self._parse_tables(sel)
        if records:
            return records
        return self._parse_legacy_grid(sel)

    def _parse_tables(self, sel: Any) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        seen: set = set()
        for table in sel.css("table"):
            rows = table.css("tr")
            if len(rows) < 2:
                continue
            header = [_cell_text(c) for c in rows[0].css("td,th")]
            hj = " ".join(header)
            if "输入价格" not in hj or "输出价格" not in hj:
                continue
            i_model = i_in = i_out = i_cache = -1
            for idx, h in enumerate(header):
                if h.startswith("模型") or "模型名称" in h:
                    if i_model < 0:
                        i_model = idx
                elif "输入价格" in h and i_in < 0:
                    i_in = idx
                elif "输出价格" in h and i_out < 0:
                    i_out = idx
                elif ("缓存读取" in h or "缓存命中" in h) and i_cache < 0:
                    i_cache = idx
            if min(i_model, i_in, i_out) < 0:
                continue

            for row in rows[1:]:
                cells = row.css("td,th")
                if len(cells) <= max(i_model, i_in, i_out):
                    continue
                raw_name = _cell_text(cells[i_model])
                m = _MODEL_RE.match(raw_name)
                if not m:
                    continue
                model = m.group(1)
                if "≤" in raw_name or "＜" in raw_name:
                    cond = "输入 ≤ 512K"
                elif ">" in raw_name or "＞" in raw_name:
                    cond = "输入 512K – 1M"
                else:
                    cond = None
                key = (model, cond)
                if key in seen:
                    continue
                inp = _last_num(_cell_text(cells[i_in]))
                out = _last_num(_cell_text(cells[i_out]))
                cache = _last_num(_cell_text(cells[i_cache])) if 0 <= i_cache < len(cells) else None
                if inp is None and out is None:
                    continue
                seen.add(key)
                records.append(
                    self._rec(
                        model_raw=model,
                        input=inp,
                        output=out,
                        cache_hit=cache,
                        context="1M",
                        condition=cond,
                    )
                )
        return records

    def _parse_legacy_grid(self, sel: Any) -> List[Dict[str, Any]]:
        rows = sel.css("div.grid.items-baseline.py-3, div.grid.items-center.py-4")
        records: List[Dict[str, Any]] = []
        for row in rows:
            kids = row.xpath("./div")
            if len(kids) < 4:
                continue
            name_span = kids[0].xpath(".//span[1]/text()").get(default="").strip()
            if name_span:
                model = name_span.split()[0]
            else:
                raw_name = kids[0].xpath("string(.)").get(default="").strip()
                model = raw_name.split()[0] if raw_name else ""
            if not model:
                continue
            ctx_badge = kids[0].xpath(".//span[contains(., '上下文')]/text()").get(default="").strip()
            context = None
            if ctx_badge:
                m = re.search(r"上下文\s*([\d.K~≤\s]+)", ctx_badge)
                if m:
                    context = m.group(1).replace(" ", "")
            prices: List[Optional[float]] = []
            for cell in kids[1:]:
                txt = cell.xpath("string(.)").get(default="")
                nums = re.findall(r"[\d.]+", txt)
                prices.append(float(nums[-1]) if nums else None)
            inp = prices[0] if len(prices) > 0 else None
            out = prices[1] if len(prices) > 1 else None
            cache = prices[2] if len(prices) > 2 else None
            if inp is None and out is None:
                continue
            records.append(
                self._rec(
                    model_raw=model,
                    input=inp,
                    output=out,
                    cache_hit=cache,
                    context=context,
                    condition=None,
                )
            )
        return records
