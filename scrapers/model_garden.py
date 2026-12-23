"""Google Cloud Model Garden 定价解析器（USD）。

覆盖两个官方页面（共用同一 parser，按页面内容自动区分）：
1. 主站 ``https://cloud.google.com/model-garden/pricing?hl=en``（Google 自家 Gemini 模型）
   - 分 ``Standard Model`` / ``Priority`` / ``Batch`` 等 Tab，只取 Standard 档 Tab；
   - 行内 ``Region`` 列只取 ``Global``（``Non-global`` 通常贵 10%，不作基准）；
   - 遵守项目 Gemini 收录口径：只保留 ``Gemini 3.8 Flash`` / ``3.7 Flash`` / ``3.6 Flash``；
   - 促销与正式价分成两个模型块，如：
     ``Gemini 3.8 Flash* through December 31, 2026``（$0.75/$3.75）与
     ``Gemini 3.8 Flash Starting January 1, 2027``（$1.50/$7.50）。
     解析器按当前日期选生效块（``through`` 未过期优先取促销块，已过期则取 ``Starting`` 块），
     并附带 ``promo_until`` / ``promo_after`` 供 ``core.promo_watch`` 到期调价提醒。
     注：Gemini 4 Carbon / Argon 的 ``through November 30, 2026`` 块到今天已过期，
     会自动跳过并落到 ``Starting December 1, 2026`` 的生效价。

2. 合作模型页 ``https://cloud.google.com/model-garden/partner-models/pricing?hl=en``
   - Claude / OpenAI 等区域 Tab（Global / US Multi-Region / EU ...）按 ``aria-labelledby``
     精确绑定 tabpanel，**只取 ``Global`` 区域 Tab**（US Multi-Region 等贵 10%，不混入基准）；
   - 无区域 Tab 的模型表（Grok / DeepSeek / Kimi 等）直接取表；
   - 只取 ``Input`` / ``Output`` / ``Cache Hit``(``Cached input (read)``) / ``5m Cache Write``(``Cache write``)
     行，跳过 ``Batch``、``1h Cache Write`` 与工具费表（Web Search / Grounding 等）；
   - canonical 与原厂官网对齐（``Claude Opus 5.6``、``GPT-6.3 Astra`` 等），``condition``
     与官网一致（Claude/Gemini 为 ``None`` 基准档，GPT 为 ``短文本 · ≤272K`` / ``长文本 · >272K``），
     便于 ``core.cloud_compare`` 做「官网 vs Azure vs Model Garden」同模型一对一比价。
   - 云渠道价 ``official_featured=False``，不触发官网新模型自动登记。
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

from parsel import Selector

from scrapers.base import BaseScraper, clean_price
from scrapers.openai import FLAT_SLUGS, SLUG_META, _COND_LONG, _COND_SHORT

_GEMINI_ALLOWED = {
    "Gemini 3.8 Flash": "google/gemini-3.8-flash",
    "Gemini 3.7 Flash": "google/gemini-3.7-flash",
    "Gemini 3.6 Flash": "google/gemini-3.6-flash",
}

_DOMESTIC_PARTNER_PREFIXES = ("DeepSeek", "Kimi", "Qwen", "GLM", "MiniMax")

_THROUGH_RE = re.compile(r"\bthrough\s+([A-Za-z]+\s+\d{1,2},\s+\d{4})", re.I)
_STARTING_RE = re.compile(r"\bstarting\s+([A-Za-z]+\s+\d{1,2},\s+\d{4})", re.I)

# 标准档 tab 标签（主站）
_STD_TAB_LABELS = {"standard", "standard model", "token-based pricing"}


def _parse_date(s: Optional[str]) -> Optional[date]:
    if not s:
        return None
    try:
        return datetime.strptime(re.sub(r"\s+", " ", s.strip()), "%B %d, %Y").date()
    except ValueError:
        return None


def _clean_block_name(raw: str) -> Tuple[str, Optional[date], Optional[date]]:
    """拆出 (基础模型名, through 截止日, starting 生效日)，去除脚注与促销后缀。"""
    promo_end = None
    start_date = None
    m = _THROUGH_RE.search(raw)
    if m:
        promo_end = _parse_date(m.group(1))
    m2 = _STARTING_RE.search(raw)
    if m2:
        start_date = _parse_date(m2.group(1))
    # 截断首个 through / starting 关键词之前的部分作为型号名
    cut = len(raw)
    for pat in (_THROUGH_RE, _STARTING_RE):
        mm = pat.search(raw)
        if mm:
            cut = min(cut, mm.start())
    name = raw[:cut]
    # 去除脚注星号、方括号脚注如 [5]、多余空白
    name = re.sub(r"\[\d+\]", "", name)
    name = re.sub(r"\s+", " ", name).strip(" *\t\r\n")
    return name, promo_end, start_date


def _expand_table(table: Any) -> Tuple[List[str], List[List[str]]]:
    """展开 HTML 表格（含 rowspan/colspan），返回 (表头行, 数据行列表)。

    注意：用 Python 列表切片跳过表头，切勿在 XPath 里写 `.//tr[position()>1]`，
    后者会漏掉 `<tbody>` 内 position()==1 的第一条数据行。
    """
    trs = table.xpath(".//tr")
    grid: Dict[Tuple[int, int], str] = {}
    occupied: set[Tuple[int, int]] = set()

    for r_idx, tr in enumerate(trs):
        col = 0
        cells = tr.xpath("./th|./td")
        for cell in cells:
            while (r_idx, col) in occupied:
                col += 1
            text = re.sub(r"\s+", " ", " ".join(cell.xpath(".//text()").getall())).strip()
            try:
                rs = max(1, int(cell.attrib.get("rowspan", "1")))
            except ValueError:
                rs = 1
            try:
                cs = max(1, int(cell.attrib.get("colspan", "1")))
            except ValueError:
                cs = 1
            for dr in range(rs):
                for dc in range(cs):
                    grid[(r_idx + dr, col + dc)] = text
                    if dr > 0 or dc > 0:
                        occupied.add((r_idx + dr, col + dc))
            col += cs

    if not trs:
        return [], []
    max_col = max((c for (_, c) in grid.keys()), default=-1)
    width = max_col + 1
    all_rows = [[grid.get((r, c), "") for c in range(width)] for r in range(len(trs))]
    # 跳过 <thead> 内多余的空行：找到第一个首列含 Model 的行作为表头
    hdr_idx = 0
    for i, row in enumerate(all_rows[:5]):
        if row and row[0].lower().startswith("model"):
            hdr_idx = i
            break
    return all_rows[hdr_idx], all_rows[hdr_idx + 1:]


def _col_specs(headers: List[str]) -> Dict[str, Any]:
    """识别 model / type / region 列与各价格列的 (档位, 类型)。"""
    model_idx, type_idx, region_idx = 0, None, None
    for i, h in enumerate(headers):
        hl = h.lower()
        if i > 0 and hl in ("type", "token type"):
            type_idx = i
        elif hl == "region":
            region_idx = i
    price_cols: List[Tuple[int, str, str]] = []
    for i, h in enumerate(headers):
        if i in (model_idx, type_idx, region_idx):
            continue
        hl = h.lower()
        if "price" not in hl or "tok/hr" in hl:
            continue
        # 档位：short / long / flat（兼容 `=< 200K` 与 `<= 200K` 写法）
        compact = hl.replace(" ", "")
        if "k" in compact and ">" in compact and "<" not in compact:
            tier = "long"
        elif "k" in compact and ("<" in compact or "=<" in compact):
            tier = "short"
        else:
            tier = "flat"
        if "cache read" in hl or "cached input" in hl or "cache hit" in hl or "cach" in hl and "input" in hl:
            kind = "cache"
        elif "cache write" in hl:
            kind = "write"
        else:
            kind = "value"
        price_cols.append((i, tier, kind))
    return {"model": model_idx, "type": type_idx, "region": region_idx, "prices": price_cols}


def _is_text_input(t: str) -> bool:
    tl = t.lower().strip()
    if tl in ("input", "inputk"):
        return True
    if not tl.startswith("input"):
        return False
    # `Input (text, image, video, audio)` 是文本主输入；`Input: audio` / `Input audio` 排除
    if "audio" in tl and "text" not in tl:
        return False
    return "text" in tl or tl.startswith("input:") and "audio" not in tl


def _is_text_output(t: str) -> bool:
    tl = t.lower().strip()
    if tl == "output":
        return True
    if "output" not in tl:
        return False
    if any(k in tl for k in ("audio", "image", "video")):
        return False
    return "text" in tl or tl == "output text"


def _collect_tiers(rows: List[List[str]], specs: Dict[str, Any]) -> Dict[str, Dict[str, Optional[float]]]:
    """把同一模型块的多行聚合成 short / long / flat 三个档位的四元组。"""
    tiers: Dict[str, Dict[str, Optional[float]]] = {
        "short": {"input": None, "output": None, "cache_hit": None, "cache_write": None},
        "long": {"input": None, "output": None, "cache_hit": None, "cache_write": None},
        "flat": {"input": None, "output": None, "cache_hit": None, "cache_write": None},
    }
    t_idx = specs["type"]
    pcols = specs["prices"]
    for r in rows:
        t = r[t_idx].strip() if t_idx is not None and t_idx < len(r) else ""
        tl = t.lower()
        if not t or "batch" in tl:
            continue
        kind_of_row: Optional[str] = None
        if "cache write" in tl:
            if "1h" in tl:
                continue
            kind_of_row = "write_row"
        elif "cache hit" in tl or "cached input" in tl:
            kind_of_row = "cache_row"
        elif _is_text_input(t):
            kind_of_row = "input"
        elif _is_text_output(t):
            kind_of_row = "output"

        for (ci, tier, kind) in pcols:
            if ci >= len(r):
                continue
            val = clean_price(r[ci])
            if val is None:
                continue
            slot = tiers[tier]
            if kind_of_row == "input" and kind == "value":
                slot["input"] = val
            elif kind_of_row == "output" and kind == "value":
                slot["output"] = val
            elif kind_of_row == "input" and kind == "cache":
                slot["cache_hit"] = val
            elif kind_of_row == "input" and kind == "write":
                slot["cache_write"] = val
            elif kind_of_row == "cache_row" and kind == "value":
                slot["cache_hit"] = val
            elif kind_of_row == "write_row" and kind == "value":
                slot["cache_write"] = val
    return tiers


class ModelGardenScraper(BaseScraper):
    """解析 Model Garden 主站或合作模型定价页（自动识别页面类型）。"""

    def parse(self, html: str) -> List[Dict[str, Any]]:
        sel = Selector(text=html or "")
        url = str(self.source.get("url") or "")
        # 主站也有「Partner models on ...」外链区块，不能据此判合作页；
        # 合作页特征：URL 含 partner-models，或页面存在 Claude 型号 h2 标题。
        has_claude_h2 = bool(sel.xpath('//h2[contains(., "Claude") and contains(., "models")]'))
        is_partner = "partner-models" in url or self.source_id == "model_garden_partner" or has_claude_h2

        # 收集待解析的 (table_selector, 强制区域 or None)
        # 1) 含 tablist 的容器：区域 Tab 组取 Global；标准档 Tab 组取 Standard 第一个 panel
        targets: List[Tuple[Any, Optional[str]]] = []
        seen_table_ids: set[int] = set()

        tablists = sel.xpath("//div[@role='tablist']")
        for tl in tablists:
            container = tl.xpath("..")[0]
            tabs = container.xpath(".//button[@role='tab']")
            panels = container.xpath(".//div[@role='tabpanel']")
            if not tabs or not panels:
                continue
            id_to_label = {
                t.attrib.get("id"): re.sub(r"\s+", " ", " ".join(t.xpath(".//text()").getall())).strip()
                for t in tabs
                if t.attrib.get("id")
            }
            labels_present = list(id_to_label.values())
            is_region_group = "Global" in labels_present
            for panel in panels:
                lbl_id = panel.attrib.get("aria-labelledby")
                label = id_to_label.get(lbl_id or "", "")
                ll = label.lower().strip()
                keep = False
                region_tag: Optional[str] = None
                if is_region_group:
                    if label == "Global":
                        keep = True
                        region_tag = "Global"
                else:
                    if ll in _STD_TAB_LABELS:
                        keep = True
                if not keep:
                    continue
                for table in panel.xpath(".//table"):
                    targets.append((table, region_tag))
                    seen_table_ids.add(id(table.root))

        # 2) 不在任何 tabpanel 内的独立表（排除工具/微调/特征价格表）
        for table in sel.xpath("//table"):
            if id(table.root) in seen_table_ids:
                continue
            if table.xpath("ancestor::div[@role='tabpanel']"):
                continue
            rows = table.xpath(".//tr")
            if not rows:
                continue
            hdr = [re.sub(r"\s+", " ", " ".join(c.xpath(".//text()").getall())).strip() for c in rows[0].xpath("./th|./td")]
            if not hdr or not hdr[0].lower().startswith("model"):
                continue
            hdr_join = " | ".join(h.lower() for h in hdr)
            if "type" not in hdr_join and "token type" not in hdr_join:
                continue  # 排除 Feature/Tool/纯价格单列说明表
            targets.append((table, None))

        # 按 (model_key, cond) 聚合记录
        out_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
        # 主站 Gemini 各基础型号的块缓存：canon -> list of (promo_end, start_date, tier_dict)
        gem_blocks: Dict[str, List[Tuple[Optional[date], Optional[date], Dict[str, Any]]]] = {}

        for table, region_tag in targets:
            headers, data_rows = _expand_table(table)
            specs = _col_specs(headers)
            t_idx = specs["type"]
            if t_idx is None or not specs["prices"]:
                continue
            # 按 (基础模型名, promo_end, start_date, 原始模型名) 分块
            groups: Dict[Tuple[str, Optional[date], Optional[date], str], List[List[str]]] = {}
            order: List[Tuple[str, Optional[date], Optional[date], str]] = []
            last_raw = ""
            for r in data_rows:
                if specs["model"] >= len(r):
                    continue
                # MG 表格模型名仅在块首行出现，后续行第 0 列为空 <td>（非 rowspan），向下沿用
                if r[specs["model"]].strip():
                    last_raw = r[specs["model"]].strip()
                raw_name = last_raw
                if not raw_name:
                    continue
                # Region 筛选：表内有 Region 列时只取 Global 行（合作模型 tab 无 Region 列，由 region_tag 保证）
                if specs["region"] is not None and specs["region"] < len(r):
                    reg_val = r[specs["region"]].strip()
                    if reg_val and not reg_val.startswith("Global"):
                        continue
                base, promo_end, start_date = _clean_block_name(raw_name)
                if not base:
                    continue
                bkey = (base, promo_end, start_date, raw_name)
                if bkey not in groups:
                    groups[bkey] = []
                    order.append(bkey)
                groups[bkey].append(r)

            for (base, promo_end, start_date, _raw_name) in order:
                bkey = (base, promo_end, start_date, _raw_name)
                tiers = _collect_tiers(groups[bkey], specs)
                short = self._pick_short_tier(tiers)
                if short is None or (short["input"] is None and short["output"] is None):
                    continue

                if not is_partner:
                    canon = base if base in _GEMINI_ALLOWED else None
                    if not canon:
                        continue
                    gem_blocks.setdefault(canon, []).append((promo_end, start_date, short))
                    continue

                # ---- 合作模型页 ----
                if base.startswith("Claude "):
                    if "mythos" in base.lower() or "(deprecated)" in base.lower():
                        continue
                    cw = short["cache_write"]
                    canon = base
                    or_id = "anthropic/" + base.lower().replace(" ", "-")
                    self._put(out_map, canon, None, short["input"], short["output"],
                              short["cache_hit"], cw, or_id, base)
                elif base.upper().startswith("GPT "):
                    norm = re.sub(r"^GPT\s+", "GPT-", base, flags=re.I)
                    slug = re.sub(r"\s+", "-", norm.lower()).strip("-")
                    # MG 把 GPT-6 Astra 写作「GPT 6.0 Astra」，把 6.0 归一为 6 与官网对齐
                    slug = re.sub(r"^(gpt-\d+)\.0(?=-|$)", r"\1", slug)
                    if slug not in SLUG_META:
                        continue
                    canon, or_id = SLUG_META[slug]
                    long = tiers["long"]
                    has_long = long["input"] is not None or long["output"] is not None
                    if slug in FLAT_SLUGS or not has_long:
                        self._put(out_map, canon, "default", short["input"], short["output"],
                                  short["cache_hit"], short["cache_write"], or_id, canon)
                    else:
                        self._put(out_map, canon, _COND_SHORT, short["input"], short["output"],
                                  short["cache_hit"], short["cache_write"], or_id, canon)
                        if long["input"] is not None or long["output"] is not None:
                            if long != short:
                                self._put(out_map, canon, _COND_LONG, long["input"], long["output"],
                                          long["cache_hit"], long["cache_write"], or_id, canon)
                elif base.startswith("Grok "):
                    or_id = "x-ai/" + re.sub(r"\s+", "-", base.lower())
                    self._put(out_map, canon=base, cond=None, inp=short["input"], out=short["output"],
                              ch=short["cache_hit"], cw=short["cache_write"], or_id=or_id, mraw=base)
                elif base.startswith(_DOMESTIC_PARTNER_PREFIXES):
                    # 国产模型在 Google 云上的托管价（不映射到国内官网 canonical，避免污染国内对比）
                    clean_base = re.sub(r"\s*\(\d{4}\)$", "", base)
                    clean_base = re.sub(r"-\d{4}$", "", clean_base)
                    if "ocr" in clean_base.lower():
                        continue
                    self._put(out_map, canon=clean_base, cond=None, inp=short["input"], out=short["output"],
                              ch=short["cache_hit"], cw=short["cache_write"], or_id=None, mraw=clean_base)

        # 主站 Gemini：按日期选当前生效块 + 附加 promo_until/promo_after
        today = date.today()
        for canon, blocks in gem_blocks.items():
            chosen = self._choose_effective_block(blocks, today)
            if not chosen:
                continue
            promo_end, _sd, tier = chosen
            inp, out, ch, cw = tier["input"], tier["output"], tier["cache_hit"], tier["cache_write"]
            rec = self._rec(
                model_raw=canon, input=inp, output=out, cache_hit=ch,
                cache_write=cw, context="1M", condition=None,
            )
            after_inp, after_out = self._find_after_price(blocks, today, chosen, inp, out)
            rec.update({
                "canonical": canon,
                "openrouter_id": _GEMINI_ALLOWED[canon],
                "official_featured": False,
                "deployment": "Global",
            })
            if promo_end is not None and after_inp is not None and after_out is not None:
                rec["promo_until"] = promo_end.isoformat()
                rec["promo_after"] = {"input": after_inp, "output": after_out}
            out_map[(canon, "__gem__")] = rec

        return list(out_map.values())

    @staticmethod
    def _pick_short_tier(tiers: Dict[str, Dict[str, Optional[float]]]) -> Optional[Dict[str, Optional[float]]]:
        # 优先显式短档；若无 short 列值则退 flat；再无则退 long（仅异常兜底）
        for k in ("short", "flat"):
            t = tiers[k]
            if t["input"] is not None or t["output"] is not None:
                return t
        return None

    @staticmethod
    def _choose_effective_block(
        blocks: List[Tuple[Optional[date], Optional[date], Dict[str, Any]]],
        today: date,
    ) -> Optional[Tuple[Optional[date], Optional[date], Dict[str, Any]]]:
        active_promo = []
        active_plain = []
        future_plain = []
        for b in blocks:
            promo_end, start_date, _ = b
            if promo_end is not None:
                if today <= promo_end:
                    active_promo.append(b)
            elif start_date is not None:
                if today >= start_date:
                    active_plain.append(b)
                else:
                    future_plain.append(b)
            else:
                active_plain.append(b)
        if active_promo:
            return active_promo[0]
        if active_plain:
            # 普通无日期块与 Starting 块并存时，优先带 start_date 且已生效者？无日期块即为常规价
            for b in active_plain:
                if b[1] is None:
                    return b
            return active_plain[0]
        if future_plain and not active_plain:
            # 所有块都标了日期且今天早于起始日（异常），兜底取最早的块
            return min(blocks, key=lambda x: (x[1] or date.max, x[0] or date.min))
        return None

    @staticmethod
    def _find_after_price(
        blocks: List[Tuple[Optional[date], Optional[date], Dict[str, Any]]],
        today: date,
        chosen: Tuple[Optional[date], Optional[date], Dict[str, Any]],
        cur_inp: Optional[float],
        cur_out: Optional[float],
    ) -> Tuple[Optional[float], Optional[float]]:
        promo_end = chosen[0]
        if promo_end is None:
            return None, None
        for b in blocks:
            _pe, sd, tier = b
            if _pe is None and sd is not None and sd > today:
                return tier["input"], tier["output"]
        # 有促销截止日但页面没给未来价格块：若价格本身无变化则不告警
        if cur_inp is not None and cur_out is not None:
            return None, None
        return None, None

    def _put(
        self,
        out_map: Dict[Tuple[str, str], Dict[str, Any]],
        canon: str,
        cond: Optional[str],
        inp: Optional[float],
        out: Optional[float],
        ch: Optional[float],
        cw: Optional[float],
        or_id: Optional[str],
        mraw: str,
    ) -> None:
        key = (canon, cond if cond is not None else "__default_none__")
        if key in out_map:
            return  # 幂等去重：同 canonical+condition 只保留一条
        rec = self._rec(
            model_raw=mraw, input=inp, output=out, cache_hit=ch,
            cache_write=cw, context="1M", condition=cond,
        )
        rec.update({
            "canonical": canon,
            "official_featured": False,
            "deployment": "Global",
        })
        if or_id:
            rec["openrouter_id"] = or_id
        out_map[key] = rec
