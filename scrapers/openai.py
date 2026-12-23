"""OpenAI 官网（developers.openai.com，USD）模型定价解析器。

数据源（用户指定权威地址）：https://developers.openai.com/zh-Hans/api/docs/pricing

页面价格有两份官方数据源，本解析器同时利用、互为校验：
1. Astro island `TextTokenPricingTables` 的 `props` JSON（含 `tier` 与每行
   `deprecated` 标记，用于剔除退役型号；列布局 4 列含缓存写入、3 列无缓存写入）。
2. `<script type="application/json" data-localized-copy>` 内嵌的官方 Markdown
   全文（与 `pricing.md` 同源），其中 `### Standard pricing data` 第一张表为
   **11 列长短上下文完整表**：

       模型 | 短上下文输入 | 短上下文输出 | 短上下文已缓存输入 |
       短上下文缓存写入（30 分钟） | 短上下文缓存写入（12 小时） |
       长上下文输入 | 长上下文输出 | 长上下文已缓存输入 |
       长上下文缓存写入（30 分钟） | 长上下文缓存写入（12 小时）

   官方口径：输入 Token 数 ≤ 272K 按短上下文费率；> 272K 时该请求**所有输入和
   输出 Token** 均按长上下文费率。官网另有 `.md` 端点（`pricing.md`），
   `parse()` 同样可直接解析 Markdown 文本。

档位与缓存口径：
- 只取 `standard`（标准）档；fast / ultrafast / batch / flex 不混入默认价。
- `cache_write` 统一取「30 分钟缓存写入」档；12 小时档不混用。
- 型号名后缀 `(<272K 上下文长度)` / `(<272K context length)` 一律剥离后映射 canonical。
- 热门精简：剔除 props 标 `deprecated` 的行以及 `mini/nano/lite`；**`gpt-4o` 例外保留**
  （AGENTS.md 红线：GPT-4o 必须在榜）。所有 `official_featured=True` 的新旗舰
  由 `core.auto_register.register_official_models` 自动登记进目录与官方调价监控。
- `gpt-4o` 不进主流卡片目录（`official_featured=False`），只进官网实时价格表。
"""

from __future__ import annotations

import html as _html
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from parsel import Selector

from scrapers.base import BaseScraper

# 兼容中文/英文页面的上下文后缀：(<272K 上下文长度) / (<272K context length)
_CTX_SUFFIX_RE = re.compile(r"\s*\([^)]*(?:272K|context|上下文)[^)]*\)\s*$", re.I)
_MINI_RE = re.compile(r"-(?:mini|nano|lite)(?:-|$)")

_ROWS_JSON_RE = re.compile(
    r'TextTokenPricingTables" renderer-url="[^"]+" props="(.+?)" ssr client=',
    re.S,
)

_COND_SHORT = "短文本 · ≤272K"
_COND_LONG = "长文本 · >272K"

# (input, output, cache_hit, cache_write_30m)
_Tier4 = Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]

# 官网 slug → 历史映射键 / 历史 api_id（仅作内部 canonical 映射与目录对齐，不抓取 OpenRouter）
_OR_ID_OVERRIDE = {
    "gpt-5.6-sol": "openai/gpt-5.6",
}
_API_ID_OVERRIDE = {
    "gpt-5.6-sol": "gpt-5.6",
}

# 官网当前在册主力 slug → (canonical, openrouter_id)。供 Azure OpenAI / Model Garden
# 等云官方渠道对齐同一 canonical 做同模型价差对比（仅收官网在册型号，不含 mini/nano/deprecated）。
SLUG_META: Dict[str, Tuple[str, str]] = {
    "gpt-6.3-astra": ("GPT-6.3 Astra", "openai/gpt-6.3-astra"),
    "gpt-6.2-astra": ("GPT-6.2 Astra", "openai/gpt-6.2-astra"),
    "gpt-6-astra": ("GPT-6 Astra", "openai/gpt-6-astra"),
    "gpt-6.2-sol": ("GPT-6.2 Sol", "openai/gpt-6.2-sol"),
    "gpt-6.1-sol": ("GPT-6.1 Sol", "openai/gpt-6.1-sol"),
    "gpt-6-sol": ("GPT-6 Sol", "openai/gpt-6-sol"),
    "gpt-6.1-terra": ("GPT-6.1 Terra", "openai/gpt-6.1-terra"),
    "gpt-6-luna": ("GPT-6 Luna", "openai/gpt-6-luna"),
    "gpt-5.6-sol": ("GPT-5.6 Sol", "openai/gpt-5.6"),
    "gpt-5.6-terra": ("GPT-5.6 Terra", "openai/gpt-5.6-terra"),
    "gpt-5.6-luna": ("GPT-5.6 Luna", "openai/gpt-5.6-luna"),
    "gpt-5.5-pro": ("GPT-5.5 Pro", "openai/gpt-5.5-pro"),
    "gpt-5.5": ("GPT-5.5", "openai/gpt-5.5"),
    "gpt-5.4-pro": ("GPT-5.4 Pro", "openai/gpt-5.4-pro"),
    "gpt-5.4": ("GPT-5.4", "openai/gpt-5.4"),
    "gpt-5.2-pro": ("GPT-5.2 Pro", "openai/gpt-5.2-pro"),
    "gpt-5.2": ("GPT-5.2", "openai/gpt-5.2"),
    "gpt-4o": ("GPT-4o", "openai/gpt-4o"),
}

# 无长短上下文分档（condition="default"）的 slug；其余在册 slug 均按 ≤272K / >272K 分档。
FLAT_SLUGS = frozenset({"gpt-4o", "gpt-5.2", "gpt-5.2-pro"})


def _canonical_name(slug: str) -> str:
    """gpt-6.3-astra → GPT-6.3 Astra；gpt-5.5-pro → GPT-5.5 Pro；gpt-4o → GPT-4o。"""
    tail = slug[len("gpt-"):] if slug.startswith("gpt-") else slug
    parts = tail.split("-")
    version = parts[0] if parts else tail
    words = " ".join(p[:1].upper() + p[1:] for p in parts[1:] if p)
    return "GPT-" + version + (" " + words if words else "")


def _clean_slug(raw_name: str) -> str:
    return _CTX_SUFFIX_RE.sub("", (raw_name or "").strip()).strip().lower()


def _leaf(v: Any) -> Any:
    """解开 Astro 序列化的 [0, value] / [1, value] 叶节点包装。"""
    if isinstance(v, list) and len(v) >= 2 and isinstance(v[0], int):
        return v[1]
    return v


class OpenaiScraper(BaseScraper):
    """解析 developers.openai.com 官方定价页（USD）。"""

    # ------------------------------------------------------------------ #
    # 入口：同时兼容 HTML 页面与官方 .md 纯文本
    # ------------------------------------------------------------------ #
    def parse(self, html: str) -> List[Dict[str, Any]]:
        md_text = self._extract_markdown(html)
        props_models = self._extract_standard_props(html)

        md_tiers = self._parse_standard_md_tiers(md_text) if md_text else {}
        md_flat = self._parse_standard_md_flat(md_text) if md_text else {}

        ordered_slugs: List[str] = []
        deprecated_map: Dict[str, bool] = {}
        for slug, meta in props_models.items():
            if slug not in ordered_slugs:
                ordered_slugs.append(slug)
            deprecated_map[slug] = bool(meta.get("deprecated"))
        for slug in list(md_tiers.keys()) + list(md_flat.keys()):
            if slug not in ordered_slugs:
                ordered_slugs.append(slug)
                deprecated_map.setdefault(slug, False)

        records: List[Dict[str, Any]] = []
        for slug in ordered_slugs:
            if not slug.startswith("gpt-") or slug.startswith("gpt-oss"):
                continue
            if _MINI_RE.search(slug):
                continue
            # GPT-4o 红线保留；其余 deprecated 行剔除
            is_4o = slug == "gpt-4o"
            if deprecated_map.get(slug, False) and not is_4o:
                continue
            canon = _canonical_name(slug)
            common = {
                "canonical": canon,
                "openrouter_id": _OR_ID_OVERRIDE.get(slug, f"openai/{slug}"),
                "api_id": _API_ID_OVERRIDE.get(slug, slug),
                # GPT-4o 只进实时官方表，不进主流卡片目录（与目录测试约束一致）
                "official_featured": not is_4o,
            }

            if slug in md_tiers:
                short_t, long_t = md_tiers[slug]
                self._emit(records, slug, _COND_SHORT, short_t, common)
                if long_t is not None and (long_t[0] is not None or long_t[1] is not None):
                    self._emit(records, slug, _COND_LONG, long_t, common)
                continue

            if slug in md_flat:
                self._emit(records, slug, "default", md_flat[slug], common)
                continue

            # 兜底：props 有、Markdown 表未覆盖（如页面局部更新），仅写官网实见价
            meta = props_models.get(slug) or {}
            prices = meta.get("prices") or []
            if prices:
                inp = self._to_float(prices[0]) if len(prices) > 0 else None
                ch = self._to_float(prices[1]) if len(prices) > 1 else None
                cw = self._to_float(prices[2]) if len(prices) >= 4 else None
                out = self._to_float(prices[3] if len(prices) >= 4 else prices[2]) if len(prices) >= 3 else None
                has_ctx_label = bool(_CTX_SUFFIX_RE.search(str(meta.get("raw_name") or "")))
                cond = _COND_SHORT if has_ctx_label or slug.startswith("gpt-5.6") else "default"
                self._emit(records, slug, cond, (inp, out, ch, cw), common)

        return records

    def _emit(
        self,
        records: List[Dict[str, Any]],
        slug: str,
        cond: str,
        tier: _Tier4,
        common: Dict[str, Any],
    ) -> None:
        inp, out, ch, cw = tier
        if inp is None and out is None:
            return
        rec = self._rec(
            model_raw=slug,
            input=inp,
            output=out,
            cache_hit=ch,
            cache_write=cw,
            context="1M",
            condition=cond,
        )
        rec.update(common)
        records.append(rec)

    # ------------------------------------------------------------------ #
    # Markdown（data-localized-copy 或 .md）解析
    # ------------------------------------------------------------------ #
    @staticmethod
    def _extract_markdown(text: str) -> str:
        if not text:
            return ""
        stripped = text.lstrip()
        if stripped.startswith("#") and "Standard pricing data" in text and "<html" not in stripped[:200].lower():
            return text
        try:
            sel = Selector(text=text)
        except Exception:
            return ""
        for s in sel.css("script[data-localized-copy]"):
            raw = s.xpath("string(.)").get(default="").strip()
            if not raw:
                continue
            try:
                val = json.loads(raw) if raw.startswith('"') else raw
            except ValueError:
                val = _html.unescape(raw)
            if isinstance(val, str) and "Standard pricing data" in val:
                return val
        return ""

    @staticmethod
    def _standard_section(md: str) -> str:
        m = re.search(r"^###\s+Standard pricing data\s*$", md, re.M)
        if not m:
            return ""
        start = m.end()
        nxt = re.search(r"^###\s+", md[start:], re.M)
        end = start + nxt.start() if nxt else len(md)
        return md[start:end]

    def _md_tables(self, md: str) -> List[List[List[str]]]:
        sec = self._standard_section(md)
        tables: List[List[List[str]]] = []
        cur: List[List[str]] = []
        for line in sec.splitlines():
            s = line.strip()
            if s.startswith("|") and s.endswith("|"):
                cells = [c.strip() for c in s[1:-1].split("|")]
                if all(re.fullmatch(r":?-{2,}:?", c or "") for c in cells):
                    continue
                cur.append(cells)
            elif cur:
                tables.append(cur)
                cur = []
        if cur:
            tables.append(cur)
        return tables

    @staticmethod
    def _price_cell(cell: str) -> Optional[float]:
        s = (cell or "").strip().replace("$", "").replace(",", "")
        if not s or s in ("-", "—", "N/A"):
            return None
        try:
            return float(s)
        except ValueError:
            return None

    def _parse_standard_md_tiers(
        self, md: str
    ) -> Dict[str, Tuple[_Tier4, _Tier4]]:
        """11 列长短上下文表：slug → (short(in,out,ch,cw30), long(in,out,ch,cw30))。"""
        out: Dict[str, Tuple[_Tier4, _Tier4]] = {}
        for t in self._md_tables(md):
            if not t or len(t[0]) < 11:
                continue
            hdr = " ".join(t[0]).lower()
            if "长上下文" not in hdr and "long context" not in hdr:
                continue
            for row in t[1:]:
                if len(row) < 11:
                    continue
                slug = _clean_slug(row[0])
                short_t = (
                    self._price_cell(row[1]),
                    self._price_cell(row[2]),
                    self._price_cell(row[3]),
                    self._price_cell(row[4]),
                )
                long_t = (
                    self._price_cell(row[6]),
                    self._price_cell(row[7]),
                    self._price_cell(row[8]),
                    self._price_cell(row[9]),
                )
                out[slug] = (short_t, long_t)
        return out

    def _parse_standard_md_flat(
        self, md: str
    ) -> Dict[str, _Tier4]:
        """4 列无分档表（模型 | 输入 | 输出 | 缓存输入）：slug → (in, out, ch, None)。"""
        out: Dict[str, _Tier4] = {}
        for t in self._md_tables(md):
            if not t or len(t[0]) != 4:
                continue
            hdr = " ".join(t[0]).lower()
            if "输入" not in hdr and "input" not in hdr:
                continue
            for row in t[1:]:
                if len(row) < 4:
                    continue
                slug = _clean_slug(row[0])
                out[slug] = (
                    self._price_cell(row[1]),
                    self._price_cell(row[2]),
                    self._price_cell(row[3]),
                    None,
                )
        return out

    # ------------------------------------------------------------------ #
    # Props 解析（deprecated 标记 + 兜底短档价格）
    # ------------------------------------------------------------------ #
    def _extract_standard_props(self, html: str) -> Dict[str, Dict[str, Any]]:
        """返回 {clean_slug: {raw_name, prices, deprecated}}，仅 standard 档。"""
        result: Dict[str, Dict[str, Any]] = {}
        props_list: List[Dict[str, Any]] = []

        if "<astro-island" in (html or ""):
            sel = Selector(text=html)
            for isl in sel.css("astro-island"):
                if isl.attrib.get("component-export") != "TextTokenPricingTables":
                    continue
                p = self._decode_props(isl.attrib.get("props") or "")
                if p is not None:
                    props_list.append(p)
        if not props_list and html:
            for m in _ROWS_JSON_RE.finditer(html):
                p = self._decode_props(_html.unescape(m.group(1)))
                if p is not None:
                    props_list.append(p)

        for props in props_list:
            tier_val = _leaf(props.get("tier"))
            if str(tier_val or "").lower() != "standard":
                continue
            for name, prices, deprecated in self._parse_rows_detailed(props.get("rows")):
                slug = _clean_slug(name)
                result.setdefault(slug, {"raw_name": name, "prices": prices, "deprecated": deprecated})
        return result

    @staticmethod
    def _decode_props(raw: str) -> Optional[Dict[str, Any]]:
        try:
            props = json.loads(raw)
        except (json.JSONDecodeError, TypeError, ValueError):
            return None
        if isinstance(props, list):
            if len(props) > 1 and isinstance(props[1], dict):
                props = props[1]
            elif props and isinstance(props[0], dict):
                props = props[0]
        return props if isinstance(props, dict) else None

    @staticmethod
    def _parse_rows_value(rows: Any) -> List[tuple]:
        """兼容旧签名：[(模型名, [价格, ...]), ...]（不含 deprecated 标志）。"""
        return [(name, prices) for name, prices, _ in OpenaiScraper._parse_rows_detailed(rows)]

    @staticmethod
    def _parse_rows_detailed(rows: Any) -> List[Tuple[str, List[Any], bool]]:
        """把 props rows 解析为 [(模型名, 价格列表, 是否 deprecated)]。"""
        out: List[Tuple[str, List[Any], bool]] = []
        if not isinstance(rows, list) or len(rows) < 2:
            return out
        row_list = _leaf(rows)
        if not isinstance(row_list, list):
            return out
        for row in row_list:
            row_val = _leaf(row)
            if not isinstance(row_val, list) or len(row_val) < 2:
                continue
            model_cell = row_val[0]
            price_cells = row_val[1:]
            if not isinstance(model_cell, list) or len(model_cell) < 2:
                continue
            raw_val = model_cell[1]
            model_raw: Optional[str] = None
            deprecated = False
            if isinstance(raw_val, dict):
                label = _leaf(raw_val.get("label"))
                if isinstance(label, str):
                    model_raw = label
                deprecated = bool(_leaf(raw_val.get("deprecated")))
            elif isinstance(raw_val, str):
                model_raw = raw_val
            prices = [_leaf(pc) for pc in price_cells]
            if model_raw:
                out.append((model_raw, prices, deprecated))
        return out

    @staticmethod
    def _to_float(v: Any) -> Optional[float]:
        if isinstance(v, bool):
            return None
        if isinstance(v, (int, float)):
            return float(v)
        if isinstance(v, str):
            s = v.strip().strip("$").replace(",", "")
            try:
                return float(s)
            except ValueError:
                return None
        return None
