"""Google Gemini 官网（ai.google.dev → aistudio.google.com，USD）定价解析器。

数据源：https://ai.google.dev/gemini-api/docs/pricing
（301 到 https://aistudio.google.com/docs/pricing，页面为 Markdown 渲染的静态 HTML。）

页面有两代结构，本解析器同时兼容：

1. 旧版：每个模型一个 <h2>，档位 <h3>（Standard / Batch / ...），下接 <table>；
2. 新版：无 <h1>~<h4> 标签，模型标题以纯文本 ``## Gemini 3.8 Flash {#gemini-3.8-flash}``
   出现，其后第一张 <table> 即 Standard 档。

收录口径（2026-12 更新）：Gemini 4 在册四代号（Carbon / Neon / Helium / Hydrogen，
Argon 已弃用不收录）+ 3.8 / 3.7 / 3.6 Flash。
官网 2026-12 已移除 3.7 Flash 条目，保留映射以便回归时自动恢复，不编造价格。

促销价陷阱：Paid Tier 单元格形如

    "$0.75 through December 31, 2026. $1.50 starting January 1, 2027."

即「促销价 through <日期>. 标准价 starting <日期>.」。解析规则：取**当前生效**
的价格——若存在 `through <日期>` 且该日期晚于今天，取促销价；否则取标准价。
同时把 ``promo_until`` / ``promo_after`` 附到记录上，供 ``core.promo_watch``
在促销临近到期或已到期时发出调价提醒。
"""

from __future__ import annotations

import html as _html
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from parsel import Selector

from scrapers.base import BaseScraper

# h2 / Markdown 标题 → OpenRouter id（白名单通道用）。仅收录站内在册文本模型。
# Gemini 4 系列官网采用代号命名（Carbon/Neon/Helium/Hydrogen）：
# - gemini-4-argon 已于 2026-12-15 弃用并路由至 gemini-4-carbon，不再单列收录
# - Gemini Helium 官方模型 ID 为 gemini-helium（无 4- 前缀）
_MODEL_OR_ID: Dict[str, str] = {
    "Gemini Carbon": "google/gemini-4-carbon",
    "Gemini Neon": "google/gemini-4-neon",
    "Gemini Helium": "google/gemini-helium",
    "Gemini Hydrogen": "google/gemini-4-hydrogen",
    "Gemini 3.8 Flash": "google/gemini-3.8-flash",
    "Gemini 3.7 Flash": "google/gemini-3.7-flash",
    "Gemini 3.6 Flash": "google/gemini-3.6-flash",
}

# 新版页面 Markdown 标题（无 h2 标签）：## Gemini 3.8 Flash {#gemini-3.8-flash}
_MD_HEADING_RE = re.compile(r"##\s+(Gemini [^\n{]+?)\s*\{#([^}]+)\}")

_PRICE_RE = re.compile(r"\$([\d,.]+)")
# 「$0.75 through December 31, 2026.」促销段
_PROMO_RE = re.compile(
    r"\$([\d,.]+)\s+through\s+([A-Z][a-z]+ \d{1,2}, \d{4})", re.I
)
# 「$1.50 starting January 1, 2027.」促销到期后的标准价
_PROMO_AFTER_RE = re.compile(
    r"\$([\d,.]+)\s+starting\s+([A-Z][a-z]+ \d{1,2}, \d{4})", re.I
)
# 缓存存储价：「$0.50 / 1,000,000 tokens per hour (storage price) ...」
# 单位按小时计费，与按 token 计价的输入/输出/缓存读取不是同一维度。
_STORAGE_PRICE_RE = re.compile(r"\$([\d,.]+)\s*/\s*1,000,000\s*tokens per hour", re.I)
_STORAGE_THROUGH_RE = re.compile(r"through\s+([A-Z][a-z]+ \d{1,2}, \d{4})", re.I)


def _parse_date(text: str) -> Optional[date]:
    try:
        return datetime.strptime(text, "%B %d, %Y").date()
    except ValueError:
        return None


def _promo_info(cell: str) -> Optional[Dict[str, Any]]:
    """提取单元格内「促销价 through <截止日> / 标准价 starting <生效日>」。"""
    text = cell or ""
    m = _PROMO_RE.search(text)
    if not m:
        return None
    until = _parse_date(m.group(2))
    if until is None:
        return None
    after = _PROMO_AFTER_RE.search(text)
    after_date = _parse_date(after.group(2)) if after else None
    return {
        "promo_price": float(m.group(1).replace(",", "")),
        "until": until.isoformat(),
        "after_price": float(after.group(1).replace(",", "")) if after else None,
        "after_date": (after_date or until + timedelta(days=1)).isoformat(),
    }


def _effective_price(cell: str) -> Optional[float]:
    """从 Paid Tier 单元格取当前生效价（处理促销期文本）。

    - 无促销段：取单元格内**第一个**价格，即「基准档」。官网把更高档位
      写在后面，例如
        * Gemini 2.5 Pro：$1.25（≤200k）在前、$2.50（>200k）在后
        * Gemini 2.5 Flash：$0.30（文本/图像/视频）在前、$1.00（音频）在后
      若误取最后一个会抓成「长上下文档」或「音频档」，导致同一行
      输入/输出/缓存来自不同档位（历史 bug：2.5 Pro 曾出现
      input=2.5(>200k) 与 cache=0.125(≤200k) 的混搭；2.5 Flash 曾把
      输入价抓成音频档 $1.00）。
    """
    text = (cell or "").strip()
    if not text:
        return None
    prices = [float(x.replace(",", "")) for x in _PRICE_RE.findall(text)]
    if not prices:
        return None
    promo = _promo_info(text)
    if promo:
        if date.today().isoformat() <= promo["until"]:
            return promo["promo_price"]
        return promo["after_price"] if promo["after_price"] is not None else prices[-1]
    return prices[0]


def _cache_hit_price(cell: str) -> Optional[float]:
    """取缓存读取价（排除同单元格内的按小时存储价）。"""
    text = cell or ""
    # 存储价以「$N / 1,000,000 tokens per hour」开头，先截掉
    idx = _STORAGE_PRICE_RE.search(text)
    head = text[: idx.start()] if idx else text
    promo = _promo_info(head)
    if promo:
        return promo["promo_price"] if date.today().isoformat() <= promo["until"] else promo["after_price"]
    m = _PRICE_RE.search(head)
    return float(m.group(1).replace(",", "")) if m else None


def _storage_price(cell: str) -> Optional[float]:
    """从 Context caching 单元格提取**缓存存储价**（USD / 1M tokens / 小时）。

    官网把「缓存读取价」与「缓存存储价」写在同一格，例如：

        $0.075 through December 31, 2026.$0.15 starting January 1, 2027.
        $0.50 / 1,000,000 tokens per hour (storage price) through December 31, 2026.
        $1.00 / 1,000,000 tokens per hour (storage price) starting January 1, 2027.

    存储价同样带促销期，按日期取当前生效值（未过期取促销价，已过期取末值）。
    单位与 token 单价不同（按小时计费），因此不与 cache_hit/cache_write 混用。
    """
    text = cell or ""
    hits: List[tuple] = []
    for m in _STORAGE_PRICE_RE.finditer(text):
        try:
            price = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        tail = text[m.end() : m.end() + 120]
        dm = _STORAGE_THROUGH_RE.search(tail)
        until = _parse_date(dm.group(1)) if dm else None
        hits.append((price, until))
    if not hits:
        return None
    today = date.today()
    for price, until in hits:
        if until is not None and today <= until:
            return price
    return hits[-1][0]


def _storage_promo_info(cell: str) -> Optional[Dict[str, Any]]:
    """提取缓存存储价的促销截止日与到期后标准价。"""
    text = cell or ""
    m = _STORAGE_PRICE_RE.search(text)
    if not m:
        return None
    tail = text[m.end() : m.end() + 160]
    dm = _STORAGE_THROUGH_RE.search(tail)
    if not dm:
        return None
    until = _parse_date(dm.group(1))
    if until is None:
        return None
    after = re.search(r"\$([\d,.]+)\s*/\s*1,000,000\s*tokens per hour[^(]*\(storage price\)\s*starting\s+([A-Z][a-z]+ \d{1,2}, \d{4})", tail, re.I)
    after_date = _parse_date(after.group(2)) if after else None
    return {
        "promo_price": float(m.group(1).replace(",", "")),
        "until": until.isoformat(),
        "after_price": float(after.group(1).replace(",", "")) if after else None,
        "after_date": after_date.isoformat() if after_date else "",
    }


class GeminiScraper(BaseScraper):
    """解析 ai.google.dev / aistudio.google.com Gemini API 定价页（USD）。"""

    def parse(self, html: str) -> List[Dict[str, Any]]:
        # Google 会按 UA 返回两种形态：渲染好的 <table>，或转义的 Markdown 文档
        # （&lt;table&gt; ...）。后者先还原实体，避免解析出 0 条。
        if "&lt;table" in html and "<table" not in html:
            html = _html.unescape(html)
        records: List[Dict[str, Any]] = []
        sel = Selector(text=html)
        if sel.css("h2"):
            records.extend(self._parse_heading_layout(sel))
        else:
            records.extend(self._parse_markdown_layout(html))
        return records

    def _parse_heading_layout(self, sel: Selector) -> List[Dict[str, Any]]:
        """旧版：<h2> 模型 + <h3> 档位 + <table>。"""
        records: List[Dict[str, Any]] = []
        body = sel.css("main") or sel.css("body") or sel
        self._cur_model: Optional[str] = None
        self._in_standard = True
        for node in body.css("h2, h3, table"):
            tag = node.root.tag
            if tag == "h2":
                self._cur_model = node.xpath("string(.)").get(default="").strip()
                self._in_standard = True
            elif tag == "h3":
                level = node.xpath("string(.)").get(default="").strip().lower()
                self._in_standard = level == "standard"
            elif tag == "table" and self._cur_model in _MODEL_OR_ID and self._in_standard:
                rec = self._parse_model_table(node, str(self._cur_model or ""))
                if rec is not None:
                    records.append(rec)
                    self._cur_model = None
        return records

    def _parse_markdown_layout(self, html: str) -> List[Dict[str, Any]]:
        """新版：Markdown 标题 ``## Gemini X {#anchor}`` + 后续首张表。"""
        records: List[Dict[str, Any]] = []
        heads = list(_MD_HEADING_RE.finditer(html))
        for i, m in enumerate(heads):
            model = m.group(1).strip()
            if model not in _MODEL_OR_ID:
                continue
            end = heads[i + 1].start() if i + 1 < len(heads) else len(html)
            frag = Selector(text=html[m.start() : end])
            tables = frag.css("table")
            if not tables:
                continue
            rec = self._parse_model_table(tables[0], model)
            if rec is not None:
                records.append(rec)
        return records

    def _parse_model_table(self, table, model_name: str) -> Optional[Dict[str, Any]]:
        """从单模型 Standard 表提取 input/output/cache_hit 与促销元数据。"""
        inp = out = cache = storage = None
        promo_by_field: Dict[str, Dict[str, Any]] = {}
        for row in table.css("tr"):
            cells = [
                c.xpath("string(.)").get(default="").strip()
                for c in row.css("td,th")
            ]
            if len(cells) < 3:
                continue
            label = cells[0].lower()
            paid = next((c for c in cells[2:] if "$" in c), None)
            if paid is None:
                continue
            if label.startswith("input"):
                inp = _effective_price(paid)
                info = _promo_info(paid)
                if info:
                    promo_by_field["input"] = info
            elif label.startswith("output"):
                out = _effective_price(paid)
                info = _promo_info(paid)
                if info:
                    promo_by_field["output"] = info
            elif "context caching" in label and "storage" not in label:
                cache = _cache_hit_price(paid)
                sm = _STORAGE_PRICE_RE.search(paid)
                head = paid[: sm.start()] if sm else paid
                info = _promo_info(head)
                if info:
                    promo_by_field["cache_hit"] = info
                storage = _storage_price(paid)
                sinfo = _storage_promo_info(paid)
                if sinfo:
                    promo_by_field["cache_storage"] = sinfo
        if inp is None and out is None:
            return None
        rec = self._rec(
            model_raw=model_name,
            input=inp,
            output=out,
            cache_hit=cache,
            context="1M",
            condition=None,
        )
        # Google 只有按小时计费的缓存存储费，单独落 cache_storage，不混入 cache_write。
        rec["cache_storage"] = storage
        rec["openrouter_id"] = _MODEL_OR_ID[model_name]
        if promo_by_field:
            # 同一模型各字段的截止日通常一致；取最早截止日，附逐字段调后价
            rec["promo_until"] = min(v["until"] for v in promo_by_field.values() if v.get("until"))
            rec["promo_after"] = {
                k: v["after_price"] for k, v in promo_by_field.items() if v.get("after_price") is not None
            }
            rec["promo_fields"] = sorted(promo_by_field)
        return rec
