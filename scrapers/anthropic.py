"""Anthropic 官网（platform.claude.com，USD）模型定价解析器。

数据源：https://platform.claude.com/docs/en/about-claude/pricing
（原 docs.anthropic.com 会 301 到此地址。）

页面主定价表有两代结构，本解析器同时兼容：

1. 旧版（6 列平铺）：Model | Base Input | 5m Cache Writes |
   1h Cache Writes | Cache Hits & Refreshes | Output
2. 新版（两级表头 + rowspan 双档）：
   第一行 Model | Base tokens | Prompt caching
   第二行 Name | Input | Output | 5m writes | 1h writes | Hits and refreshes

价格格式「$5 / MTok」，单位 USD / 百万 tokens。

收录策略：
- 只取 5m 缓存写入档（1h 档价格 2× input，场景少见，不入库；列仍解析但丢弃）。
- cache_write = 5m Cache Writes；cache_hit = Cache Hits & Refreshes。
- 多档位单元格（如 Haiku 5.5 按 100K 上下文分档）取基准档 prices[0]。
- 已退役模型（页面  标记 / retired 字样）与限量供应（ 标记，
  如 Mythos）不收录；避免把非公开售卖模型塞进站点。
- 新品识别：官网 ``data-featured`` 行，或不在旧白名单中的新 Claude 型号，
  打 ``official_featured: True``，并自动构造 ``openrouter_id``
  （``Claude Opus 5.6`` → ``anthropic/claude-opus-5.6``），
  供 ``core.auto_register`` 以官网价自动登记。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from parsel import Selector

from scrapers.base import BaseScraper

# 历史特例映射（新型号按名称自动构造 slug，无需手工维护）
_MODEL_OR_ID: Dict[str, str] = {
    "Claude Fable 5": "anthropic/claude-fable-5",
    "Claude Opus 5": "anthropic/claude-opus-5",
    "Claude Opus 4.8": "anthropic/claude-opus-4.8",
    "Claude Opus 4.7": "anthropic/claude-opus-4.7",
    "Claude Opus 4.6": "anthropic/claude-opus-4.6",
    "Claude Opus 4.5": "anthropic/claude-opus-4.5",
    "Claude Sonnet 5": "anthropic/claude-sonnet-5",
    "Claude Sonnet 4.6": "anthropic/claude-sonnet-4.6",
    "Claude Sonnet 4.5": "anthropic/claude-sonnet-4.5",
    "Claude Haiku 4.5": "anthropic/claude-haiku-4.5",
}

# 「$5 / MTok」/「$0.50 / MTok」→ 5.0 / 0.5
_PRICE_RE = re.compile(r"\$([\d,.]+)")
# 官网图标字体私有区字符（ 限量、 退役）
_PUA_RE = re.compile(r"[\ue000-\uf8ff]")
_VER_TAIL_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)+)[A-Za-z]*$")

# 主定价表表头特征：两代结构均含 base / hits / output，5m 写入列名有两种写法
_HEADER_KEYS = ("base", "hits", "output")
_WRITE_KEYS = ("5m writes", "5m cache writes")

# 官网图标字体标记
_MARK_LIMITED = "\ue0a1"
_MARK_RETIRED = "\ue0f0"


def _price(cell: str) -> Optional[float]:
    """「$5 / MTok」→ 5.0；无价格（'—' 等）→ None。"""
    m = _PRICE_RE.search(cell or "")
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def _or_id(display: str) -> Optional[str]:
    """显示名 → OpenRouter id；不能构造时返回 None。"""
    if display in _MODEL_OR_ID:
        return _MODEL_OR_ID[display]
    if not display.startswith("Claude "):
        return None
    slug = display[len("Claude "):].strip().lower().replace(" ", "-")
    if not re.fullmatch(r"[a-z0-9.\-]+", slug):
        return None
    return f"anthropic/claude-{slug}"


def _display_name(row: Any, cell_text: str) -> Optional[str]:
    """从首单元格提取模型显示名，剥离描述文案与图标字符。

    新版官网把描述紧贴型号（如 ``Claude Fable 5.2For demanding...``），
    旧版则是纯文本 ``Claude Opus 4.8``。按词解析到版本号即止，保证
    ``4.8`` 不被截成 ``4``、``5.2For`` 不带上描述。
    """
    text = _PUA_RE.sub("", cell_text or "")
    links = [a.xpath("string(.)").get(default="").strip() for a in row.css("td:first-child a")]
    for link in links:
        link = _PUA_RE.sub("", link).strip()
        if link.startswith("Claude "):
            return link
    text = re.sub(r"\s*\([^)]*\)\s*$", "", text).strip()
    parts: List[str] = []
    for tok in text.split():
        if re.fullmatch(r"[A-Za-z]+", tok):
            parts.append(tok)
            continue
        if re.fullmatch(r"[0-9]+", tok):
            parts.append(tok)
            break
        m = _VER_TAIL_RE.match(tok)
        if m:
            parts.append(m.group(1))
            break
        break
    if len(parts) >= 3 and parts[0] == "Claude" and any(re.search(r"\d", p) for p in parts[2:]):
        return " ".join(parts)
    return None


class AnthropicScraper(BaseScraper):
    """解析 platform.claude.com 官方定价页（USD）。"""

    def parse(self, html: str) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        sel = Selector(text=html)
        table = self._find_main_table(sel)
        if table is None:
            return records

        rows = table.css("tr")
        # 新版两级表头：第 2 行给出精确列序；旧版单行表头按固定列序
        header2 = [
            " ".join(c.xpath("string(.)").get(default="").strip().lower().split())
            for c in rows[1].css("td,th")
        ] if len(rows) > 1 else []
        new_layout = "name" in header2 and "input" in header2

        for row in rows[1:]:
            cells = [
                c.xpath("string(.)").get(default="").strip()
                for c in row.css("td,th")
            ]
            # 新版第二行表头 / 分组行 / rowspan 续档行都不足 6 列
            if len(cells) < 6:
                continue
            if cells[0].lower() in ("name", "model"):
                continue
            raw_first = cells[0]
            # 退役（）与限量供应（，如 Mythos）不收录
            if _MARK_RETIRED in raw_first or _MARK_LIMITED in raw_first:
                continue
            if "retired" in raw_first.lower() or "limited availability" in raw_first.lower():
                continue
            display = _display_name(row, raw_first)
            if display is None:
                continue
            or_id = _or_id(display)
            if or_id is None:
                continue

            if new_layout:
                # Name | Input | Output | 5m writes | 1h writes | Hits and refreshes
                inp = _price(cells[1])
                out = _price(cells[2])
                cwrite = _price(cells[3])
                chit = _price(cells[5])
            else:
                # Model | Base Input | 5m Writes | 1h Writes | Cache Hits | Output
                inp = _price(cells[1])
                cwrite = _price(cells[2])
                chit = _price(cells[4])
                out = _price(cells[5])
            if inp is None and out is None:
                continue
            rec = self._rec(
                model_raw=display,
                input=inp,
                output=out,
                cache_hit=chit,
                cache_write=cwrite,
                context="200K",
                condition=None,
            )
            rec["openrouter_id"] = or_id
            # 官网主推/新上架行（data-featured 或旧白名单未收录的新品）
            rec["official_featured"] = bool(
                row.xpath("@data-featured") or display not in _MODEL_OR_ID
            )
            records.append(rec)
        return records

    @staticmethod
    def _find_main_table(sel: Selector):
        """定位主定价表：前两行表头同时含 base / 5m writes / hits / output。"""
        for table in sel.css("table"):
            parts = []
            for tr in table.css("tr")[:2]:
                for c in tr.css("td,th"):
                    parts.extend(c.xpath("string(.)").get(default="").strip().lower().split())
            header = " ".join(parts)
            if all(k in header for k in _HEADER_KEYS) and any(k in header for k in _WRITE_KEYS):
                return table
        return None
