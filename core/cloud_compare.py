"""跨平台官方/云托管同模型价差对比（官网原厂 vs Azure OpenAI vs Google Model Garden）。

背景：同一模型在不同官方托管平台的价格不一定相同（如 Azure Data Zone 加价、
Model Garden 非 Global 区域加价 10%、促销窗口差异等）。本模块在每次抓取后，把
`azure_openai`、`model_garden`、`model_garden_partner` 抓到的价格与对应原厂官网
（openai / anthropic / gemini / grok）**同 canonical + 同上下文档位**的记录并排，
计算输入/输出/缓存命中/缓存写入价差额与涨跌幅百分比，写入
`data/cloud_price_compare.json` 供日报与 HTML 价差报告消费。

注意：云托管价仅作「跨平台价差对比」用途，不改变海外模型「无渠道价」的站点卡片口径，
也不写入 store._OFFICIAL_SOURCE_IDS（避免混入原厂官网调价横幅的基线口径）。
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

CLOUD_SOURCES: Dict[str, str] = {
    "azure_openai": "Azure OpenAI (Global)",
    "model_garden": "Model Garden (Global)",
    "model_garden_partner": "Model Garden 合作模型 (Global)",
}

_OFFICIAL_PREFIX_MAP = (
    ("GPT", "openai"),
    ("Claude", "anthropic"),
    ("Gemini", "gemini"),
    ("Grok", "grok"),
)

_FIELDS = ("input", "output", "cache_hit", "cache_write")
_TOLERANCE_PCT = 0.5  # 涨跌幅度绝对值 < 0.5% 视为同价（四舍五入噪声容差）


def _norm_cond(cond: Any) -> str:
    if cond is None or str(cond).strip() in ("", "default"):
        return "default"
    return str(cond)


def _official_source_for(canonical: str) -> Optional[str]:
    for prefix, src in _OFFICIAL_PREFIX_MAP:
        if str(canonical).startswith(prefix):
            return src
    return None


def _pick_official_idx(records: List[Dict[str, Any]]) -> Dict[tuple, Dict[str, Any]]:
    idx: Dict[tuple, Dict[str, Any]] = {}
    for r in records:
        src = str(r.get("source") or "")
        if src not in ("openai", "anthropic", "gemini", "grok"):
            continue
        canon = r.get("canonical")
        if not canon:
            continue
        k = (src, str(canon), _norm_cond(r.get("condition")))
        # 每个 (官网源, canonical, 档位) 只取第一条有效价格记录
        if k not in idx and (r.get("input") is not None or r.get("output") is not None):
            idx[k] = r
    return idx


def build_comparison(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    off_idx = _pick_official_idx(records)
    pairs: List[Dict[str, Any]] = []
    stats = {"compared": 0, "same": 0, "higher": 0, "lower": 0, "no_official_match": 0}

    cloud_rows = [r for r in (records or []) if str(r.get("source")) in CLOUD_SOURCES and r.get("canonical")]
    # 排序：源 -> canonical -> 档位
    cloud_rows.sort(key=lambda r: (str(r.get("source")), str(r.get("canonical")), _norm_cond(r.get("condition"))))

    seen_pairs = set()
    for r in cloud_rows:
        src = str(r.get("source"))
        canon = str(r.get("canonical"))
        cond_key = _norm_cond(r.get("condition"))
        pk = (src, canon, cond_key)
        if pk in seen_pairs:
            continue
        seen_pairs.add(pk)

        off_src = _official_source_for(canon)
        off = off_idx.get((off_src, canon, cond_key)) if off_src else None
        # 若云记录是 default 而官网是 None 或反之，_norm_cond 已归一；若官网只有长/短档而云记录无对应档则不强配

        fields_out: Dict[str, Any] = {}
        diffs: List[str] = []
        has_pos = False
        has_neg = False
        max_pct = 0.0
        for f in _FIELDS:
            cv = r.get(f)
            ov = off.get(f) if off else None
            item: Dict[str, Any] = {"cloud": cv, "official": ov}
            if isinstance(cv, (int, float)) and isinstance(ov, (int, float)):
                diff = round(cv - ov, 6)
                item["diff"] = diff
                if ov > 0:
                    pct = round((cv - ov) / ov * 100.0, 2)
                    item["pct"] = pct
                    if abs(pct) >= _TOLERANCE_PCT:
                        if f in ("input", "output"):
                            max_pct = max(max_pct, abs(pct))
                            if pct > 0:
                                has_pos = True
                            else:
                                has_neg = True
                        diffs.append(f)
            fields_out[f] = item

        if not off:
            status = "no_official_match"
            stats["no_official_match"] += 1
        elif has_pos and has_neg:
            status = "mixed"
            stats["compared"] += 1
        elif has_pos:
            status = "higher"
            stats["compared"] += 1
            stats["higher"] += 1
        elif has_neg:
            status = "lower"
            stats["compared"] += 1
            stats["lower"] += 1
        else:
            status = "same"
            stats["compared"] += 1
            stats["same"] += 1

        pairs.append({
            "canonical": canon,
            "condition": r.get("condition"),
            "cloud_source": src,
            "cloud_label": CLOUD_SOURCES[src],
            "official_source": off_src,
            "status": status,
            "max_io_diff_pct": max_pct,
            "fields": fields_out,
            "source_url": r.get("source_url"),
        })

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "stats": stats,
        "pairs": pairs,
    }


def write_comparison(records: List[Dict[str, Any]], data_dir: str) -> Dict[str, Any]:
    data = build_comparison(records)
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, "cloud_price_compare.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return data
