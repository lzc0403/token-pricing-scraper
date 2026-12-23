"""官方促销到期监控：把「小字优惠期截止日」转成明确的调价提醒。

Google Gemini 等官网把促销价写在表格小字里，例如：

    $0.75 through December 31, 2026. $1.50 starting January 1, 2027.

解析器（scrapers/gemini.py）在记录上附 ``promo_until`` / ``promo_after``，
本模块负责：

1. 距截止日 ≤30 天（warning）或 ≤14 天（critical）时产出高优先级提醒；
2. 若已过截止日但页面仍显示促销价（官网未及时更新），立即标记 expired；
3. 逐字段列出「当前价 → 调后价 + 涨幅」，写入 ``data/promo_alerts.json``，
   供报告、webhook 与每日自动化向用户直接报出，避免到期当天被动涨价。
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime
from typing import Any, Dict, List, Optional

_FIELD_CN = {
    "input": "输入",
    "output": "输出",
    "cache_hit": "缓存命中",
    "cache_storage": "缓存存储（$/1M/小时）",
    "cache_write": "缓存写入",
}

_SOURCE_CN = {
    "gemini": "Google Gemini",
    "anthropic": "Anthropic Claude",
    "openai": "OpenAI",
    "grok": "xAI Grok",
    "model_garden": "Google Cloud 模型广场",
    "model_garden_partner": "Google Cloud 模型广场合作模型",
}

# 原厂官网源优先级高于云托管同步展示源（同一促销在多平台挂出时只发一条合并提醒）
_PREFERRED_SOURCES = {"gemini", "anthropic", "openai", "grok"}

WARNING_DAYS = 30
CRITICAL_DAYS = 14


def _pct(cur: Any, after: Any) -> Optional[float]:
    if not isinstance(cur, (int, float)) or not isinstance(after, (int, float)) or not cur:
        return None
    return round((float(after) - float(cur)) / float(cur) * 100, 1)


def scan(
    records: List[Dict[str, Any]],
    data_dir: Optional[str] = None,
    today: Optional[date] = None,
) -> Dict[str, Any]:
    """从本轮抓取记录中找出促销临近到期/已到期的模型，并写出提醒文件。"""
    today = today or date.today()
    alerts: List[Dict[str, Any]] = []
    for rec in records or []:
        if not isinstance(rec, dict) or not rec.get("promo_until"):
            continue
        try:
            until = date.fromisoformat(str(rec["promo_until"]))
        except ValueError:
            continue
        days_left = (until - today).days
        if days_left > WARNING_DAYS:
            continue
        after = rec.get("promo_after") or {}
        fields: List[Dict[str, Any]] = []
        for key, new_price in after.items():
            cur = rec.get(key)
            fields.append({
                "field": key,
                "label": _FIELD_CN.get(key, key),
                "current": cur,
                "after": new_price,
                "pct": _pct(cur, new_price),
            })
        if days_left < 0:
            urgency = "expired"
        elif days_left <= CRITICAL_DAYS:
            urgency = "critical"
        else:
            urgency = "warning"
        name = str(rec.get("canonical") or rec.get("model_raw") or "")
        src = str(rec.get("source") or "")
        alerts.append({
            "model": name,
            "source": src,
            "source_label": _SOURCE_CN.get(src, src),
            "url": rec.get("official_url"),
            "until": until.isoformat(),
            "days_left": days_left,
            "urgency": urgency,
            "fields": fields,
            "message": (
                f"{name}（{_SOURCE_CN.get(src, src)}）优惠价截至 {until.isoformat()}"
                f"（剩 {days_left} 天），届时按官网标准价恢复"
                if days_left >= 0 else
                f"{name}（{_SOURCE_CN.get(src, src)}）优惠已于 {until.isoformat()} 到期，请核对官网标准价"
            ),
        })

    # 按 (model, until) 去重合并：如 Gemini 3.8 Flash 促销同时出现在 AI Studio 官网与
    # Model Garden 页面上，避免日报/提醒里同一模型刷屏两条，合并来源标签展示。
    merged: Dict[tuple, Dict[str, Any]] = {}
    for a in alerts:
        mk = (a["model"], a["until"])
        if mk not in merged:
            a["also_sources"] = [a["source"]]
            merged[mk] = a
            continue
        cur = merged[mk]
        src_cur, src_new = str(cur["source"]), str(a["source"])
        swap = (src_cur not in _PREFERRED_SOURCES) and (src_new in _PREFERRED_SOURCES)
        primary, extra = (a, cur) if swap else (cur, a)
        extra_label = _SOURCE_CN.get(extra["source"], extra["source"])
        labels = [x for x in primary["source_label"].split(" / ") if x]
        if extra_label not in labels:
            labels.append(extra_label)
        primary["source_label"] = " / ".join(labels)
        primary["also_sources"] = list(dict.fromkeys(primary.get("also_sources", []) + [extra["source"]]))
        primary["message"] = primary["message"].replace(
            f"（{_SOURCE_CN.get(primary['source'], primary['source'])}）",
            f"（{primary['source_label']}）",
            1,
        )
        merged[mk] = primary

    alerts = list(merged.values())
    alerts.sort(key=lambda a: (a["days_left"], a["model"]))
    payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "today": today.isoformat(),
        "warning_days": WARNING_DAYS,
        "alerts": alerts,
    }
    if data_dir:
        try:
            os.makedirs(data_dir, exist_ok=True)
            with open(os.path.join(data_dir, "promo_alerts.json"), "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
        except OSError:
            pass
    return payload


def format_lines(alerts: List[Dict[str, Any]]) -> List[str]:
    """生成可直接进 REPORT.md / webhook 的提醒文案。"""
    lines: List[str] = []
    for a in alerts:
        tag = "🔴" if a["urgency"] in ("critical", "expired") else "🟡"
        lines.append(f"{tag} **{a['model']}**（{a['source_label']}）｜优惠截至 {a['until']}"
                     f"（剩 {a['days_left']} 天）")
        for f in a.get("fields") or []:
            cur, after, pct = f.get("current"), f.get("after"), f.get("pct")
            if cur is not None and after is not None:
                delta = f" +{pct:g}%" if pct is not None and pct > 0 else ""
                lines.append(f"　　{f['label']}：${cur:g} → ${after:g}{delta}")
            elif after is not None:
                lines.append(f"　　{f['label']}：→ ${after:g}")
    return lines


def report_section(result: Dict[str, Any]) -> str:
    """REPORT.md / issue_body.md 段落。"""
    alerts = result.get("alerts") or []
    if not alerts:
        return ""
    return "\n".join(["## ⏰ 官方优惠期到期提醒（需调价）", ""] + format_lines(alerts) + [""])
