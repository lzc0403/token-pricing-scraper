"""智谱 BigModel（开放平台）Token 定价解析器（CNY）。

2026-12 官网改版后（https://open.bigmodel.cn/pricing）主力模型改为卡片布局：
- ``div.card-body`` 内含 ``.card-title``（如 GLM-5.4）与 ``table.price-table``，
  每行两列键值对：上下文 / 输入单价（8元 / M）/ 输出单价 / 缓存命中（2元 / M）。
- ``div.service-card`` 内含 ``.card-title`` 与 ``.field-group``（``.field-label`` → ``.field-value``），
  例如 GLM-5.3-FlashX。

兼容旧版多表格版式（``tables[1]`` 五列模型表，回退分支，供历史快照与 fixture 使用）。
注意排除 GLM-OCR / GLM-TTS / 视觉专用 GLM-xV 等非文本主力卡。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from scrapers.base import BaseScraper, clean_price

# 剥离官网价格表里的营销/状态装饰后缀，避免 matcher 精确匹配失败
_SUFFIX_RE = re.compile(r"\s*(新品|新上市|新|New|NEW|限时|预览|Preview|Beta|beta|尝鲜)\s*$", re.I)
_VISION_RE = re.compile(r"glm-\d+(?:\.\d+)?v", re.I)


def _model_name(cell: Any) -> str:
    texts = cell.css(".name-box p::text").getall()
    if not texts:
        texts = cell.css("p::text").getall()
    if texts:
        return texts[0].strip()
    return cell.xpath("string(.)").get(default="").strip()


def _price_text(cell: Any) -> str:
    texts = cell.css(".price-line::text").getall()
    if texts:
        return texts[0].strip()
    return cell.xpath("string(.)").get(default="").strip()


def _no_del_text(el: Any) -> str:
    parts = el.xpath(".//text()[not(ancestor::del)]").getall()
    return " ".join(" ".join(parts).split())


def _price_from_val(val: Optional[str]) -> Optional[float]:
    if not val or "限时免费" in val or val.strip() in ("免费", "无", "—"):
        return None
    return clean_price(val)


class BigmodelScraper(BaseScraper):
    """解析智谱 BigModel 模型定价（新版卡片 + 旧版表格回退）。"""

    def parse(self, html: str) -> List[Dict[str, Any]]:
        from parsel import Selector

        sel = Selector(text=html)
        cards = self._parse_cards(sel)
        if cards:
            return cards
        return self._parse_legacy_tables(sel)

    def _parse_cards(self, sel: Any) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        seen: set = set()
        for card in sel.css("div.card-body, div.service-card"):
            titles = card.css(".card-title")
            if not titles:
                continue
            raw_title = " ".join(titles[0].xpath("string(.)").get(default="").split())
            model = _SUFFIX_RE.sub("", raw_title).strip()
            low = model.lower()
            if not low.startswith("glm") or "ocr" in low or "tts" in low or _VISION_RE.search(model):
                continue

            fmap: Dict[str, str] = {}
            for tr in card.css("table tr"):
                tds = tr.css("td,th")
                if len(tds) >= 2:
                    lab = _no_del_text(tds[0])
                    val = _no_del_text(tds[-1])
                    if lab and lab not in fmap:
                        fmap[lab] = val
            for fg in card.css(".field-group"):
                lab = fg.css(".field-label::text").get(default="").strip()
                vals = [_no_del_text(v) for v in fg.css(".field-value")]
                val = " ".join(v for v in vals if v).strip()
                if lab and val and lab not in fmap:
                    fmap[lab] = val

            inp_s = fmap.get("输入单价") or fmap.get("输入价格")
            out_s = fmap.get("输出单价") or fmap.get("输出价格")
            if inp_s is None and out_s is None:
                continue
            inp = _price_from_val(inp_s)
            out = _price_from_val(out_s)
            cache = _price_from_val(fmap.get("缓存命中"))
            if (inp is None and out is None) or model in seen:
                continue
            seen.add(model)
            records.append(
                self._rec(
                    model_raw=model,
                    input=inp,
                    output=out,
                    cache_hit=cache,
                    context=fmap.get("上下文") or None,
                    condition=None,
                )
            )
        return records

    def _parse_legacy_tables(self, sel: Any) -> List[Dict[str, Any]]:
        tables = sel.css("table")
        if len(tables) < 2:
            return []
        table = tables[1]
        rows = table.css("tr")
        if not rows:
            return []

        records: List[Dict[str, Any]] = []
        current_model: Optional[str] = None
        for row in rows:
            cells = row.css("td,th")
            if len(cells) < 5:
                continue
            model = _SUFFIX_RE.sub("", _model_name(cells[0])).strip()
            if model:
                current_model = model
            if not current_model:
                continue
            inp = clean_price(_price_text(cells[2]))
            out = clean_price(_price_text(cells[3]))
            cache = clean_price(_price_text(cells[4]))
            if inp is None and out is None:
                continue
            cond = cells[1].xpath("string(.)").get(default="").strip()
            records.append(
                self._rec(
                    model_raw=current_model,
                    input=inp,
                    output=out,
                    cache_hit=cache,
                    context=None,
                    condition=cond or None,
                )
            )
        return records
