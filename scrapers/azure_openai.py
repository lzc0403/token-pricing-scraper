"""Azure OpenAI 官方定价解析器（只取 Global 部署，USD）。

数据源：https://azure.microsoft.com/en-us/pricing/details/azure-openai/

页面特点：
- 表格单元格可见文本是占位符 ``$-``，真实价格写在内嵌 ``<span class="price-data"
  data-amount='{"regional":{"us-east":...,...}}'>`` 的 JSON 属性中（前端 JS 读取后填值），
  因此本解析器直接解析 ``data-amount``，并在 sources.yml 中设 ``tier2_skip: true``
  （静态可见文本核对无法匹配属性内数值）。
- 同一型号按部署类型分行：``Global`` / ``Data Zone``（或 ``Data Zones``）/ ``Regional``，
  价格不同（Data Zone 通常贵 10-20%）。按用户拍板**只收 Global 行**。
- 列分 ``Pricing (1M Tokens)``（标准按 token 计费）、``Flex Pricing``、
  ``Priority Processing``、``Pricing with Batch API``、``Per PTU Hourly pricing`` 等。
  只取第一列标准 token Pricing 列。
- 上下文分档标签在型号名里，写法有四种：
  ``(short context)`` / ``(long context)``、``Short Context`` / ``Long Context``（无括号）、
  ``(<272k context length)`` / ``(>272k context length)``。
- 型号带快照日期后缀（如 ``GPT-4o-2024-1120`` / ``GPT-5 2025-08-07``）时，映射到无日期
  canonical（``GPT-4o`` / ``GPT-5`` 类），同 canonical+condition 取最新日期快照，
  避免旧快照（如 GPT-4o-2024-0513 的 $5/$15）与现价（$2.5/$10）重复或错位。
- 收录口径与 OpenAI 官网在册主力对齐（``scrapers.openai.SLUG_META``）：仅收 18 个主力
  slug，剔除 mini/nano/chat 变体/codex/realtime/audio/image 及已下线代次；
  ``official_featured=False``（云渠道价不触发官网新模型自动登记）。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from lxml import etree, html as lhtml
from parsel import Selector

from scrapers.base import BaseScraper, clean_price
from scrapers.openai import FLAT_SLUGS, SLUG_META, _COND_LONG, _COND_SHORT

_DATE_ISO_RE = re.compile(r"[-\s](20\d{2})-(\d{2})-(\d{2})$")
_DATE_COMPACT_RE = re.compile(r"[-\s](20\d{2})-(\d{4})$")
_GLOBAL_SUFFIX_RE = re.compile(r"\s*-?\s*Global\s*$", re.I)


def _is_price_span(el: Any) -> bool:
    return el.tag == "span" and "price-data" in (el.get("class") or "")


def _cell_price_items(cell_html: str) -> Dict[str, Optional[float]]:
    """按文档顺序提取 `label: <span class=price-data>` 映射，值为 us-east（或首个）区域价。"""
    try:
        root = lhtml.fromstring(cell_html)
    except Exception:
        return {}
    out: Dict[str, Optional[float]] = {}
    label = ""
    depth = 0
    for event, el in etree.iterwalk(root, events=("start", "end")):
        if _is_price_span(el):
            if event == "start":
                key = re.sub(r"\s+", " ", label).strip().rstrip(":").strip().lower()
                label = ""
                val: Optional[float] = None
                try:
                    da = json.loads(el.get("data-amount") or "{}")
                except (ValueError, TypeError):
                    da = {}
                reg = da.get("regional") or da.get("global") or {}
                if isinstance(reg, dict):
                    v = reg.get("us-east")
                    if v is None:
                        v = next((x for x in reg.values() if x is not None), None)
                    if isinstance(v, (int, float)):
                        val = round(float(v), 6)
                elif isinstance(reg, (int, float)):
                    val = round(float(reg), 6)
                out[key] = val
                depth += 1
            else:
                depth = max(0, depth - 1)
                if el.tail and depth == 0:
                    label += el.tail
            continue
        if depth > 0:
            continue
        if event == "start" and el.text:
            label += el.text
        if event == "end" and el is not root and el.tail:
            label += el.tail
    return out


def _pick(items: Dict[str, Optional[float]], keys: Tuple[str, ...]) -> Optional[float]:
    for k in keys:
        if k in items and items[k] is not None:
            return items[k]
    return None


def _norm_name(raw: str) -> Tuple[str, Optional[str], str, Tuple[int, int, int]]:
    """返回 (slug, tier_tag('short'|'long'|None), clean_label, snapshot_date)。"""
    s = _GLOBAL_SUFFIX_RE.sub("", raw).strip()
    date_key: Tuple[int, int, int] = (0, 0, 0)
    m_iso = _DATE_ISO_RE.search(s)
    m_cmp = _DATE_COMPACT_RE.search(s)
    if m_iso:
        date_key = (int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        s = s[: m_iso.start()].strip()
    elif m_cmp:
        ds = m_cmp.group(2)
        date_key = (int(m_cmp.group(1)), int(ds[:2]), int(ds[2:]))
        s = s[: m_cmp.start()].strip()

    tier: Optional[str] = None
    # (short context) / (long context)
    m_ctx = re.search(r"\s*\((short|long)\s+context\)\s*", s, re.I)
    if m_ctx:
        tier = m_ctx.group(1).lower()
        s = (s[: m_ctx.start()] + " " + s[m_ctx.end():]).strip()
    else:
        # (<272k context length) / (>272k context length)
        m_k = re.search(r"\s*\(([<>])272k\s+context\s+length\)\s*", s, re.I)
        if m_k:
            tier = "short" if m_k.group(1) == "<" else "long"
            s = (s[: m_k.start()] + " " + s[m_k.end():]).strip()
        else:
            # Short Context / Long Context（无括号）
            m_nc = re.search(r"\s+(short|long)\s+context\s*$", s, re.I)
            if m_nc:
                tier = m_nc.group(1).lower()
                s = s[: m_nc.start()].strip()

    slug = re.sub(r"\s+", "-", s.strip().lower()).strip("-")
    return slug, tier, s, date_key


class AzureOpenaiScraper(BaseScraper):
    """解析 Azure OpenAI 定价页（仅 Global 部署标准 token 档）。"""

    def parse(self, html: str) -> List[Dict[str, Any]]:
        sel = Selector(text=html or "")
        # (slug, cond) -> (date_key, tier_dict, clean_label)
        best: Dict[Tuple[str, str], Tuple[Tuple[int, int, int], Dict[str, Optional[float]], str]] = {}
        tier_seen: Dict[str, set[str]] = {}

        for table in sel.xpath("//table"):
            rows = table.xpath(".//tr")
            if not rows:
                continue
            headers = [
                re.sub(r"\s+", " ", " ".join(c.xpath(".//text()").getall())).strip()
                for c in rows[0].xpath("./th|./td")
            ]
            if not headers or not headers[0].lower().startswith("model"):
                continue
            # 只取标准 token 计费列：表头含 pricing 与 token，且非 batch/flex/priority/ptu
            pidx: Optional[int] = None
            for i, h in enumerate(headers):
                hl = h.lower()
                if (
                    "pricing" in hl
                    and "token" in hl
                    and not any(k in hl for k in ("batch", "flex", "priority", "ptu", "provisioned"))
                ):
                    pidx = i
                    break
            if pidx is None:
                continue

            # Python 切片跳过表头（切勿用 XPath position()>1，会漏掉 tbody 首行）
            for row in rows[1:]:
                cells = row.xpath("./th|./td")
                if len(cells) <= pidx:
                    continue
                raw_model = re.sub(r"\s+", " ", " ".join(cells[0].xpath(".//text()").getall())).strip()
                if not _GLOBAL_SUFFIX_RE.search(raw_model):
                    continue  # 只看 Global（用户拍板，跳过 Data Zone / Regional）
                slug, tag, clean_label, dkey = _norm_name(raw_model)
                if slug not in SLUG_META:
                    continue
                items = _cell_price_items(cells[pidx].getall()[0])
                inp = _pick(items, ("input", "input tokens"))
                out = _pick(items, ("output", "output tokens"))
                ch = _pick(items, ("cached input", "cached input tokens", "cache hit"))
                cw = _pick(items, ("cache writes (30min)", "cache writes (30 min)", "cache writes"))
                if inp is None and out is None:
                    continue

                canon, or_id = SLUG_META[slug]
                if slug in FLAT_SLUGS:
                    cond = "default"
                elif tag == "long":
                    cond = _COND_LONG
                else:
                    # 显式 short 标签，或无标签但同型号存在长档时作短档；先记短档候选
                    cond = _COND_SHORT
                tier_seen.setdefault(slug, set()).add(cond)
                rec_prices = {"input": inp, "output": out, "cache_hit": ch, "cache_write": cw}
                k = (slug, cond)
                # 同 canonical+condition 保留快照日期最新者
                if k not in best or dkey >= best[k][0]:
                    best[k] = (dkey, rec_prices, clean_label)
                # 无标签行（既非显式 short 也非 long）：若后续无 long，作为单档 default 候选
                if tag is None and slug not in FLAT_SLUGS:
                    k_def = (slug, "default")
                    if k_def not in best or dkey >= best[k_def][0]:
                        best[k_def] = (dkey, dict(rec_prices), clean_label)
                    tier_seen[slug].add("default")

        records: List[Dict[str, Any]] = []
        for slug in SLUG_META:
            canon, or_id = SLUG_META[slug]
            if slug in FLAT_SLUGS:
                entries = [(k[1], best[k]) for k in ((slug, "default"),) if k in best]
            else:
                has_long = (slug, _COND_LONG) in best
                short_entry = best.get((slug, _COND_SHORT))
                # 无 long 且该行原本无标签 → 用 default；有 long 或无标签显式短档 → 短档 condition
                default_entry = best.get((slug, "default"))
                if default_entry is not None and not has_long:
                    entries = [("default", default_entry)]
                else:
                    entries = []
                    if short_entry is not None:
                        entries.append((_COND_SHORT, short_entry))
                    long_entry = best.get((slug, _COND_LONG))
                    if long_entry is not None:
                        if short_entry is not None and long_entry[1] == short_entry[1]:
                            pass  # 长短同价不重复发，避免 DUPLICATE 噪音
                        else:
                            entries.append((_COND_LONG, long_entry))
            for cond, (_dk, prices, label) in entries:
                rec = self._rec(
                    model_raw=label,
                    input=prices["input"],
                    output=prices["output"],
                    cache_hit=prices["cache_hit"],
                    cache_write=prices["cache_write"],
                    context="1M",
                    condition=cond,
                )
                rec.update({
                    "canonical": canon,
                    "openrouter_id": or_id,
                    "official_featured": False,
                    "deployment": "Global",
                })
                records.append(rec)
        return records
