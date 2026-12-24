"""价格变动推送：对比当前与上一日快照，推送飞书 / 企业微信 webhook。

设计：
- 无外部依赖（标准库 urllib），不引入 requests 额外负担。
- 完全配置驱动：未设置 webhook 环境变量时静默跳过，不影响主流程。
- 支持飞书自定义机器人（markdown）与企业微信机器人（markdown）两种格式。

环境变量：
- FEISHU_WEBHOOK_URL : 飞书自定义机器人 webhook 地址
- WECOM_WEBHOOK_URL  : 企业微信机器人 webhook 地址
- PRICE_WEBHOOK_URL  : 通用 webhook 地址（配合 PRICE_WEBHOOK_TYPE=feishu|wecom）
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("tps.notify")


SITE_URL = "https://lzc0403.github.io/token-pricing-scraper/"

# 变动幅度达到该阈值（绝对值 %）的归入「重点变动」，其余进「其他变动」
MAJOR_PCT = 30.0

_FIELD_LABEL = {"input": "入", "output": "出", "cache": "缓存", "cache_hit": "缓存命中", "cache_write": "缓存写入"}
_CUR_SYMBOL = {"USD": "$", "CNY": "¥", "USDT": "$"}
_FIELD_ORDER = {"input": 0, "output": 1, "cache_hit": 2, "cache_write": 3, "cache": 4}

# 来源 ID → 站点中文名（与站点页 SOURCE_LABELS 保持一致）
SOURCE_LABELS = {
    "tencent": "腾讯云国际",
    "tencent_cn": "腾讯云CN",
    "aliyun": "阿里云",
    "aliyun_intl": "阿里云国际",
    "aliyun_bailian": "阿里云百炼",
    "volcengine": "火山引擎",
    "volcengine_intl": "火山云海外",
    "bigmodel": "智谱",
    "zai": "智谱Z.ai",
    "deepseek": "DeepSeek官网",
    "deepseek_us": "DeepSeek海外官网",
    "minimax": "MiniMax官网",
    "kimi": "Kimi官网",
    "openai": "OpenAI官网",
    "anthropic": "Anthropic官网",
    "google": "Google官网",
    "gemini": "Gemini官网",
    "grok": "Grok官网",
    "openrouter": "OpenRouter",
    "atlascloud": "AtlasCloud",
    "modelmesh": "胜算云",
    "model_garden": "Google Cloud 模型广场",
    "model_garden_partner": "Google Cloud 模型广场合作模型",
}

# 官方调价预警区块用的字段中文全称（区分缓存命中/写入两种计费动作）
_FIELD_CN = {
    "input": "输入",
    "output": "输出",
    "cache_hit": "缓存命中",
    "cache_write": "缓存写入",
    "cache": "缓存",
}


def _condition_label(condition: Any) -> str:
    """计费口径 → 人类可读短标签。空/None 返回空串。"""
    c = str(condition or "").strip()
    if not c or c == "None":
        return ""
    # 常见口径映射；未识别的原文展示
    mapping = {
        "空闲时段 | 原厂直供": "原厂·闲时",
        "高峰时段 | 原厂直供": "原厂·高峰",
        "原厂直供": "原厂直供",
        "腾讯云自建": "自建",
        "阿里云自部署": "自部署",
        "火山引擎自部署": "自部署",
        "峰谷计费": "峰谷",
    }
    return mapping.get(c) or c


def _fmt_currency(v: Any, cur: str) -> str:
    if v is None:
        return "—"
    sym = _CUR_SYMBOL.get(cur, cur)
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return f"{sym}{v}"
    s = f"{fv:.2f}".rstrip("0").rstrip(".") or "0"
    return f"{sym}{s}"


def _pct(old: Any, new: Any) -> Optional[float]:
    """涨跌幅百分比：(new-old)/old*100。无法计算返回 None。"""
    try:
        if old in (None, 0) or new is None:
            return None
        return (float(new) - float(old)) / float(old) * 100
    except (TypeError, ValueError):
        return None


def _fmt_pct(p: Optional[float]) -> str:
    if p is None:
        return ""
    arrow = "⬆️" if p > 0 else ("⬇️" if p < 0 else "➡️")
    return f"{arrow}{'+' if p > 0 else ''}{p:.0f}%"


def _group_key(d: Dict[str, Any]) -> tuple:
    return (d.get("canonical") or "?", d.get("source") or "?", d.get("condition") or "")


# ---------------------------------------------------------------------------
# 分时档位归并：区分「刊例价整体调整」与「分时结构调整」
#
# 同一 (模型, 来源) 下常有闲时/高峰两条计费口径。若两档同字段涨跌幅一致
# （±_TIER_TOL_PP 百分点内且方向相同），说明只是刊例价变了、峰谷比例没动
# —— 应合并为一条「刊例价调整」，而不是误报成两次独立涨价；
# 若仅一档变动或两档幅度背离，则是峰谷价差结构本身在调整，需单独提示。
# ---------------------------------------------------------------------------

_TIER_TOL_PP = 3.0  # 各档涨跌幅一致性容差（百分点）


def _is_tier(condition: Any) -> bool:
    """该行是否属于分时档位（闲时/高峰/峰谷）。"""
    c = str(condition or "")
    return "闲" in c or "峰" in c


def consolidate_tiers(deltas: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """归并分时档位，返回 (归并后的 deltas, 发生结构调整的模型名列表)。

    - 各档涨跌幅一致 → 只保留闲时档为代表（标记 tier_sync=True），计数不重复
    - 幅度背离或单档变动 → 全部保留，模型名记入结构性调整清单
    """
    by_cs: Dict[tuple, List[Dict[str, Any]]] = {}
    for d in deltas:
        by_cs.setdefault((d.get("canonical"), d.get("source")), []).append(d)

    out: List[Dict[str, Any]] = []
    structural: List[str] = []
    for (canon, _src), items in by_cs.items():
        tier_items = [d for d in items if _is_tier(d.get("condition"))]
        plain = [d for d in items if not _is_tier(d.get("condition"))]
        conds = sorted({str(d.get("condition")) for d in tier_items})
        # 该模型在该来源下的档位总数（来自 store 对比阶段，含未变动档）
        tier_n = max((int(d.get("tier_count") or 0) for d in items), default=0)
        if len(conds) >= 2:
            # 多档都有变动：逐字段比较各档涨跌幅是否一致
            fields = {d.get("field") for d in tier_items}
            synced = True
            for f in fields:
                ps = [
                    _pct(d.get("old"), d.get("new"))
                    for d in tier_items
                    if d.get("field") == f
                ]
                ps_clean: List[float] = [p for p in ps if p is not None]
                # 某字段只有一档有变动 → 价差结构在调整
                if len(ps_clean) == 1:
                    synced = False
                    break
                if len(ps_clean) >= 2 and (
                    max(ps_clean) - min(ps_clean) > _TIER_TOL_PP
                    or len({p > 0 for p in ps_clean}) > 1
                ):
                    synced = False
                    break
            if synced:
                # 刊例价整体调整：取闲时档作代表，避免重复计数
                rep_cond = next((c for c in conds if "闲" in c), conds[0])
                for d in tier_items:
                    if str(d.get("condition")) == rep_cond:
                        nd = dict(d)
                        nd["tier_sync"] = True
                        out.append(nd)
                out.extend(plain)
                continue
            structural.append(str(canon))
        elif tier_n >= 2 and len(conds) == 1:
            # 模型确有多档但仅一档出现变动 → 峰谷价差结构调整
            structural.append(str(canon))
        out.extend(items)
    return out, structural


# ---------------------------------------------------------------------------
# 官网基准（市场行情锚点）
#
# 永远以大模型厂商官网原价为行情基准：
#   - 官网调价 + 渠道未跟进 → 「市场行情」强提醒：价差扩大，渠道报价即将过期；
#   - 官网调价 + 渠道同幅跟进 → 渠道行标「跟进官网」，不再重复报警
#     （即"官网正式调价的第二天，渠道跟上了就恢复正常"）。
# 判定按换算后的涨跌幅百分比比较，天然跨币种可比（CNY 官网 vs USD 渠道）。
# ---------------------------------------------------------------------------

# 多币种厂商的官方源集合（与 site_data._is_official_any_currency 同口径镜像，
# 由 test_notifier_official_source_mirror 保证两处不漂移）
_OFFICIAL_SOURCES_ANY: Dict[str, Tuple[str, ...]] = {
    "DeepSeek": ("deepseek", "deepseek_us"),
    "GLM": ("bigmodel", "zai"),
    "Kimi": ("kimi", "kimi_ai"),
}

# 单一官方源厂商（canonical 前缀 → source id），与 site_data.OFFICIAL_SOURCE 镜像
_OFFICIAL_SINGLE: Tuple[Tuple[str, str], ...] = (
    ("MiniMax", "minimax"),
    # Qwen3.8 Flash 官网价取百炼（Hologres 侧为其 1.2 倍加价口径），须先于通用 "Qwen"
    ("Qwen3.8 Flash", "aliyun_bailian"),
    ("Qwen4-Max", "aliyun_bailian"),
    ("Qwen", "aliyun"),
    ("Doubao", "volcengine"),
    ("MiMo", "mimo"),
    ("GPT", "openai"),
    ("Claude", "anthropic"),
    ("Gemini", "gemini"),
    ("Grok", "grok"),
)

# 官网 vs 渠道涨跌幅一致性容差（百分点）：同字段百分比差在此范围内视为「跟进」
_FOLLOW_TOL_PP = 10.0


def is_official_source(canonical: Any, source: Any) -> bool:
    """该 (模型, 来源) 是否为厂商官网原价（不分币种）。"""
    canon = str(canonical or "")
    src = str(source or "")
    for prefix, sources in _OFFICIAL_SOURCES_ANY.items():
        if canon.startswith(prefix) and src in sources:
            return True
    for prefix, src_id in _OFFICIAL_SINGLE:
        if canon.startswith(prefix) and src == src_id:
            return True
    return False


def _market_analysis(deltas: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """官网基准行情分析：标注每条 delta 的市场语义。

    对每条官网源 delta，找该模型所有渠道源的变动做参照：
      - 渠道无同字段变动，或幅度与官网背离超容差 → 标 official_lead=True
        （渠道未跟进，价差扩大，属市场行情变化）
      - 存在渠道源与官网同幅变动 → 该渠道行标 follows_official=True
        （渠道已同步跟进官网新价，正常播报不额外报警）

    返回浅拷贝标注后的列表（不修改入参）。
    """
    # 索引：模型 → {field: [(source, pct), ...]}（仅渠道源变动）
    channel_moves: Dict[str, Dict[str, List[Tuple[str, float]]]] = {}
    for d in deltas:
        canon = str(d.get("canonical") or "")
        if is_official_source(canon, d.get("source")):
            continue
        p = _pct(d.get("old"), d.get("new"))
        if p is None:
            continue
        channel_moves.setdefault(canon, {}).setdefault(str(d.get("field")), []).append(
            (str(d.get("source")), p)
        )

    out: List[Dict[str, Any]] = []
    for d in deltas:
        nd = dict(d)
        canon = str(nd.get("canonical") or "")
        field = str(nd.get("field"))
        if is_official_source(canon, nd.get("source")):
            p = _pct(nd.get("old"), nd.get("new"))
            if p is None:
                out.append(nd)
                continue
            moves = channel_moves.get(canon, {}).get(field, [])
            # 官网行：存在任一渠道同幅变动 → 视为已被跟进，不发行情警报；
            # 渠道没动或幅度背离 → 官网领先，价差扩大，发市场行情提醒
            followed = any(abs(p - cp) <= _FOLLOW_TOL_PP for _, cp in moves)
            nd["official_lead"] = not followed
        else:
            p = _pct(nd.get("old"), nd.get("new"))
            # 渠道行：该模型该字段有官网变动且本渠道与之同幅 → 标记跟进
            _raw_ps = [
                _pct(x.get("old"), x.get("new"))
                for x in deltas
                if str(x.get("canonical")) == canon
                and str(x.get("field")) == field
                and is_official_source(canon, x.get("source"))
            ]
            official_ps: List[float] = [x for x in _raw_ps if x is not None]
            nd["follows_official"] = bool(
                p is not None and any(abs(p - op) <= _FOLLOW_TOL_PP for op in official_ps)
            )
        out.append(nd)
    return out


def _official_price_alerts(
    deltas: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """官方调价预警：厂商官网价格发生变动的所有条目（供人工跟进处理）。

    与 `_market_analysis` 的「市场行情」规则（仅渠道未跟进才报警）**职责不同**：
    这里无条件列出每一条官方调价——官方价是定价锚点，任何调整都需要人工确认
    是否同步更新内部比价口径、成本核算与采购决策。渠道是否同步跟进只作为
    附加状态展示，不决定是否提醒。

    返回按最大幅度降序的列表，每项：
        {
          "canonical": 模型名,
          "source": 官方源 id,
          "source_label": 官方源中文名,
          "condition": 计费口径,
          "max_pct": 该模型本次官方调价的最大绝对幅度（%），
          "items": [ {field, field_cn, old, new, pct, currency,
                      followed, followers}, ... ]  按字段序排列
        }

    followed：存在渠道源同字段、同幅度（≤_FOLLOW_TOL_PP）变动 → 已跟进；
    否则为 False（渠道未动或幅度背离；注意 deltas 只含变动记录，无法区分
    「渠道存在但未调价」与「该模型无此渠道」两种情况，故措辞为未见同步）。
    """
    # 索引：模型 → {field: [(source, pct), ...]}（仅非官方源变动）
    channel_moves: Dict[str, Dict[str, List[Tuple[str, float]]]] = {}
    for d in deltas:
        canon = str(d.get("canonical") or "")
        if is_official_source(canon, d.get("source")):
            continue
        p = _pct(d.get("old"), d.get("new"))
        if p is None:
            continue
        channel_moves.setdefault(canon, {}).setdefault(str(d.get("field")), []).append(
            (str(d.get("source")), p)
        )

    grouped: Dict[tuple, List[Dict[str, Any]]] = {}
    for d in deltas:
        canon = str(d.get("canonical") or "")
        src = str(d.get("source") or "")
        if not is_official_source(canon, d.get("source")):
            continue
        p = _pct(d.get("old"), d.get("new"))
        if p is None:
            continue  # 新增/下架等无幅度变动不属「调价」
        field = str(d.get("field"))
        moves = channel_moves.get(canon, {}).get(field, [])
        followers = sorted(
            SOURCE_LABELS.get(s, s) for s, cp in moves if abs(p - cp) <= _FOLLOW_TOL_PP
        )
        key = (canon, src, str(d.get("condition") or ""))
        grouped.setdefault(key, []).append(
            {
                "field": field,
                "field_cn": _FIELD_CN.get(field, field),
                "old": d.get("old"),
                "new": d.get("new"),
                "pct": p,
                "currency": str(d.get("currency") or ""),
                "followed": bool(followers),
                "followers": followers,
            }
        )

    out: List[Dict[str, Any]] = []
    for (canon, src, cond), items in grouped.items():
        items.sort(key=lambda x: _FIELD_ORDER.get(x["field"], 9))
        out.append(
            {
                "canonical": canon,
                "source": src,
                "source_label": SOURCE_LABELS.get(src, src),
                "condition": cond,
                "max_pct": max(abs(i["pct"]) for i in items),
                "items": items,
            }
        )
    out.sort(key=lambda x: (-x["max_pct"], x["canonical"]))
    return out


def _src_display(src: str, condition: Any) -> str:
    """「站点名 + 计费口径」，如：腾讯云国际·原厂·闲时 / 腾讯云国际·自建。"""
    site = SOURCE_LABELS.get(str(src), str(src))
    cond = _condition_label(condition)
    if not cond:
        return site
    return f"{site}·{cond}"


def _delta_cell(d: Dict[str, Any]) -> str:
    """单个字段变动单元格：`入 $10→$4 -60%`；刊例同调加「同调」标记。"""
    field = _FIELD_LABEL.get(d.get("field") or "", str(d.get("field")))
    cur = d.get("currency") or ""
    seg = f"{field} {_fmt_currency(d.get('old'), cur)}→{_fmt_currency(d.get('new'), cur)}"
    pct = _pct(d.get("old"), d.get("new"))
    if pct is not None and abs(pct) >= 1:
        arrow = "↑" if pct > 0 else "↓"
        seg += f" {arrow}{abs(pct):.0f}%"
    if d.get("tier_sync"):
        seg += "（刊例同调）"
    elif d.get("follows_official"):
        seg += "（跟进官网）"
    return seg


def _official_alert_lines(alerts: List[Dict[str, Any]]) -> List[str]:
    """官方调价预警 → 纯文本行（供 build_message 使用）。

    跟进状态按**字段**标注（同一模型可能输入价已同步、缓存写入价未同步），
    避免模型级笼统结论误导跟进判断：

        • GPT-5.6 Sol · OpenAI官网
          ├ 输入 $4→$5 ↑25%｜渠道同步：OpenRouter
          └ 缓存写入 $5→$6 ↑20%｜渠道同步：未见（比价口径需人工确认）
    """
    lines: List[str] = []
    for a in alerts:
        cond = str(a.get("condition") or "")
        cond_tag = f"（{cond}）" if cond and cond.lower() != "default" else ""
        lines.append(f"• {a['canonical']}{cond_tag} · {a['source_label']}")
        for idx, it in enumerate(a["items"]):
            arrow = "↑" if it["pct"] > 0 else "↓"
            branch = "└" if idx == len(a["items"]) - 1 else "├"
            follow = "、".join(it["followers"]) if it["followers"] else "未见（需人工确认）"
            lines.append(
                f"    {branch} {it['field_cn']} "
                f"{_fmt_currency(it['old'], it['currency'])}"
                f"→{_fmt_currency(it['new'], it['currency'])}"
                f" {arrow}{abs(it['pct']):.0f}%｜渠道同步：{follow}"
            )
    return lines


def _prepare_groups(deltas: List[Dict[str, Any]]) -> Dict[tuple, List[Dict[str, Any]]]:
    """归并分时档位后按 (模型, 来源, 口径) 分组。

    tier_sync 的代表行（如闲时档）来源显示会带上「刊例同调」语义；
    结构性调整的档位行打 tier_struct 标记供提醒规则使用；
    官网基准分析先行：official_lead / follows_official 标记随行携带。
    """
    deltas = _market_analysis(deltas)
    consolidated, structural = consolidate_tiers(deltas)
    struct_set = set(structural)
    groups: Dict[tuple, List[Dict[str, Any]]] = {}
    for d in consolidated:
        if d.get("canonical") in struct_set:
            d = dict(d)
            d["tier_struct"] = True
        groups.setdefault(_group_key(d), []).append(d)
    return groups


def _table_rows(groups: Dict[tuple, List[Dict[str, Any]]]) -> List[str]:
    """渲染等宽伪表格（飞书 text 无 markdown，用全角空格+竖线对齐）。

    列：模型｜来源｜变动
    """
    rows: List[str] = []
    for key in sorted(
        groups.keys(),
        key=lambda k: (
            -(max(abs(_pct(d.get("old"), d.get("new")) or 0) for d in groups[k])),
            k,
        ),
    ):
        canon, src, cond = key
        items = sorted(
            groups[key], key=lambda x: _FIELD_ORDER.get(x.get("field") or "", 9)
        )
        cells = "  ".join(_delta_cell(d) for d in items)
        disp = _src_display(str(src), cond)
        rows.append(f"{canon}｜{disp}｜{cells}")
    return rows


def _build_reminders(groups: Dict[tuple, List[Dict[str, Any]]]) -> List[str]:
    """基于规则的场景提醒（只陈述可从数据推出的事实，不臆测）。"""
    reminders: List[str] = []

    # 规则0a：官网调价而渠道未跟进 → 市场行情警报（官网是定价锚点）
    lead = sorted(
        {
            (k[0], k[1])
            for k, items in groups.items()
            if any(d.get("official_lead") for d in items)
        }
    )
    for canon, src in lead:
        site = SOURCE_LABELS.get(src, src)
        reminders.append(
            f"🚨 市场行情：{canon} 官网调价，渠道未跟进（{site} 报价或即将过期，注意比价）"
        )

    # 规则0：分时档位涨跌幅背离 / 单档变动 → 结构性调整
    struct = sorted({k[0] for k, items in groups.items() if any(d.get("tier_struct") for d in items)})
    if struct:
        reminders.append(
            "峰谷结构调整：" + "、".join(struct) + "（各时段价差变化，注意成本核算口径）"
        )

    # 规则1：同一模型同一来源出现同字段多条不同新价 → 峰谷双档
    peak: List[str] = []
    for key, items in groups.items():
        by_field: Dict[str, List[Any]] = {}
        for d in items:
            f = str(d.get("field"))
            by_field.setdefault(f, []).append(d.get("new"))
        for f, news in by_field.items():
            vals = {v for v in news if v is not None}
            if len(vals) > 1:
                peak.append(key[0])
                break
    if peak:
        reminders.append(
            "峰谷分时：" + "、".join(sorted(set(peak))) + "（注意调用时段）"
        )

    # 规则2：出现 ≥50% 的大幅调价 → 建议核实
    big = [
        k
        for k, items in groups.items()
        if any(abs(_pct(d.get("old"), d.get("new")) or 0) >= 50 for d in items)
    ]
    if big:
        names = "、".join(sorted({k[0] for k in big}))
        reminders.append(f"大幅调价（≥50%）：{names}，建议官网核实")

    # 规则3：全线降价 → 采购时机提示
    pcts = [
        _pct(d.get("old"), d.get("new"))
        for items in groups.values()
        for d in items
    ]
    valid = [p for p in pcts if p is not None]
    if len(valid) >= 3 and all(p < 0 for p in valid):
        reminders.append("全线降价，批量任务可考虑此窗口放量")

    return reminders


def build_message(
    deltas: List[Dict[str, Any]], snapshot_date: str, keyword: Optional[str] = None
) -> str:
    """构建精简表格化播报消息（纯文本，兼容飞书 msg_type=text）。

    版式：
      标题行 → 概览一行 → 变动表格（等宽对齐，按幅度降序）→ 提醒（单行短语）
      → 站点链接 + 关键词后缀（规避飞书 19024）
    """
    kw = keyword if keyword else os.environ.get("PRICE_KEYWORD", "官网价格")

    groups = _prepare_groups(deltas)
    consolidated: List[Dict[str, Any]] = [d for items in groups.values() for d in items]

    ups = sum(1 for d in consolidated if (_pct(d.get("old"), d.get("new")) or 0) > 0)
    downs = sum(1 for d in consolidated if (_pct(d.get("old"), d.get("new")) or 0) < 0)

    # 官方调价预警置顶：官方价是定价锚点，所有调整都必须人工跟进确认
    alerts = _official_price_alerts(deltas)

    lines = [
        f"📊 Token 定价日报 {snapshot_date}",
        f"变动 {len(groups)} 模型 / {len(consolidated)} 处｜涨 {ups} · 跌 {downs}",
        "口径：官网=厂商原价；渠道=OpenRouter/云厂商挂牌价",
        "",
    ]
    if alerts:
        lines.append(f"🏛️ 官方调价（{len(alerts)} 个模型，需跟进）")
        lines.extend(_official_alert_lines(alerts))
        lines.append("")
    elif deltas:
        lines.append("⚠️ 本次未检出官网调价；以下为渠道/OpenRouter 挂牌价变动（非官网价）")
        lines.append("")
    lines.append("模型｜来源｜变动")
    lines.extend(_table_rows(groups))

    reminders = _build_reminders(groups)
    if reminders:
        lines.append("")
        lines.extend(f"💡 {r}" for r in reminders)

    lines.append("")
    lines.append(f"详情：{SITE_URL}")
    lines.append(f"[关键词：{kw}]")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 飞书消息卡片（msg_type=interactive）
#
# 合法类型之一；官方规则：自定义关键词对卡片内的文本值同样生效
# （title.content / markdown / plain_text 均会被扫描）。
# 因此卡片文案中必须出现 PRICE_KEYWORD 对应的关键词，否则仍会 19024。
# ---------------------------------------------------------------------------

_CARD_COL_WEIGHTS = (32, 28, 40)  # 模型 / 来源 / 变动 三栏宽度


def _md_cell(text: str, align: str = "left") -> Dict[str, Any]:
    return {"tag": "markdown", "content": text}


def _card_row(
    cells: List[Any],
    bg: str = "default",
    weights: Tuple[int, int, int] = _CARD_COL_WEIGHTS,
    center: bool = False,
) -> Dict[str, Any]:
    """一行多栏 column_set。cells 元素为 str（自动包 md）或已构造的 element dict。"""
    cols = []
    for i, item in enumerate(cells):
        els = [item] if isinstance(item, dict) else [_md_cell(str(item))]
        col: Dict[str, Any] = {
            "tag": "column",
            "width": "weighted",
            "weight": weights[i] if i < len(weights) else weights[-1],
            "vertical_align": "center",
            "elements": els,
        }
        if bg != "default":
            col["background_style"] = bg
        if center:
            col["horizontal_align"] = "center"
        cols.append(col)
    return {"tag": "column_set", "flex_mode": "stretch", "columns": cols}


def _stat_card(num: str, label: str, accent: str = "") -> Dict[str, Any]:
    """KPI 统计块的单元格内容：大号数字 + 小标签，居中。"""
    num_txt = f"**{accent}{num}**"
    return {
        "tag": "column",
        "width": "weighted",
        "weight": 1,
        "vertical_align": "center",
        "horizontal_align": "center",
        "background_style": "grey",
        "elements": [_md_cell(f"{num_txt}<br>{label}")],
    }


def build_card(
    deltas: List[Dict[str, Any]], snapshot_date: str, keyword: Optional[str] = None
) -> Dict[str, Any]:
    """构建飞书 interactive 卡片 payload。

    视觉设计（对齐飞书官方卡片设计规范）：
      1. 彩色头部：涨多红 / 跌多绿，标题含日期
      2. KPI 统计行：4 个灰底数据卡（模型数 / 条目数 / 涨 / 跌），居中大字
      3. 官方调价预警区（置顶）：🏛️ 每个官方源调价明细 + 渠道跟进状态
      4. 斑马纹三栏表格：表头灰底加粗，数据行灰白交替，按幅度降序
      5. 提醒区：💡 前缀单行短语
      6. 主按钮直达站点 + 灰色脚注（含关键词，规避 19024）
    """
    kw = keyword if keyword else os.environ.get("PRICE_KEYWORD", "官网价格")

    groups = _prepare_groups(deltas)
    consolidated: List[Dict[str, Any]] = [d for items in groups.values() for d in items]
    # 官方调价预警置顶：官方价是定价锚点，所有调整都必须人工跟进确认
    alerts = _official_price_alerts(deltas)

    ups = sum(1 for d in consolidated if (_pct(d.get("old"), d.get("new")) or 0) > 0)
    downs = sum(1 for d in consolidated if (_pct(d.get("old"), d.get("new")) or 0) < 0)

    def score(key: tuple) -> float:
        return max((abs(_pct(d.get("old"), d.get("new")) or 0) for d in groups[key]), default=0)

    ordered = sorted(groups.keys(), key=lambda k: (-score(k), k))

    # 中文市场惯例：涨红跌绿
    header_color = "red" if ups >= downs else "green"

    elements: List[Dict[str, Any]] = [
        # -- KPI 统计行 --
        {
            "tag": "column_set",
            "flex_mode": "stretch",
            "columns": [
                _stat_card(str(len(groups)), "变动模型"),
                _stat_card(str(len(consolidated)), "变动条目"),
                _stat_card(str(ups), "上涨", "🔺"),
                _stat_card(str(downs), "下跌", "🔻"),
            ],
        },
    ]

    # -- 官方调价预警区（置顶，KPI 之后、总表之前）--
    if alerts:
        elements.append({"tag": "hr"})
        alert_md = [f"**🏛️ 官方调价（{len(alerts)} 个模型，需跟进）**"]
        # 模型名顶格，明细行统一全角缩进（飞书 markdown 会吃掉 ASCII 前导空格）
        alert_md.extend(
            ln if ln.startswith("•") else f"　　{ln.lstrip()}"
            for ln in _official_alert_lines(alerts)
        )
        elements.append(
            {
                "tag": "div",
                "text": {"tag": "lark_md", "content": "\n".join(alert_md)},
            }
        )
    elif deltas:
        elements.append(
            {
                "tag": "div",
                "text": {
                    "tag": "lark_md",
                    "content": "⚠️ 本次未检出官网调价；以下为渠道/OpenRouter 挂牌价变动（非官网价）",
                },
            }
        )

    # -- 表头 --
    elements.append({"tag": "hr"})
    elements.append(_card_row(["**模型**", "**来源**", "**变动（入 / 出）**"], bg="grey"))

    # -- 斑马纹数据行 --
    for idx, key in enumerate(ordered):
        canon, src, cond = key
        items = sorted(groups[key], key=lambda x: _FIELD_ORDER.get(x.get("field") or "", 9))
        cells_txt = "\n".join(_delta_cell(d) for d in items)
        disp = _src_display(str(src), cond)
        bg = "grey" if idx % 2 == 0 else "default"
        elements.append(_card_row([f"**{canon}**", disp, cells_txt], bg=bg))

    reminders = _build_reminders(groups)
    if reminders:
        elements.append({"tag": "hr"})
        elements.append(
            {
                "tag": "div",
                "text": {"tag": "lark_md", "content": "\n".join(f"💡 {r}" for r in reminders)},
            }
        )

    elements.append({"tag": "hr"})
    elements.append(
        {
            "tag": "action",
            "actions": [
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "📊 查看完整对比与趋势图"},
                    "type": "primary",
                    "url": SITE_URL,
                }
            ],
        }
    )
    elements.append(
        {
            "tag": "note",
            "elements": [
                {
                    "tag": "plain_text",
                    "content": (
                        f"{snapshot_date} · 数据仅供参考，以厂商官网价格为准 · [关键词：{kw}]"
                    ),
                }
            ],
        }
    )

    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": header_color,
                "title": {
                    "tag": "plain_text",
                    "content": f"📊 Token 定价日报 · {snapshot_date}",
                },
            },
            "elements": elements,
        },
    }


def _webhook_config() -> Optional[Tuple[str, str]]:
    """返回 (url, type)；type ∈ {feishu, wecom}。未配置返回 None。"""
    feishu = os.environ.get("FEISHU_WEBHOOK_URL")
    if feishu:
        return feishu, "feishu"
    wecom = os.environ.get("WECOM_WEBHOOK_URL")
    if wecom:
        return wecom, "wecom"
    generic = os.environ.get("PRICE_WEBHOOK_URL")
    if generic:
        wh_type = os.environ.get("PRICE_WEBHOOK_TYPE", "feishu")
        return generic, wh_type
    return None


def _payload(msg: str, wh_type: str) -> Dict[str, Any]:
    if wh_type == "wecom":
        return {"msgtype": "markdown", "markdown": {"content": msg}}
    # 飞书必须用合法 msg_type（text/post/image/share_chat/interactive）。
    # 关键坑：非标准 msg_type="markdown" 时，飞书的自定义关键词校验不扫描
    # content.text（官方文档：关键词只对 text/title 类文本参数值生效），
    # 会导致消息必带关键词仍返回 code:19024 Key Words Not Found。
    return {"msg_type": "text", "content": {"text": msg}}


def _post(url: str, data: bytes) -> Tuple[bool, str]:
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read().decode("utf-8", "ignore")
        return True, body
    except urllib.error.HTTPError as exc:
        # 飞书机器人被拒（如 19007 Bot Not Enabled / 19021 加签失败）常返回 HTTP 400，
        # 响应体里才有真实错误码，必须读出，不能被异常信息掩盖。
        body = exc.read().decode("utf-8", "replace")
        logger.warning("webhook 返回 HTTP %s：%s", exc.code, body[:300])
        return False, body
    except Exception as exc:  # 网络/格式异常不应中断抓取主流程
        logger.warning("webhook 推送失败：%s", exc)
        return False, str(exc)


def _keyword_footer() -> str:
    """追加自定义关键词脚注，确保机器人开启关键词安全校验时所有消息类型都能过检。"""
    kw = os.environ.get("PRICE_KEYWORD", "官网价格")
    return f"[关键词：{kw}]"


def _send_feishu(msg: str, url: str) -> bool:
    """飞书发送纯文本（msg_type=text）。自动补齐关键词，所有非 0 返回打印原始响应。"""
    kw = os.environ.get("PRICE_KEYWORD", "官网价格")
    if kw and kw not in msg:
        msg = f"{msg}\n{_keyword_footer()}"
    ok, body = _post(url, json.dumps(_payload(msg, "feishu")).encode("utf-8"))
    compact = body.replace(" ", "")
    if ok and ('"code":0' in compact or '"StatusCode":0' in compact):
        logger.info("webhook 推送成功（feishu）：%s", body[:120])
        return True
    logger.warning("飞书 webhook 推送未成功（原始响应：%s）", body[:240])
    if "19024" in compact:
        logger.warning(
            "飞书 webhook 被拒（code:19024 = 自定义关键词未命中）。"
            "请将机器人【安全设置-自定义关键词】设为消息中包含的词（如「官网价格」），"
            "或通过 PRICE_KEYWORD 环境变量配置。"
        )
    elif "19021" in compact:
        logger.warning("飞书返回 19021 = 加签校验失败：代码不支持签名校验，请改用「自定义关键词」安全设置。")
    elif "19007" in compact:
        logger.warning(
            "飞书返回 19007 Bot Not Enabled = 机器人已被停用/移出群聊，或企业管理员禁用了自定义机器人。"
            "请到对应群【设置-群机器人】重新启用（或重新添加自定义机器人），必要时更新 GitHub Secret FEISHU_WEBHOOK_URL。"
        )
    return False


def _ensure_card_keyword(card: Dict[str, Any]) -> Dict[str, Any]:
    """确保卡片文本内含 PRICE_KEYWORD（默认「官网价格」），避免 19024。

    默认关键词已自然融入底部 note（如「官网价格提醒」）；
    仅当用户自定义了特殊关键词且卡片中不存在时，才附加到 note 末尾，
    不破坏卡片版式。
    """
    kw = os.environ.get("PRICE_KEYWORD", "官网价格")
    if not kw or kw in json.dumps(card, ensure_ascii=False):
        return card
    for el in reversed(card.get("card", {}).get("elements", [])):
        if el.get("tag") == "note":
            for sub in el.get("elements", []):
                if sub.get("tag") == "plain_text":
                    sub["content"] = f"{sub.get('content', '')} · {kw}"
                    return card
    card.setdefault("card", {}).setdefault("elements", []).append(
        {"tag": "note", "elements": [{"tag": "plain_text", "content": kw}]}
    )
    return card


def _send_feishu_card(card: Dict[str, Any], fallback_msg: str, url: str) -> bool:
    """飞书发送：优先 interactive 卡片，失败自动降级为纯文本兜底。"""
    card = _ensure_card_keyword(card)
    ok, body = _post(url, json.dumps(card, ensure_ascii=False).encode("utf-8"))
    compact = body.replace(" ", "")
    if ok and ('"code":0' in compact or '"StatusCode":0' in compact):
        logger.info("webhook 推送成功（feishu card）：%s", body[:120])
        return True
    logger.warning("feishu 卡片推送未成功（%s），降级为纯文本", body[:200])
    return _send_feishu(fallback_msg, url)


def _send_feishu_prefer_card(card: Dict[str, Any], fallback_msg: str, url: str, wh_type: str) -> bool:
    """飞书走卡片，企微/其他走原 markdown 文本。"""
    if wh_type == "feishu":
        return _send_feishu_card(card, fallback_msg, url)
    return send_webhook(fallback_msg, url, wh_type)


def _price_change_md_rows(
    items: List[Dict[str, Any]],
    cur_sign: str,
    old_key: str = "old",
    new_key: str = "new",
    label_key: str = "field_cn",
) -> List[Dict[str, Any]]:
    """渲染「计费项 | 现价 → 新价 | 涨跌幅」三栏行（右对齐涨跌幅）。"""
    rows: List[Dict[str, Any]] = []
    for f in items:
        old_v, new_v = f.get(old_key), f.get(new_key)
        old_s = f"{cur_sign}{old_v:g}" if isinstance(old_v, (int, float)) else "—"
        new_s = f"{cur_sign}{new_v:g}" if isinstance(new_v, (int, float)) else "—"
        pct = f.get("pct")
        if not isinstance(pct, (int, float)):
            pct = _pct(old_v, new_v)
        pct_s = f"{pct:+.0f}%" if isinstance(pct, (int, float)) else "—"
        color = "red" if (pct or 0) > 0 else ("green" if (pct or 0) < 0 else "grey")
        label = str(f.get(label_key) or f.get("label") or "")
        # 缩短超长标签避免折行
        label = label.replace("缓存存储（$/1M/小时）", "缓存存储/时")
        rows.append(
            {
                "tag": "column_set",
                "flex_mode": "stretch",
                "columns": [
                    {
                        "tag": "column", "width": "weighted", "weight": 26,
                        "vertical_align": "center",
                        "elements": [{"tag": "markdown", "content": label}],
                    },
                    {
                        "tag": "column", "width": "weighted", "weight": 46,
                        "vertical_align": "center",
                        "elements": [{"tag": "markdown", "content": f"{old_s} → **{new_s}**"}],
                    },
                    {
                        "tag": "column", "width": "weighted", "weight": 28,
                        "vertical_align": "center", "horizontal_align": "right",
                        "elements": [
                            {"tag": "markdown", "content": f"<font color='{color}'>{pct_s}</font>"}
                        ],
                    },
                ],
            }
        )
    return rows


def _card_footer(note_text: str) -> List[Dict[str, Any]]:
    return [
        {"tag": "hr"},
        {
            "tag": "action",
            "actions": [
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "查看官网实时价格对比"},
                    "type": "primary",
                    "url": SITE_URL,
                }
            ],
        },
        {"tag": "note", "elements": [{"tag": "plain_text", "content": note_text}]},
    ]


def _build_simple_card(template: str, title: str, elements: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {"template": template, "title": {"tag": "plain_text", "content": title}},
            "elements": elements,
        },
    }


_PROMO_FIELD_ORDER = [
    ("input", "输入"),
    ("output", "输出"),
    ("cache_hit", "缓存命中"),
    ("cache_storage", "缓存存储/时"),
    ("cache_write", "缓存写入"),
]
_PROMO_FIELD_LABELS = dict(_PROMO_FIELD_ORDER)


def _md_weight_col(content: str, weight: int = 50, align: str = "left") -> Dict[str, Any]:
    return {
        "tag": "column",
        "width": "weighted",
        "weight": weight,
        "vertical_align": "top",
        "horizontal_align": align,
        "elements": [{"tag": "markdown", "content": content}],
    }


def _promo_source_tag(src_label: str) -> str:
    """卡片展示用来源短标签：官网同价合并优先标官方价，单独来源标中文名。"""
    if "Google Gemini" in src_label:
        return "Google 官方价"
    if "Model Garden" in src_label or "模型广场" in src_label:
        return "Google Cloud 模型广场"
    return src_label.split(" / ")[0] if src_label else "厂商官网"


def _promo_check_url(a: Dict[str, Any]) -> str:
    if a.get("url"):
        return str(a["url"])
    if "Gemini" in str(a.get("model") or ""):
        return "https://ai.google.dev/gemini-api/docs/pricing"
    return SITE_URL


def build_promo_card(
    alerts: List[Dict[str, Any]], snapshot_date: str, keyword: Optional[str] = None
) -> Dict[str, Any]:
    """促销到期提醒卡片（C 版风格）：左现价、右恢复后标准价的灰底双栏对照面板。"""
    kw = keyword if keyword else os.environ.get("PRICE_KEYWORD", "官网价格")
    days_left = min((int(a.get("days_left") or 0) for a in alerts), default=0)
    template = "red" if days_left < 0 else "indigo"
    title = (
        f"⏰ 官网优惠价已到期（{len(alerts)} 款待核对）"
        if days_left < 0 else
        f"⏰ 官网优惠价倒计时（剩 {days_left} 天）"
    )
    elements: List[Dict[str, Any]] = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": (
                    f"**{days_left} 天后恢复标准价**。左列为当前优惠价，右列为恢复后的官网价"
                    "（USD / 百万 tokens）。"
                    if days_left >= 0 else
                    "左列为当前挂出价，右列为官网小字标注的标准价（USD / 百万 tokens），请尽快核对。"
                ),
            },
        }
    ]
    for a in alerts:
        fm = {f.get("field"): f for f in (a.get("fields") or []) if isinstance(f, dict)}
        # 兼容无 field 键的历史记录：按 label 兜底映射
        if not fm:
            for f in a.get("fields") or []:
                lbl = str(f.get("label") or "")
                key = next((k for k, v in _PROMO_FIELD_LABELS.items() if v == lbl), lbl)
                fm[key] = f
        src_tag = _promo_source_tag(str(a.get("source_label") or ""))
        check_url = _promo_check_url(a)
        elements.append({"tag": "hr"})
        elements.append({
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": (
                    f"**{a.get('model')}**　<font color='grey'>{src_tag} · </font>"
                    f"[核对官网 ↗]({check_url})"
                ),
            },
        })
        left_lines = ["<font color='grey'>现在优惠价</font>"]
        right_lines = [
            f"<font color='red'>{a.get('until')} 后标准价</font>" if a.get("until")
            else "<font color='red'>恢复后标准价</font>"
        ]
        for key, short_lbl in _PROMO_FIELD_ORDER:
            f = fm.get(key)
            if not f:
                continue
            cur_v, after_v = f.get("current"), f.get("after")
            cur_s = f"${cur_v:g}" if isinstance(cur_v, (int, float)) else "—"
            after_s = f"${after_v:g}" if isinstance(after_v, (int, float)) else "—"
            left_lines.append(f"{short_lbl}　{cur_s}")
            right_lines.append(f"{short_lbl}　<font color='red'>**{after_s}**</font>")
        # 兜底：若按 field 未取到任何值，把现有 fields 全部展示，绝不发空面板
        if len(left_lines) == 1 and a.get("fields"):
            for f in a["fields"]:
                lbl = str(f.get("label") or "").replace("缓存存储（$/1M/小时）", "缓存存储/时")
                cur_v, after_v = f.get("current"), f.get("after")
                cur_s = f"${cur_v:g}" if isinstance(cur_v, (int, float)) else "—"
                after_s = f"${after_v:g}" if isinstance(after_v, (int, float)) else "—"
                left_lines.append(f"{lbl}　{cur_s}")
                right_lines.append(f"{lbl}　<font color='red'>**{after_s}**</font>")
        elements.append({
            "tag": "column_set",
            "flex_mode": "stretch",
            "background_style": "grey",
            "columns": [
                _md_weight_col("\n".join(left_lines), 50),
                _md_weight_col("\n".join(right_lines), 50),
            ],
        })
    elements.extend(
        _card_footer(f"{snapshot_date} · {kw}提醒 · 数据来自官网促销小字（存储单位 USD/百万 tokens/时）")
    )
    return _build_simple_card(template, title, elements)


_OFFICIAL_PAGE_URL = {
    "openai": "https://developers.openai.com/zh-Hans/api/docs/pricing",
    "anthropic": "https://platform.claude.com/docs/en/about-claude/pricing",
    "gemini": "https://ai.google.dev/gemini-api/docs/pricing",
    "google": "https://ai.google.dev/gemini-api/docs/pricing",
    "grok": "https://docs.x.ai/developers/pricing",
    "deepseek": "https://api-docs.deepseek.com/quick_start/pricing",
    "deepseek_us": "https://api-docs.deepseek.com/quick_start/pricing",
    "bigmodel": "https://bigmodel.cn/pricing",
    "zai": "https://docs.z.ai/guides/overview/pricing",
    "kimi": "https://platform.kimi.com/docs/pricing/chat",
    "minimax": "https://platform.minimax.cn/docs/pricing/overview?tab=api-enterprise",
}


def _official_url(src: str, fallback: str = SITE_URL) -> str:
    return _OFFICIAL_PAGE_URL.get(str(src or "").strip(), fallback)


def _grey_panel(left_lines: List[str], right_lines: List[str]) -> Dict[str, Any]:
    """C 版标志性灰底双栏面板。"""
    return {
        "tag": "column_set",
        "flex_mode": "stretch",
        "background_style": "grey",
        "columns": [
            _md_weight_col("\n".join(left_lines), 50),
            _md_weight_col("\n".join(right_lines), 50),
        ],
    }


def _model_head_div(title: str, tag: str, url: str, link_text: str) -> Dict[str, Any]:
    return {
        "tag": "div",
        "text": {
            "tag": "lark_md",
            "content": f"**{title}**　<font color='grey'>{tag} · </font>[{link_text} ↗]({url})",
        },
    }


def build_official_changes_card(
    deltas: List[Dict[str, Any]], snapshot_date: str, keyword: Optional[str] = None
) -> Dict[str, Any]:
    """官网原厂价格变动卡片（C 版统一风格，橙色头部：左调整前 / 右调整后）。"""
    kw = keyword if keyword else os.environ.get("PRICE_KEYWORD", "官网价格")
    # 按模型分组，再按档位分子面板，避免同一模型多档拆成多块重复模型名
    by_model: Dict[Tuple[str, str], Dict[str, List[Dict[str, Any]]]] = {}
    model_src: Dict[str, str] = {}
    model_order: List[Tuple[str, str]] = []
    for d in deltas:
        canon = str(d.get("canonical") or "")
        src = str(d.get("source") or "")
        field = str(d.get("field") or "")
        old_v, new_v = d.get("old"), d.get("new")
        if not is_official_source(canon, src) or field not in _PRICE_FIELD_CN:
            continue
        if not isinstance(old_v, (int, float)) or not isinstance(new_v, (int, float)) or old_v == new_v:
            continue
        cond = str(d.get("condition") or "").strip()
        mkey = (canon, src)
        if mkey not in by_model:
            by_model[mkey] = {}
            model_src[canon] = src
            model_order.append(mkey)
        by_model[mkey].setdefault(cond, []).append(
            {
                "label": _PRICE_FIELD_CN.get(field, field),
                "old": float(old_v),
                "new": float(new_v),
                "pct": _pct(old_v, new_v),
                "cur": str(d.get("currency") or "USD").upper(),
            }
        )

    n_models = len(model_order)
    item_count = sum(len(items) for k in model_order for items in by_model[k].values())
    elements: List[Dict[str, Any]] = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": (
                    f"本次共 **{n_models}** 款官网原厂模型调价（{item_count} 项）。"
                    "左列为调整前价格，右列为调整后价格（涨幅红 / 跌幅绿）。"
                ),
            },
        }
    ]
    for canon, src in model_order:
        conds = by_model[(canon, src)]
        src_lbl = SOURCE_LABELS.get(src, src)
        elements.append({"tag": "hr"})
        elements.append(
            _model_head_div(canon, src_lbl, _official_url(src), "核对官网")
        )
        for cond, items in conds.items():
            cond_txt = cond if cond and cond != "default" else "标准档"
            sign = _CUR_SIGN.get(items[0]["cur"], "$")
            if cond_txt != "标准档" or len(conds) > 1:
                elements.append(
                    {
                        "tag": "div",
                        "text": {
                            "tag": "lark_md",
                            "content": f"<font color='grey'>档位：{cond_txt}（{items[0]['cur']} / 百万 tokens）</font>",
                        },
                    }
                )
            left_lines = ["<font color='grey'>调整前</font>"]
            right_lines = ["<font color='grey'>调整后</font>"]
            for f in items:
                left_lines.append(f"{f['label']}　{sign}{f['old']:g}")
                pct = f.get("pct")
                color = "red" if (pct or 0) > 0 else "green"
                pct_s = f"{pct:+.0f}%" if isinstance(pct, (int, float)) else ""
                pct_seg = f"（{pct_s}）" if pct_s else ""
                right_lines.append(
                    f"{f['label']}　<font color='{color}'>**{sign}{f['new']:g}{pct_seg}**</font>"
                )
            elements.append(_grey_panel(left_lines, right_lines))
    elements.extend(_card_footer(f"{snapshot_date} · {kw}变动 · 仅含厂商官网价，不含渠道与云平台转售价"))
    return _build_simple_card("orange", f"🔔 官网价格变动（{n_models} 款）", elements)


def _load_prices_lookup() -> Dict[str, List[Dict[str, Any]]]:
    """尽力读取当前官网价格快照，给 official_changes 新上架条目补齐价格面板数据。"""
    repo_data = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "prices.json")
    for path in ("data/prices.json", repo_data):
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
            rows = raw if isinstance(raw, list) else (raw.get("records") or raw.get("prices") or [])
            lookup: Dict[str, List[Dict[str, Any]]] = {}
            for r in rows:
                if isinstance(r, dict) and r.get("canonical"):
                    lookup.setdefault(str(r["canonical"]), []).append(r)
            return lookup
        except (OSError, ValueError):
            continue
    return {}


def build_new_models_card(
    registered: List[Dict[str, Any]],
    extra: List[Dict[str, Any]],
    snapshot_date: str,
    keyword: Optional[str] = None,
    price_lookup: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """官网新模型上新卡片（C 版统一风格，绿色头部：左档位 / 右官网定价）。"""
    kw = keyword if keyword else os.environ.get("PRICE_KEYWORD", "官网价格")
    if price_lookup is None:
        price_lookup = _load_prices_lookup()
    seen: set[str] = set()
    # 统一收集模型块：(name, src_id, src_label, [(档位, 价格markdown), ...] 或 None)
    blocks: List[Tuple[str, str, str, Optional[List[Tuple[str, str]]]]] = []

    def _mk_price(inp_v: Any, out_v: Any, cur: str = "USD") -> str:
        sym = _CUR_SIGN.get(str(cur or "USD").upper(), "$")
        inp_s = f"{sym}{inp_v:g}" if isinstance(inp_v, (int, float)) else "—"
        out_s = f"{sym}{out_v:g}" if isinstance(out_v, (int, float)) else "—"
        return f"输入 **{inp_s}** · 输出 **{out_s}**"

    for c in registered:
        name = str(c.get("canonical") or c.get("name") or c.get("id") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        src = str(c.get("official_source") or c.get("source") or "")
        src_lbl = SOURCE_LABELS.get(src, "厂商官网")
        t_obj = c.get("tiers")
        raw_tiers: List[Any] = t_obj if isinstance(t_obj, list) else []
        tiers: List[Tuple[str, str]] = []
        for t in raw_tiers:
            cond = str(t.get("condition") or "default")
            cond_lbl = cond if cond and cond != "default" else "标准档"
            tiers.append((cond_lbl, _mk_price(t.get("input_price"), t.get("output_price"), "USD")))
        if not tiers and c.get("input_usd_per_m") is not None and c.get("output_usd_per_m") is not None:
            tiers.append(("标准档", _mk_price(c.get("input_usd_per_m"), c.get("output_usd_per_m"), "USD")))
        blocks.append((name, src, src_lbl, tiers or None))

    for e in extra:
        name = str(e.get("canonical") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        src = str(e.get("source") or "")
        src_lbl = str(e.get("source_label") or SOURCE_LABELS.get(src, "厂商官网"))
        uniq: List[Tuple[str, str]] = []
        seen_cond: set[str] = set()
        for r in price_lookup.get(name, []):
            if src and str(r.get("source") or "") != src:
                continue
            cond = str(r.get("condition") or "标准档")
            cond_lbl = cond if cond != "default" else "标准档"
            if cond_lbl in seen_cond:
                continue
            seen_cond.add(cond_lbl)
            uniq.append((cond_lbl, _mk_price(r.get("input"), r.get("output"), str(r.get("currency") or "USD"))))
        blocks.append((name, src, src_lbl, uniq or None))

    elements: List[Dict[str, Any]] = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"本次发现 **{len(seen)}** 个厂商官网新上架型号，价格单位：每百万 tokens（币种按符号区分）。",
            },
        }
    ]
    for name, src, src_lbl, block_tiers in blocks:
        elements.append({"tag": "hr"})
        elements.append(_model_head_div(name, src_lbl, _official_url(src), "查看官网"))
        left_lines = ["<font color='grey'>计费档位</font>"]
        right_lines = ["<font color='grey'>官网定价</font>"]
        if block_tiers:
            for cond_lbl, price_md in block_tiers:
                left_lines.append(cond_lbl)
                right_lines.append(price_md)
        else:
            left_lines.append("标准档")
            right_lines.append("<font color='grey'>已上架官网价格表，点上方链接查看报价</font>")
        elements.append(_grey_panel(left_lines, right_lines))

    elements.extend(
        _card_footer(f"{snapshot_date} · {kw}上新 · 均为厂商官网新上架型号，不含渠道新货")
    )
    return _build_simple_card("green", f"🆕 官网新模型上新（{len(seen)} 个）", elements)


def send_webhook(msg: str, url: str, wh_type: str) -> bool:
    """POST 消息到 webhook，返回是否成功。"""
    if wh_type == "feishu":
        return _send_feishu(msg, url)
    ok, body = _post(url, json.dumps(_payload(msg, wh_type)).encode("utf-8"))
    if ok:
        logger.info("webhook 推送成功（%s）：%s", wh_type, body[:120])
    return ok


def _channel_follow_message(
    results: List[Dict[str, Any]], snapshot_date: str
) -> str:
    """渠道跟进监督结果 → 纯文本消息。按状态分组，便于快速定位未跟进渠道。"""
    lines: List[str] = [f"【报价监督 · 渠道跟进】{snapshot_date}"]
    _MARK = {"已跟进": "✅", "幅度背离": "⚠️", "未跟进": "❌"}
    _ORDER = ["已跟进", "幅度背离", "未跟进"]
    for r in results:
        canon = str(r.get("canonical") or "")
        field_cn = str(r.get("field_cn") or r.get("field") or "")
        cur = str(r.get("currency") or "")
        old_v, new_v = r.get("official_old"), r.get("official_new")
        pct = r.get("official_pct")
        arrow = ""
        if pct is not None:
            arrow = "↑" if pct > 0 else "↓"
        seg = f"• {canon} · {field_cn} {old_v}→{new_v}{arrow}{abs(pct or 0):.0f}%"
        lines.append(seg)
        by_status: Dict[str, List[str]] = {}
        for c in r.get("channels") or []:
            by_status.setdefault(str(c.get("status") or "未跟进"), []).append(
                str(c.get("source") or "")
            )
        for status in _ORDER:
            srcs = by_status.get(status)
            if not srcs:
                continue
            names = "、".join(SOURCE_LABELS.get(s, s) for s in srcs)
            lines.append(f"  {_MARK[status]} {status}：{names}")
    return "\n".join(lines)


def notify_channel_follow(
    results: List[Dict[str, Any]], snapshot_date: str
) -> bool:
    """渠道跟进监督结果飞书推送入口。

    无结果或未配置 webhook 时静默返回 False，不阻断主流程。
    """
    if not results:
        return False
    cfg = _webhook_config()
    if not cfg:
        logger.info("未配置 webhook（FEISHU_WEBHOOK_URL/WECOM_WEBHOOK_URL），跳过渠道跟进监督推送")
        return False
    url, wh_type = cfg
    msg = _channel_follow_message(results, snapshot_date)
    return send_webhook(msg, url, wh_type)


def notify_price_changes(deltas: List[Dict[str, Any]], snapshot_date: str) -> bool:
    """入口：有变动且配置了 webhook 时推送；否则静默返回 False。

    Args:
        deltas: store.compare_previous 返回的变动项列表
        snapshot_date: 快照日期（YYYY-MM-DD）
    Returns:
        是否实际发送了推送。
    """
    if not deltas:
        return False
    cfg = _webhook_config()
    if not cfg:
        logger.info("未配置 webhook（FEISHU_WEBHOOK_URL/WECOM_WEBHOOK_URL），跳过价格变动推送")
        return False
    url, wh_type = cfg
    msg = build_message(deltas, snapshot_date)
    if wh_type == "feishu":
        card = build_card(deltas, snapshot_date)
        return _send_feishu_card(card, msg, url)
    return send_webhook(msg, url, wh_type)


def _new_model_message(cands: List[Dict[str, Any]], snapshot_date: str) -> str:
    """新模型雷达候选 → 纯文本消息（只报疑似旗舰，避免噪声刷屏）。"""
    lines: List[str] = [f"【新模型雷达】{snapshot_date} 发现 {len(cands)} 个未登记候选"]
    for c in cands:
        inp = c.get("input_usd_per_m")
        out = c.get("output_usd_per_m")
        price = "—"
        if inp is not None and out is not None:
            price = f"${float(inp):g}/${float(out):g}"
        lines.append(
            f"• {c.get('name')}（{c.get('id')}）· {c.get('family') or c.get('provider')}"
            f" · {c.get('created') or '?'} 上架 · {price}"
        )
    lines.append("→ 待人工确认后登记 config/new_models.yml 并补官网抓取/白名单")
    lines.append(_keyword_footer())
    return "\n".join(lines)


def notify_new_models(res: Dict[str, Any], snapshot_date: str) -> bool:
    """新模型雷达告警入口：有疑似旗舰候选且配置了 webhook 时推送。

    雷达只负责「发现」，是否收录由人工拍板（收录范围/展示名/厂商归属需判断），
    因此这里不自动改 config/，只推送结论 + 提示登记路径。
    """
    if not res:
        return False
    cands = [c for c in (res.get("candidates") or []) if c.get("flagship")]
    if not cands:
        return False
    cfg = _webhook_config()
    if not cfg:
        logger.info("未配置 webhook（FEISHU_WEBHOOK_URL/WECOM_WEBHOOK_URL），跳过新模型雷达推送")
        return False
    url, wh_type = cfg
    return send_webhook(_new_model_message(cands, snapshot_date), url, wh_type)


def _auto_registered_message(registered: List[Dict[str, Any]], snapshot_date: str) -> str:
    """自动登记回执 → 纯文本消息（登记已完成，次日进价格表）。"""
    lines = [f"✅ 官网新模型自动登记 {snapshot_date}（{len(registered)} 个）"]
    for c in registered:
        inp = c.get("input_usd_per_m")
        out = c.get("output_usd_per_m")
        price = f"${float(inp):g}/${float(out):g}" if inp is not None and out is not None else "—"
        lines.append(
            f"• {c.get('name')}（{c.get('id')}）· {c.get('family') or c.get('vendor')}"
            f" · {c.get('created') or '?'} 上架 · {price}"
        )
    lines.append("已按官网实时价写入卡片目录并生效；详情见站点与 REPORT.md")
    lines.append(_keyword_footer())
    return "\n".join(lines)


def notify_auto_registered(registered: List[Dict[str, Any]], snapshot_date: str) -> bool:
    """自动登记回执推送入口（兼容旧调用）；正式新品推送请用 notify_official_new_models。"""
    return notify_official_new_models(registered, snapshot_date)


_PRICE_FIELD_CN = {
    "input": "输入",
    "output": "输出",
    "cache_hit": "缓存命中",
    "cache_write": "缓存写入",
}
_CUR_SIGN = {"USD": "$", "CNY": "¥", "USDT": "$"}


def _fmt_money(val: Any, cur: str) -> str:
    sign = _CUR_SIGN.get(str(cur or "").upper(), "")
    if isinstance(val, (int, float)):
        return f"{sign}{val:g}" if sign else f"{val:g} {cur}".strip()
    return str(val)


def _official_price_changes_message(deltas: List[Dict[str, Any]], snapshot_date: str) -> Tuple[str, int]:
    """仅官网原厂价的调价明细（按 模型+来源+档位 聚合），绝不混入渠道/云转售报价。"""
    grouped: Dict[Tuple[str, str, str], List[str]] = {}
    order: List[Tuple[str, str, str]] = []
    for d in deltas:
        canon = str(d.get("canonical") or "")
        src = str(d.get("source") or "")
        field = str(d.get("field") or "")
        if not is_official_source(canon, src):
            continue
        if field not in _PRICE_FIELD_CN:
            continue
        old_v, new_v = d.get("old"), d.get("new")
        if old_v is None or new_v is None or old_v == new_v:
            continue
        try:
            pct = round((float(new_v) - float(old_v)) / float(old_v) * 100, 2)
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        cur = str(d.get("currency") or "USD")
        cond = str(d.get("condition") or "").strip()
        key = (canon, SOURCE_LABELS.get(src, src), cond)
        seg = f"{_PRICE_FIELD_CN[field]} {_fmt_money(old_v, cur)}→{_fmt_money(new_v, cur)}（{pct:+.2f}%）"
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(seg)

    model_keys = {(k[0], k[1]) for k in order}
    item_count = sum(len(v) for v in grouped.values())
    lines = [f"🔔 官网价格变动 {snapshot_date}（{len(model_keys)} 款模型 / {item_count} 处调价）"]
    for (canon, src_lbl, cond) in order:
        suffix = f"｜{cond}" if cond and cond != "default" else ""
        lines.append(f"• {canon}（{src_lbl}）{suffix}")
        lines.append("  " + "；".join(grouped[(canon, src_lbl, cond)]))
    lines.append("仅含厂商官网原厂价变动，不含渠道及云平台转售报价")
    lines.append(_keyword_footer())
    return "\n".join(lines), len(order)


def notify_official_price_changes(deltas: List[Dict[str, Any]], snapshot_date: str) -> bool:
    """官网原厂价格变动推送：没有官网调价时静默跳过，绝不发送空卡或渠道变动卡。"""
    msg, model_n = _official_price_changes_message(deltas, snapshot_date)
    if model_n == 0:
        logger.info("无官网原厂价格变动，跳过官网调价推送")
        return False
    cfg = _webhook_config()
    if not cfg:
        logger.info("未配置 webhook，跳过官网价格变动推送")
        return False
    url, wh_type = cfg
    card = build_official_changes_card(deltas, snapshot_date)
    return _send_feishu_prefer_card(card, msg, url, wh_type)


def _official_new_models_message(
    registered: List[Dict[str, Any]],
    extra: List[Dict[str, Any]],
    snapshot_date: str,
) -> str:
    """新模型上新消息：自动登记的官网新型号（含各档位价）+ 国内官网当日首次上架条目。"""
    lines = [f"🆕 官网新模型上新 {snapshot_date}"]
    seen: set[str] = set()
    body: List[str] = []
    for c in registered:
        name = str(c.get("canonical") or c.get("name") or c.get("id") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        src_lbl = SOURCE_LABELS.get(str(c.get("official_source") or c.get("source") or ""), "厂商官网")
        body.append(f"• {name}（{src_lbl}）")
        tiers = c.get("tiers") if isinstance(c.get("tiers"), list) else []
        if tiers:
            for t in tiers:
                cond = str(t.get("condition") or "default")
                cond_lbl = f"{cond}：" if cond and cond != "default" else "标准档："
                inp = _fmt_money(t.get("input_price"), "USD")
                out = _fmt_money(t.get("output_price"), "USD")
                seg = f"  {cond_lbl}输入 {inp} / 输出 {out}"
                ch, cw = t.get("cache_hit"), t.get("cache_write")
                extras = []
                if isinstance(ch, (int, float)):
                    extras.append(f"缓存命中 {_fmt_money(ch, 'USD')}")
                if isinstance(cw, (int, float)):
                    extras.append(f"缓存写入 {_fmt_money(cw, 'USD')}")
                if extras:
                    seg += "（" + "，".join(extras) + "）"
                body.append(seg)
        else:
            inp_raw = c.get("input_usd_per_m")
            out_raw = c.get("output_usd_per_m")
            if inp_raw is not None and out_raw is not None:
                body.append(f"  标准档：输入 {_fmt_money(inp_raw, 'USD')} / 输出 {_fmt_money(out_raw, 'USD')}")

    for e in extra:
        name = str(e.get("canonical") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        src_lbl = str(e.get("source_label") or SOURCE_LABELS.get(str(e.get("source") or ""), "厂商官网"))
        body.append(f"• {name}（{src_lbl}）官网新上架")

    total = len(seen)
    lines[0] = f"🆕 官网新模型上新 {snapshot_date}（{total} 个）"
    lines.extend(body)
    lines.append("以上均为厂商官网新上架型号（渠道源新货不推送）")
    lines.append(_keyword_footer())
    return "\n".join(lines)


def notify_official_new_models(
    registered: List[Dict[str, Any]],
    snapshot_date: str,
    extra: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """新模型上新推送入口：无官网新品时不推送。"""
    extra = extra or []
    if not registered and not extra:
        return False
    cfg = _webhook_config()
    if not cfg:
        logger.info("未配置 webhook，跳过新模型上新推送")
        return False
    url, wh_type = cfg
    msg = _official_new_models_message(registered, extra, snapshot_date)
    card = build_new_models_card(registered, extra, snapshot_date)
    return _send_feishu_prefer_card(card, msg, url, wh_type)


def _promo_alerts_message(alerts: List[Dict[str, Any]], snapshot_date: str) -> str:
    """官方优惠期到期提醒 → 纯文本消息（需人工调价）。"""
    try:
        from core import promo_watch

        lines = [f"⏰ 官方优惠期到期提醒 {snapshot_date}（{len(alerts)} 个模型需调价）"]
        lines.extend(promo_watch.format_lines(alerts))
        lines.append("以上为官网小字标明的促销截止日，请在生效日前核对并调整价格")
        lines.append(_keyword_footer())
        return "\n".join(lines).replace("**", "")
    except Exception:
        return f"⏰ 官方优惠期到期提醒 {snapshot_date}：{len(alerts)} 个模型需调价\n{_keyword_footer()}"


_PROMO_MILESTONE_DAYS = {14, 7, 3, 1, 0}


def _promo_stage(days_left: int) -> Optional[str]:
    if days_left in _PROMO_MILESTONE_DAYS:
        return f"d{days_left}"
    if days_left < 0:
        return "expired"
    return None


def notify_promo_alerts(
    alerts: List[Dict[str, Any]],
    snapshot_date: str,
    state_path: Optional[str] = None,
) -> bool:
    """促销到期提醒推送入口。

    给定 state_path 时按节点去重：首次发现推一次，其后仅在剩 14/7/3/1/0 天及首次过期时推，
    避免同一条促销在截止前 30 天内每天重复刷屏。仅推送成功后才写状态。
    """
    if not alerts:
        return False

    state: Dict[str, List[str]] = {}
    if state_path and os.path.exists(state_path):
        try:
            with open(state_path, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                state = {str(k): list(v) for k, v in raw.items() if isinstance(v, list)}
        except (OSError, ValueError):
            state = {}

    to_push: List[Dict[str, Any]] = []
    to_mark: Dict[str, List[str]] = {}
    for a in alerts:
        key = f"{a.get('model')}|{a.get('until')}"
        days_left = int(a.get("days_left") or 0)
        prev_stages = state.get(key, [])
        stage = _promo_stage(days_left)
        should = False
        stages_now: List[str] = []
        if not prev_stages:
            should = True
            stages_now = [s for s in (stage, f"seen_d{days_left}") if s]
        elif stage and stage not in prev_stages:
            should = True
            stages_now = [stage]
        if should:
            to_push.append(a)
            to_mark[key] = stages_now

    if not to_push:
        logger.info("促销提醒均处于已推送节点，本轮跳过（共 %d 条候选）", len(alerts))
        return False

    cfg = _webhook_config()
    if not cfg:
        logger.info("未配置 webhook（FEISHU_WEBHOOK_URL/WECOM_WEBHOOK_URL），跳过促销到期推送")
        return False
    url, wh_type = cfg
    msg = _promo_alerts_message(to_push, snapshot_date)
    card = build_promo_card(to_push, snapshot_date)
    ok = _send_feishu_prefer_card(card, msg, url, wh_type)
    if ok and state_path:
        for key, stages in to_mark.items():
            merged = state.get(key, [])
            for s in stages:
                if s not in merged:
                    merged.append(s)
            state[key] = merged
        try:
            parent = os.path.dirname(state_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
        except OSError as exc:
            logger.warning("写促销提醒去重状态失败: %s", exc)
    return ok
