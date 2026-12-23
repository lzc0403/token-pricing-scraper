"""持久化：写出全量 / watchlist 的 JSON 与 CSV，并对比历史价格变动。"""

from __future__ import annotations

import csv
import json
import os
import glob
import shutil
from typing import Any, Dict, List, Optional

# 输出字段顺序（全量）
PRICE_FIELDS = [
    "source",
    "model_raw",
    "input",
    "output",
    "cache_hit",
    "cache_write",
    "cache_storage",
    "context",
    "condition",
    "unit",
    "currency",
    "input_rmb",
    "output_rmb",
    "canonical",
]

WATCH_FIELDS = PRICE_FIELDS + ["is_lowest_input"]


def _ensure_dir(out_dir: str) -> None:
    os.makedirs(out_dir, exist_ok=True)


def _write_json(path: str, data: Any) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _write_csv(path: str, rows: List[Dict[str, Any]], fields: List[str]) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in fields})


def _mark_lowest(watchlist: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """为 watchlist 每条记录标注 `is_lowest_input`（跨源同一 canonical 的最低输入价）。"""
    by_canon: Dict[str, List[Dict[str, Any]]] = {}
    for r in watchlist:
        c = r.get("canonical")
        if c:
            by_canon.setdefault(c, []).append(r)

    for recs in by_canon.values():
        inputs: List[float] = []
        for r in recs:
            v = r.get("input_rmb")
            if v is not None:
                inputs.append(v)
        min_in = min(inputs) if inputs else None
        for r in recs:
            is_low = (
                r.get("input_rmb") is not None
                and min_in is not None
                and r.get("input_rmb") == min_in
            )
            r["is_lowest_input"] = "yes" if is_low else "no"
    return watchlist


def write_outputs(records: List[Dict[str, Any]], out_dir: str) -> Dict[str, str]:
    """写出 prices.* 与 watchlist.* 到 out_dir。

    Returns:
        各产物文件路径 dict。
    """
    _ensure_dir(out_dir)

    watchlist = [r for r in records if r.get("canonical") is not None]
    watchlist_sorted = sorted(watchlist, key=lambda r: (r.get("source", ""), r.get("canonical", "")))
    _mark_lowest(watchlist_sorted)

    prices_path = os.path.join(out_dir, "prices.json")
    prices_csv = os.path.join(out_dir, "prices.csv")
    watch_path = os.path.join(out_dir, "watchlist.json")
    watch_csv = os.path.join(out_dir, "watchlist.csv")

    _write_json(prices_path, records)
    _write_csv(prices_csv, records, PRICE_FIELDS)
    _write_json(watch_path, watchlist_sorted)
    _write_csv(watch_csv, watchlist_sorted, WATCH_FIELDS)

    return {
        "prices.json": prices_path,
        "prices.csv": prices_csv,
        "watchlist.json": watch_path,
        "watchlist.csv": watch_csv,
    }


def archive_snapshot(out_dir: str, date_str: Optional[str] = None) -> Optional[str]:
    """每日抓取时归档当前 prices.json 快照到 data/history/YYYY-MM-DD.json。

    用于历史价格趋势图的时间维度数据源。同一天多次抓取只保留最新一次
    （覆盖写），避免 CI 重跑产生重复点。

    Args:
        out_dir: data/ 目录
        date_str: 日期字符串（默认今天，格式 YYYY-MM-DD）
    Returns:
        归档文件路径，或 None（无 prices.json 时）
    """
    from datetime import datetime
    if date_str is None:
        date_str = datetime.now().strftime("%Y-%m-%d")

    src = os.path.join(out_dir, "prices.json")
    if not os.path.exists(src):
        return None

    hist_dir = os.path.join(out_dir, "history")
    _ensure_dir(hist_dir)
    dst = os.path.join(hist_dir, f"{date_str}.json")
    shutil.copyfile(src, dst)
    return dst


# 厂商官网（官方原价）来源 ID 集合——与 site_data._OFFICIAL_SOURCES_ANY + _OFFICIAL_SINGLE
# 口径一致（含双币种双站：deepseek/deepseek_us、kimi/kimi_ai 等）。
_OFFICIAL_SOURCE_IDS = {
    "deepseek", "deepseek_us",        # DeepSeek 国内外官方站
    "bigmodel", "zai",                 # 智谱 国内外官方站
    "kimi", "kimi_ai",                 # Moonshot 国内外官方站
    "minimax",                          # MiniMax 官方
    "aliyun", "volcengine",             # 通义 / 豆包 厂商官网（云厂商主页价，非百炼/智能体代理）
    "openai", "anthropic", "gemini", "grok",  # 海外四大
}


def _is_official_row(src: Any) -> bool:
    return str(src or "") in _OFFICIAL_SOURCE_IDS


def build_official_changes(
    data_dir: str,
    lookback_days: int = 7,
    today_iso: Optional[str] = None,
) -> Dict[str, Any]:
    """基于历史快照与当前 prices.json，产出官方源价格调价 + 新模型清单。

    写入 data/official_changes.json，供前端调价横幅与新品角标使用。

    逻辑：
      1. 当前 prices.json 与 N 天前的归档快照（取历史中第 N 天之前最近一份快照）对比
         字段 input/output/cache_hit/cache_write/cache_storage
      2. 仅保留 is_official 行（厂商官网原价）
      3. 变化幅度 < 1% 的视为抓取抖动，过滤
      4. 新增模型：当前 (canonical, source, condition) 出现在快照中「源不在白名单内
         但当前已收录官方价」的情况

    Args:
        data_dir: data 目录（含 prices.json + history/）
        lookback_days: 回溯天数（默认 7）
        today_iso: 今日 YYYY-MM-DD；默认今日

    Returns:
        {
          "generated_at": today_iso,
          "lookback_days": N,
          "changes": [ {canonical, source, source_label, field, field_cn, old, new, pct, date} ],
          "new_models": [ {canonical, source, source_label, date} ]
        }
    """
    from datetime import datetime
    if today_iso is None:
        today_iso = datetime.now().strftime("%Y-%m-%d")

    sub: Dict[str, Any] = {
        "generated_at": today_iso,
        "lookback_days": lookback_days,
        "changes": [],
        "new_models": [],
    }

    prices_path = os.path.join(data_dir, "prices.json")
    if not os.path.exists(prices_path):
        return sub
    try:
        with open(prices_path, encoding="utf-8") as f:
            cur_rows = json.load(f)
    except (OSError, json.JSONDecodeError, ValueError):
        return sub

    cur_idx: Dict[tuple, Dict[str, Any]] = {}
    for r in cur_rows:
        if not r.get("canonical") or not _is_official_row(r.get("source")):
            continue
        k = (r["canonical"], r["source"], str(r.get("condition") or ""))
        cur_idx[k] = r

    # 取 N 天前最近一份快照作为对比基线
    hist_dir = os.path.join(data_dir, "history")
    if not os.path.isdir(hist_dir):
        return sub
    files = sorted(glob.glob(os.path.join(hist_dir, "*.json")))
    # 排除今日自身（archive_snapshot 在 main.py 里先生成）
    past = [f for f in files if os.path.basename(f) != f"{today_iso}.json"]
    if not past:
        return sub
    baseline_path = past[max(0, len(past) - lookback_days)]
    try:
        with open(baseline_path, encoding="utf-8") as f:
            prev_rows = json.load(f)
    except (OSError, json.JSONDecodeError, ValueError):
        return sub

    prev_idx: Dict[tuple, Dict[str, Any]] = {}
    for r in prev_rows:
        if not r.get("canonical") or not _is_official_row(r.get("source")):
            continue
        k = (r["canonical"], r["source"], str(r.get("condition") or ""))
        prev_idx[k] = r

    # 持久化"首次出现日"映射（避免首次铺底时大量历史行被误标新品）。
    # known_official.json: {canonical: {source: {condition: "YYYY-MM-DD"}}}，
    # 嵌套结构避免 condition 中的 "|" 冲突。
    known_path = os.path.join(data_dir, "known_official.json")
    known_raw: Dict[str, Dict[str, Dict[str, str]]] = {}
    if os.path.exists(known_path):
        try:
            with open(known_path, encoding="utf-8") as f:
                known_raw = json.load(f)
        except (OSError, json.JSONDecodeError, ValueError):
            known_raw = {}

    # 写回 known（持续累积），并标记本次新收录的行
    today = today_iso
    for k in cur_idx:
        canon, src, cond = k
        bucket = known_raw.setdefault(canon, {}).setdefault(src, {})
        if cond not in bucket:
            bucket[cond] = today
    try:
        with open(known_path, "w", encoding="utf-8") as f:
            json.dump(known_raw, f, ensure_ascii=False, indent=2)
    except OSError:
        pass

    # new_models：当前快照相对基线新增的 (canonical, source, condition)。
    cur_keys = set(cur_idx)
    prev_keys = set(prev_idx)
    new_keys = cur_keys - prev_keys

    # 前端按 (canonical, source) 二元键即可判定 is_new，无需 condition
    # （同 canonical 同 source 多 condition 都视为同一品牌新上架）。
    sub["known"] = {f"{canon}\u0001{src}": fs
                    for canon, sm in known_raw.items()
                    for src, cm in sm.items()
                    for fs in cm.values()}

    _FIELD_CN = {"input": "输入", "output": "输出", "cache_write": "缓存创建",
                 "cache_hit": "缓存读取", "cache_storage": "缓存存储"}
    SOURCE_LBL = {
        "deepseek": "DeepSeek官网", "deepseek_us": "DeepSeek海外官网",
        "bigmodel": "智谱", "zai": "智谱Z.ai",
        "kimi": "Kimi官网", "kimi_ai": "Kimi国际站",
        "minimax": "MiniMax官网",
        "aliyun": "阿里云通义", "volcengine": "火山引擎豆包",
        "openai": "OpenAI官网", "anthropic": "Anthropic官网",
        "gemini": "Gemini官网", "grok": "Grok官网",
    }

    def _pct(o, n):
        try:
            if o is None or n is None or o == 0:
                return None
            return round((float(n) - float(o)) / float(o) * 100, 2)
        except (TypeError, ValueError):
            return None

    for k, cur in cur_idx.items():
        prev = prev_idx.get(k)
        if k in new_keys:
            sub["new_models"].append({
                "canonical": cur["canonical"],
                "source": cur["source"],
                "source_label": SOURCE_LBL.get(cur["source"], cur["source"]),
                "first_seen": known_raw.get(k[0], {}).get(k[1], {}).get(k[2], today_iso),
                "date": today_iso,
            })
            if prev is None:
                # 快照中无此行：跳过字段对比（已在 new_models 中声明）
                continue
        # 字段对比（仅在 prev 存在时进行）
        if prev is None:
            continue
        for field in ("input", "output", "cache_write", "cache_hit", "cache_storage"):
            old_v = prev.get(field)
            new_v = cur.get(field)
            if old_v == new_v:
                continue
            if old_v is None or new_v is None:
                continue
            pct = _pct(old_v, new_v)
            if abs(pct or 0) < 1:
                continue
            sub["changes"].append({
                "canonical": cur["canonical"],
                "source": cur["source"],
                "source_label": SOURCE_LBL.get(cur["source"], cur["source"]),
                "condition": cur.get("condition") or "default",
                "field": field,
                "field_cn": _FIELD_CN.get(field, field),
                "old": old_v,
                "new": new_v,
                "pct": pct,
                "currency": cur.get("currency"),
                "date": today_iso,
            })

    # 调价按幅度降序，取前 30
    sub["changes"].sort(key=lambda x: -abs(x.get("pct") or 0))
    sub["changes"] = sub["changes"][:30]
    return sub


def _diff_official_rows(
    prev_rows: List[Dict[str, Any]], cur_rows: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """对比两份 prices 行集，返回官方源行的字段变化（供事件日志 / 前端）。

    与 build_official_changes 口径一致：仅官方源（_OFFICIAL_SOURCE_IDS），
    字段 input/output/cache_write/cache_hit/cache_storage，变化 <1% 视为抖动。
    """
    cur_idx: Dict[tuple, Dict[str, Any]] = {}
    for r in cur_rows:
        if not r.get("canonical") or not _is_official_row(r.get("source")):
            continue
        k = (r["canonical"], r["source"], str(r.get("condition") or ""))
        cur_idx[k] = r
    prev_idx: Dict[tuple, Dict[str, Any]] = {}
    for r in prev_rows:
        if not r.get("canonical") or not _is_official_row(r.get("source")):
            continue
        k = (r["canonical"], r["source"], str(r.get("condition") or ""))
        prev_idx[k] = r

    _FIELD_CN = {"input": "输入", "output": "输出", "cache_write": "缓存创建",
                 "cache_hit": "缓存读取", "cache_storage": "缓存存储"}
    _SOURCE_LBL = {
        "deepseek": "DeepSeek官网", "deepseek_us": "DeepSeek海外官网",
        "bigmodel": "智谱", "zai": "智谱Z.ai",
        "kimi": "Kimi官网", "kimi_ai": "Kimi国际站",
        "minimax": "MiniMax官网",
        "aliyun": "阿里云通义", "volcengine": "火山引擎豆包",
        "openai": "OpenAI官网", "anthropic": "Anthropic官网",
        "gemini": "Gemini官网", "grok": "Grok官网",
    }

    def _pct(o, n):
        try:
            if o is None or n is None or o == 0:
                return None
            return round((float(n) - float(o)) / float(o) * 100, 2)
        except (TypeError, ValueError):
            return None

    changes: List[Dict[str, Any]] = []
    for k, cur in cur_idx.items():
        prev = prev_idx.get(k)
        if prev is None:
            continue  # 新增行 → 不在调价事件范围（新品由 new_models 记录）
        for field in ("input", "output", "cache_write", "cache_hit", "cache_storage"):
            old_v, new_v = prev.get(field), cur.get(field)
            if old_v == new_v or old_v is None or new_v is None:
                continue
            pct = _pct(old_v, new_v)
            if abs(pct or 0) < 1:
                continue
            changes.append({
                "canonical": cur["canonical"],
                "source": cur["source"],
                "source_label": _SOURCE_LBL.get(cur["source"], cur["source"]),
                "field": field,
                "field_cn": _FIELD_CN.get(field, field),
                "old": old_v,
                "new": new_v,
                "pct": pct,
                "currency": cur.get("currency"),
            })
    changes.sort(key=lambda x: -abs(x.get("pct") or 0))
    return changes


def backfill_official_change_log(data_dir: str, keep_days: int = 120) -> Dict[str, Any]:
    """按 history 相邻快照**逐日 diff** 官方源行，把调价事件回填进日志。

    - 首次运行：把已有 history 内全部调价事件（08-22→09-05 等）一次性落盘，
      date 与各快照日期一致 → 与历史价格趋势精确对应。
    - 日常运行：仅新增今日快照对应的变化（已存在的对自动去重跳过）。
    """
    hist_dir = os.path.join(data_dir, "history")
    files = sorted(glob.glob(os.path.join(hist_dir, "*.json")))
    if len(files) < 2:
        return {"events": [], "total": 0}

    # 预读事件做去重（与 append_official_change_log 共用文件）
    log_path = os.path.join(data_dir, "price_change_log.json")
    events: List[Dict[str, Any]] = []
    if os.path.exists(log_path):
        try:
            with open(log_path, encoding="utf-8") as f:
                _d = json.load(f)
            if isinstance(_d, dict) and isinstance(_d.get("events"), list):
                events = _d["events"]
        except (OSError, json.JSONDecodeError, ValueError):
            events = []
    seen = {(_e.get("date"), _e.get("canonical"), _e.get("source"), _e.get("field"))
            for _e in events}

    _FIELD_CN = {"input": "输入", "output": "输出", "cache_write": "缓存创建",
                 "cache_hit": "缓存读取", "cache_storage": "缓存存储"}

    for i in range(1, len(files)):
        date_str = os.path.splitext(os.path.basename(files[i]))[0]
        try:
            with open(files[i - 1], encoding="utf-8") as f:
                prev_rows = json.load(f)
            with open(files[i], encoding="utf-8") as f:
                cur_rows = json.load(f)
        except (OSError, json.JSONDecodeError, ValueError):
            continue
        changes = _diff_official_rows(prev_rows, cur_rows)
        for ch in changes:
            key = (date_str, ch["canonical"], ch["source"], ch["field"])
            if key in seen:
                continue
            seen.add(key)
            ch = dict(ch)
            ch["date"] = date_str
            ch["field_cn"] = _FIELD_CN.get(ch["field"], ch["field"])
            events.append(ch)

    # 裁剪超期
    try:
        from datetime import datetime, timedelta
        if files:
            last_date = os.path.splitext(os.path.basename(files[-1]))[0]
            cutoff = datetime.strptime(last_date, "%Y-%m-%d") - timedelta(days=keep_days)
            cutoff_s = cutoff.strftime("%Y-%m-%d")
            events = [e for e in events if str(e.get("date") or "") >= cutoff_s]
    except (ValueError, TypeError):
        pass

    events.sort(key=lambda e: str(e.get("date") or ""))
    try:
        with open(log_path, "w", encoding="utf-8") as f:
            json.dump({"events": events, "total": len(events)},
                      f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return {"events": events, "total": len(events)}


def append_official_change_log(
    data_dir: str,
    changes: List[Dict[str, Any]],
    generated_at: str,
    keep_days: int = 120,
) -> Dict[str, Any]:
    """官方调价**事件日志**（append-only 落盘，与 history 每日快照互补）。

    - history/*.json       ：每日全量快照（价格本身的历史，供趋势图）
    - price_change_log.json：检出「调价事件」的追加记录（哪天哪个模型哪个字段
      从多少调到多少），只增不删，供审计 / 复盘。

    同一天同一 (canonical, source, field) 的重复检出只保留一次；
    超过 keep_days 的旧事件自动裁剪，避免无限增长。

    Returns:
        {"events": [...], "total": N}
    """
    log_path = os.path.join(data_dir, "price_change_log.json")
    events: List[Dict[str, Any]] = []
    if os.path.exists(log_path):
        try:
            with open(log_path, encoding="utf-8") as f:
                _d = json.load(f)
            if isinstance(_d, dict) and isinstance(_d.get("events"), list):
                events = _d["events"]
        except (OSError, json.JSONDecodeError, ValueError):
            events = []

    # 按 (date, canonical, source, field) 去重
    seen = {(_e.get("date"), _e.get("canonical"), _e.get("source"), _e.get("field"))
            for _e in events}
    for ch in changes or []:
        key = (generated_at, ch.get("canonical"), ch.get("source"), ch.get("field"))
        if key in seen:
            continue
        seen.add(key)
        events.append({
            "date": generated_at,
            "canonical": ch.get("canonical"),
            "source": ch.get("source"),
            "source_label": ch.get("source_label"),
            "field": ch.get("field"),
            "field_cn": ch.get("field_cn") or ch.get("field"),
            "old": ch.get("old"),
            "new": ch.get("new"),
            "pct": ch.get("pct"),
            "currency": ch.get("currency"),
        })

    # 裁剪超期事件
    try:
        from datetime import datetime, timedelta
        cutoff = datetime.strptime(generated_at, "%Y-%m-%d") - timedelta(days=keep_days)
        cutoff_s = cutoff.strftime("%Y-%m-%d")
        events = [e for e in events if str(e.get("date") or "") >= cutoff_s]
    except (ValueError, TypeError):
        pass

    events.sort(key=lambda e: str(e.get("date") or ""))
    try:
        with open(log_path, "w", encoding="utf-8") as f:
            json.dump({"events": events, "total": len(events)},
                      f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return {"events": events, "total": len(events)}


# 国外大模型 canonical 前缀（无渠道价，不做渠道跟进监督）
_OVERSEAS_PREFIX = ("GPT", "Claude", "Gemini", "Grok")
# 渠道跟进判定容差：渠道价相对官方调价幅度的允许偏差（百分点）
_CHANNEL_FOLLOW_TOL_PP = 10.0
# 渠道价视为「未动」的阈值（百分点，小于此视为未调整）
_CHANNEL_NO_CHANGE_PP = 0.5

_FIELD_CN = {"input": "输入", "output": "输出", "cache_write": "缓存创建",
             "cache_hit": "缓存读取", "cache_storage": "缓存存储"}


def _is_overseas(canon: Any) -> bool:
    return str(canon or "").startswith(_OVERSEAS_PREFIX)


def build_channel_follow(data_dir: str) -> List[Dict[str, Any]]:
    """渠道跟进监督：官方调价后，国内渠道商报价是否同步调整（三态判定）。

    依据需求「报价监督」：
    - 官方原厂价发生调价（记于 price_change_log.json）
    - 仅针对**国内大模型**（国外模型无渠道价，跳过）
    - 对比每个渠道商在「调价日前 vs 调价日后」同一计费字段的价格变化，
      输出三态结论：已跟进 / 未跟进 / 幅度背离

    判定规则（可复现）：
      设官方调价幅度 official_pct，渠道同期幅度 ch_pct：
        1. |ch_pct| < 0.5%          → 未跟进（渠道未动）
        2. 方向一致且 |ch_pct - official_pct| <= 10pp → 已跟进
        3. 方向一致但 |ch_pct - official_pct| > 10pp  → 幅度背离
        4. 方向相反                    → 未跟进
        5. 调价日后渠道消失（下架该模型）→ 未跟进

    Returns:
        [ { canonical, field, field_cn, official_pct, official_old, official_new,
            channels: [ {source, before, after, pct, status} ] } ]
    """
    # 读官方调价事件日志
    log_path = os.path.join(data_dir, "price_change_log.json")
    events: List[Dict[str, Any]] = []
    if os.path.exists(log_path):
        try:
            with open(log_path, encoding="utf-8") as f:
                _d = json.load(f)
            if isinstance(_d, dict) and isinstance(_d.get("events"), list):
                events = _d["events"]
        except (OSError, json.JSONDecodeError, ValueError):
            events = []

    # 读历史快照（有序）+ 当前 prices.json
    hist_dir = os.path.join(data_dir, "history")
    snaps: Dict[str, List[Dict[str, Any]]] = {}
    if os.path.isdir(hist_dir):
        for fp in sorted(glob.glob(os.path.join(hist_dir, "*.json"))):
            date_str = os.path.splitext(os.path.basename(fp))[0]
            try:
                with open(fp, encoding="utf-8") as f:
                    snaps[date_str] = json.load(f)
            except (OSError, json.JSONDecodeError, ValueError):
                continue

    cur_path = os.path.join(data_dir, "prices.json")
    cur_rows: List[Dict[str, Any]] = []
    if os.path.exists(cur_path):
        try:
            with open(cur_path, encoding="utf-8") as f:
                cur_rows = json.load(f)
        except (OSError, json.JSONDecodeError, ValueError):
            cur_rows = []

    dates_sorted = sorted(snaps.keys())
    if not events:
        return []

    def _channel_sources(canon: str) -> List[str]:
        """该模型当前所有渠道源（非官方源）id 集合。"""
        srcs = set()
        for r in cur_rows:
            if r.get("canonical") == canon and not _is_official_row(r.get("source")):
                srcs.add(str(r["source"]))
        return sorted(srcs)

    def _field_value(rows: List[Dict[str, Any]], canon: str, source: str, field: str):
        """取该 canonical+source 下 field 的首个非 None 值（优先 condition 为空/default）。"""
        cand = [r for r in rows if r.get("canonical") == canon and r.get("source") == source]
        if not cand:
            return None
        # 优先无 condition / default 的行
        for r in cand:
            cond = str(r.get("condition") or "")
            if cond in ("", "None", "default"):
                v = r.get(field)
                if v is not None:
                    return v
        # 兜底取第一个非 None
        for r in cand:
            v = r.get(field)
            if v is not None:
                return v
        return None

    def _pct(o, n):
        try:
            if o is None or n is None or o == 0:
                return None
            return round((float(n) - float(o)) / float(o) * 100, 2)
        except (TypeError, ValueError):
            return None

    results: List[Dict[str, Any]] = []
    for ev in events:
        canon = str(ev.get("canonical") or "")
        field = str(ev.get("field") or "")
        date_str = str(ev.get("date") or "")
        official_pct = ev.get("pct")
        # 仅国内模型 + 有幅度
        if _is_overseas(canon) or official_pct is None:
            continue
        # 定位调价日前/后的快照
        idx = dates_sorted.index(date_str) if date_str in dates_sorted else None
        if idx is None:
            continue
        before_rows = snaps[dates_sorted[idx - 1]] if idx > 0 else None
        after_rows = snaps[date_str]
        if before_rows is None:
            continue

        channels = []
        for src in _channel_sources(canon):
            before = _field_value(before_rows, canon, src, field)
            after = _field_value(after_rows, canon, src, field)
            # after 缺失时用当前 prices.json 兜底（调价日为最新一天时快照可能尚未归档）
            if after is None:
                after = _field_value(cur_rows, canon, src, field)
            if before is None:
                continue  # 无对比基线（渠道新增该模型）
            if after is None:
                # 渠道在调价后下架该模型 → 未跟进
                channels.append({
                    "source": src, "before": before, "after": None,
                    "pct": None, "status": "未跟进",
                })
                continue
            ch_pct = _pct(before, after)
            if ch_pct is None:
                continue
            if abs(ch_pct) < _CHANNEL_NO_CHANGE_PP:
                status = "未跟进"
            elif (ch_pct > 0) == (official_pct > 0):
                status = "已跟进" if abs(ch_pct - official_pct) <= _CHANNEL_FOLLOW_TOL_PP else "幅度背离"
            else:
                status = "未跟进"
            channels.append({
                "source": src,
                "before": before,
                "after": after,
                "pct": ch_pct,
                "status": status,
            })
        if channels:
            results.append({
                "canonical": canon,
                "field": field,
                "field_cn": _FIELD_CN.get(field, field),
                "official_pct": official_pct,
                "official_old": ev.get("old"),
                "official_new": ev.get("new"),
                "currency": ev.get("currency"),
                "channels": channels,
            })
    return results


def compare_previous(current_path: str, previous_path: str) -> List[Dict[str, Any]]:
    """对比本次与历史（已提交）prices.json，返回 watchlist 模型的价格变动。

    按 (canonical, source) 比较 input / output，仅返回有变动的项。

    Returns:
        变动项列表，每项含 canonical/source/model_raw/field/old/new/currency。
        若历史文件不存在或无可比项，返回空列表。
    """
    if not os.path.exists(previous_path):
        return []

    with open(current_path, encoding="utf-8") as f:
        current = json.load(f)
    with open(previous_path, encoding="utf-8") as f:
        previous = json.load(f)

    # 同一 (canonical, source) 下可能有多行不同计费口径（原厂直供闲时/高峰、
    # 云商自建等，见 condition 字段），对比必须带上 condition 否则互相覆盖错位。
    # 用 pop 消费，防止重复行被匹配两次。
    prev_idx: Dict[tuple, Dict[str, Any]] = {}
    for r in previous:
        if r.get("canonical"):
            prev_idx[(r["canonical"], r["source"], r.get("condition") or "")] = r

    deltas: List[Dict[str, Any]] = []
    for r in current:
        canon = r.get("canonical")
        if not canon:
            continue
        prev = prev_idx.pop((canon, r["source"], r.get("condition") or ""), None)
        if not prev:
            continue
        # 该模型在该来源下共有几条不同计费口径（含未变动的），
        # 供 notifier 区分「单档调价」与「刊例整体调整」。
        tier_count = sum(
            1
            for x in current
            if x.get("canonical") == canon and x.get("source") == r["source"]
        )
        for field in ("input", "output"):
            old_val = prev.get(field)
            new_val = r.get(field)
            if old_val != new_val:
                deltas.append(
                    {
                        "canonical": canon,
                        "source": r["source"],
                        "model_raw": r.get("model_raw"),
                        "field": field,
                        "old": old_val,
                        "new": new_val,
                        "currency": r.get("currency"),
                        "condition": r.get("condition"),
                        "tier_count": tier_count,
                    }
                )
    return deltas
