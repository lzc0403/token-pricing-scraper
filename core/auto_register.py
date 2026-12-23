"""新模型自动登记：把官网新上架 / 雷达旗舰候选直接写进配置，无需手改代码。

两条入口
--------
1. ``register_official_models``（权威）：从厂商官网抓取记录中发现新上架模型，
   以**官网官方价**登记到 ``openrouter.yml`` / ``new_models.yml`` /
   ``mainstream_models.yml``，标注 ``official_source``；本轮即生效并进入
   官方调价监控。当前支持 Anthropic（platform.claude.com）。
2. ``register_flagships``（补充）：把雷达发现但官网尚未列价的疑似旗舰，
   以 OpenRouter API 真价登记为 preview 卡片。


与 ``core/model_radar.py`` 的分工
--------------------------------
雷达只负责发现（读 ``data/openrouter_raw.json`` 全量缓存，产出候选）；
本模块负责把**高置信、已支持厂商**的旗舰候选幂等登记到：

1. ``config/openrouter.yml`` whitelist —— 次日抓取即进 ``prices.json``；
2. ``config/new_models.yml`` models —— 标记 ``auto_registered: true``；
3. ``config/mainstream_models.yml`` 对应厂商的 preview 卡片 —— 当日站点可见。

边界（守住「热门精简」与「OpenRouter 真价」铁律）
------------------------------------------------
* 只登记 ``flagship=True`` 的候选；次级档位只报不收。
* 只登记已有厂商体系内的模型（映射见 ``_PROVIDER_TO_VENDOR``）；陌生厂商
  （如 Mistral）跳过，留给人工评估，避免破坏站点厂商聚合与排序。
* 价格一律取 OpenRouter API 真实价，卡片标 ``availability: preview``，
  ``role`` 注明「OpenRouter 实时价」，``source_url`` 指向 OpenRouter 页；
  **不进 OFFICIAL_SOURCE，不编造官网价**。
* 登记结果写 ``data/auto_registered.json``，供报告与 webhook 告警消费。
* 以「文本追加」方式改 YAML，保留原有注释与排版（不用 yaml.safe_dump 重写）。
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

import yaml

# OpenRouter provider → 站点主流目录 vendor id（只收已支持厂商）
_PROVIDER_TO_VENDOR: Dict[str, str] = {
    "openai": "openai",
    "anthropic": "anthropic",
    "google": "google",
    "x-ai": "grok",
    "deepseek": "deepseek",
    "moonshotai": "kimi",
    "z-ai": "glm",
    "minimax": "minimax",
    "qwen": "qwen",
    "bytedance": "doubao",
}

_CTX_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KM])\b", re.IGNORECASE)


def _ctx_tokens(ctx: Any) -> Optional[int]:
    """把 '1.05M' / '128K' 解析成整数 token 数；失败返回 None。"""
    m = _CTX_RE.match(str(ctx or ""))
    if not m:
        return None
    num = float(m.group(1))
    mul = 1_000_000 if m.group(2).upper() == "M" else 1_000
    return int(round(num * mul))


def _now_iso() -> str:
    tz = timezone(timedelta(hours=8))
    return datetime.now(tz).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _read_yaml(path: str) -> Any:
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError):
        return None


def _load_catalog_vendors(path: str) -> Dict[str, Dict[str, Any]]:
    """返回 {section_id: {vendor_id: vendor_dict}}。"""
    cat = _read_yaml(path) or {}
    out: Dict[str, Dict[str, Any]] = {}
    sections = cat.get("sections") or {}
    if not isinstance(sections, dict):
        return out
    for sid, sec in sections.items():
        vendors = (sec or {}).get("vendors") or [] if isinstance(sec, dict) else []
        out[sid] = {str(v.get("id")): v for v in vendors if isinstance(v, dict) and v.get("id")}
    return out


def _known_sets(config_dir: str, catalog_vendors: Dict[str, Dict[str, Any]]) -> Tuple[Set[str], Set[str], Set[str]]:
    """返回 (已登记 openrouter_id, 已存在 canonical 集合[new_models∪catalog], 目录 openrouter_id)。"""
    or_ids: Set[str] = set()
    nm_canons: Set[str] = set()
    cat_ids: Set[str] = set()
    or_cfg = _read_yaml(os.path.join(config_dir, "openrouter.yml")) or {}
    for w in (or_cfg.get("whitelist") or []):
        if isinstance(w, dict) and w.get("id"):
            or_ids.add(str(w["id"]))
    nm_cfg = _read_yaml(os.path.join(config_dir, "new_models.yml")) or {}
    for m in (nm_cfg.get("models") or []):
        if isinstance(m, dict) and m.get("canonical"):
            nm_canons.add(str(m["canonical"]))
    for vendors in catalog_vendors.values():
        for v in vendors.values():
            for m in (v.get("models") or []):
                if isinstance(m, dict):
                    if m.get("openrouter_id"):
                        cat_ids.add(str(m["openrouter_id"]))
                    if m.get("canonical"):
                        nm_canons.add(str(m["canonical"]))
    return or_ids, nm_canons, cat_ids


def _insert_before(text: str, marker: str, block: str) -> str:
    """在 marker 行前插入 block；marker 不存在则追加到文件末尾。"""
    idx = text.find(marker)
    if idx < 0:
        return text.rstrip("\n") + "\n\n" + block.rstrip("\n") + "\n"
    return text[:idx] + block.rstrip("\n") + "\n\n" + text[idx:]


def _openrouter_lines(items: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for c in items:
        lines.extend([
            f"  - id: {c['id']}",
            f"    model: {c['name']}",
            "    note: 雷达自动登记 · OpenRouter API 真价（官网暂未列价）",
        ])
    return "\n".join(lines)


def _new_models_lines(items: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for c in items:
        inp = c.get("input_usd_per_m")
        out = c.get("output_usd_per_m")
        price = f"，${inp:g}/${out:g}" if inp is not None and out is not None else ""
        lines.extend([
            f"  - canonical: {c['name']}",
            f"    family: {c['family']}",
            f"    region: {c['region']}",
            "    status: active",
            "    priority: high",
            "    auto_registered: true",
            f"    aliases: [{c['name']}, {str(c['id']).split('/')[-1]}, {c['id']}]",
            f"    note: 雷达自动登记（OpenRouter {c.get('created') or '?'} 上架{price}）；仅 OpenRouter 真价，官网价待人工确认",
        ])
    return "\n".join(lines)


def _catalog_lines(items: List[Dict[str, Any]], now: str) -> str:
    lines: List[str] = []
    for c in items:
        api_id = str(c["id"]).split("/", 1)[-1]
        ctx = _ctx_tokens(c.get("context"))
        lines.extend([
            f"      - canonical: {c['name']}",
            f"        display_name: {c['name']}",
            f"        api_id: {api_id}",
            f"        openrouter_id: {c['id']}",
            "        role: 新上架旗舰 · OpenRouter 实时价（官网暂未列价）",
            "        availability: preview",
            "        modality: text",
            f"        context_tokens: {ctx if ctx is not None else 'null'}",
            "        pricing_kind: paid",
            "        pricing:",
            "          tiers:",
            "          - condition: default",
            f"            input_price: {float(c['input_usd_per_m']):g}",
            f"            output_price: {float(c['output_usd_per_m']):g}",
            "        currency: USD",
            "        unit: per_million_tokens",
            f"        source_url: https://openrouter.ai/{c['id']}",
            f"        verified_at: '{now}'",
            "        featured: true",
        ])
    return "\n".join(lines)


def _insert_vendor_block(text: str, vendor_id: str, block: str) -> Optional[str]:
    """在 mainstream_models.yml 指定 vendor 的 models 末尾插入 block。

    定位失败返回 None（不写文件，避免破坏目录）。
    """
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if re.match(r"^    - id:\s*" + re.escape(vendor_id) + r"\s*$", line):
            start = i
            break
    if start is None:
        return None
    models_at = None
    for i in range(start + 1, min(start + 10, len(lines))):
        if re.match(r"^      models:\s*$", lines[i]):
            models_at = i
            break
    if models_at is None:
        return None
    end = len(lines)
    for i in range(models_at + 1, len(lines)):
        if re.match(r"^(    - id:|  [a-z_]+:|[a-z_]+:)", lines[i]):
            end = i
            break
    while end > models_at + 1 and not lines[end - 1].strip():
        end -= 1
    return "\n".join(lines[:end] + block.splitlines() + lines[end:]) + "\n"


def _write_output(data_dir: str, registered: List[Dict[str, Any]], merge: bool = False) -> None:
    """写登记回执；merge=True 时与已有条目按 id 合并（官网登记 + 雷达登记共存）。"""
    path = os.path.join(data_dir, "auto_registered.json")
    items = list(registered)
    if merge and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                old = json.load(f).get("registered") or []
            seen = {str(c.get("id")) for c in items}
            items += [c for c in old if isinstance(c, dict) and str(c.get("id")) not in seen]
        except (OSError, ValueError):
            pass
    payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "registered": items,
    }
    try:
        os.makedirs(data_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def register_flagships(
    data_dir: str,
    config_dir: str,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """把雷达候选中的高置信旗舰自动登记进配置。

    Returns:
        {"registered": [...], "skipped": [...], "reason": str}
        registered 每项含 id/name/canonical/family/region/vendor/section/created/input/output。
    """
    cand_path = os.path.join(data_dir, "new_model_candidates.json")
    if not os.path.exists(cand_path):
        return {"registered": [], "skipped": [], "reason": "no_candidates_file"}
    try:
        with open(cand_path, encoding="utf-8") as f:
            res = json.load(f)
    except (OSError, ValueError):
        return {"registered": [], "skipped": [], "reason": "bad_candidates_file"}

    cands = [c for c in (res.get("candidates") or []) if isinstance(c, dict) and c.get("flagship")]
    if not cands:
        return {"registered": [], "skipped": [], "reason": "no_flagship"}

    cat_path = os.path.join(config_dir, "mainstream_models.yml")
    catalog_vendors = _load_catalog_vendors(cat_path)
    or_ids, nm_canons, cat_ids = _known_sets(config_dir, catalog_vendors)

    to_reg: List[Dict[str, Any]] = []
    skipped: List[Dict[str, str]] = []
    for c in cands:
        mid = str(c.get("id") or "")
        name = str(c.get("name") or "")
        provider = str(c.get("provider") or "")
        vendor = _PROVIDER_TO_VENDOR.get(provider)
        section = "domestic" if vendor in catalog_vendors.get("domestic", {}) else "overseas"
        if not vendor or vendor not in catalog_vendors.get(section, {}):
            skipped.append({"id": mid, "reason": "unsupported_vendor"})
            continue
        if mid in or_ids or mid in cat_ids or name in nm_canons:
            skipped.append({"id": mid, "reason": "already_registered"})
            continue
        if c.get("input_usd_per_m") is None or c.get("output_usd_per_m") is None:
            skipped.append({"id": mid, "reason": "no_price"})
            continue
        to_reg.append({
            "id": mid,
            "name": name,
            "canonical": name,
            "family": c.get("family") or vendor,
            "region": c.get("region") or ("domestic" if section == "domestic" else "overseas"),
            "vendor": vendor,
            "section": section,
            "created": c.get("created"),
            "context": c.get("context"),
            "input_usd_per_m": c.get("input_usd_per_m"),
            "output_usd_per_m": c.get("output_usd_per_m"),
        })

    if not to_reg or dry_run:
        return {"registered": to_reg if dry_run else [], "skipped": skipped,
                "reason": "dry_run" if dry_run else "nothing_to_register"}

    by_vendor: Dict[str, List[Dict[str, Any]]] = {}
    for c in to_reg:
        by_vendor.setdefault(c["vendor"], []).append(c)

    # 1) 主流目录：逐 vendor 插入到当前文本（保留注释与排版）
    cat_text = ""
    if os.path.exists(cat_path):
        with open(cat_path, encoding="utf-8") as f:
            cat_text = f.read()
    now = _now_iso()
    for vendor, items in by_vendor.items():
        patched = _insert_vendor_block(cat_text, vendor, _catalog_lines(items, now))
        if patched is None:
            skipped.extend({"id": c["id"], "reason": "catalog_vendor_not_found"} for c in items)
            to_reg = [c for c in to_reg if c["vendor"] != vendor]
            continue
        cat_text = patched
    if cat_text:
        with open(cat_path, "w", encoding="utf-8") as f:
            f.write(cat_text)

    # 2) OpenRouter 白名单 + 新品跟进清单
    or_path = os.path.join(config_dir, "openrouter.yml")
    with open(or_path, encoding="utf-8") as f:
        text = _insert_before(f.read(), "# 二次验证阈值", _openrouter_lines(to_reg))
    with open(or_path, "w", encoding="utf-8") as f:
        f.write(text)

    nm_path = os.path.join(config_dir, "new_models.yml")
    with open(nm_path, encoding="utf-8") as f:
        text = _insert_before(f.read(), "# 跟进检查清单", _new_models_lines(to_reg))
    with open(nm_path, "w", encoding="utf-8") as f:
        f.write(text)

    _write_output(data_dir, to_reg, merge=True)
    return {"registered": to_reg, "skipped": skipped, "reason": "ok"}


# --------------------------------------------------------------------------- #
# 官网权威源驱动的新模型自动登记（优先于 OpenRouter 雷达）
# --------------------------------------------------------------------------- #

_OFFICIAL_SOURCES: Dict[str, Dict[str, Any]] = {
    "anthropic": {
        "vendor": "anthropic",
        "section": "overseas",
        "family": "Claude",
        "region": "overseas",
        "context_tokens": 200000,
        "pricing_url": "https://platform.claude.com/docs/en/about-claude/pricing",
    },
    "openai": {
        "vendor": "openai",
        "section": "overseas",
        "family": "GPT",
        "region": "overseas",
        "context_tokens": 1048576,
        "pricing_url": "https://developers.openai.com/zh-Hans/api/docs/pricing",
    },
}


def _official_openrouter_lines(items: List[Dict[str, Any]]) -> str:
    return "\n".join(
        line
        for c in items
        for line in (
            f"  - id: {c['id']}",
            f"    model: {c['name']}",
            f"    note: 官网自动登记 · {c['official_source']} 官方价",
        )
    )


def _official_new_models_lines(items: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for c in items:
        short = str(c.get("api_id") or str(c["id"]).split("/", 1)[-1])
        price = f"${c['input_usd_per_m']:g}/${c['output_usd_per_m']:g}"
        # 含长短上下文档的模型注明档位说明，避免误以为只有一档
        has_tiers = len(c.get("tiers") or []) > 1
        suffix = "（另含 >272K 长上下文档）" if has_tiers and "长文本" in "".join(
            str(t.get("condition") or "") for t in c.get("tiers") or []
        ) else ""
        lines.extend([
            f"  - canonical: {c['name']}",
            f"    family: {c['family']}",
            f"    region: {c['region']}",
            "    status: active",
            "    priority: high",
            "    auto_registered: true",
            f"    official_source: {c['official_source']}",
            f"    aliases: [{c['name']}, {short}, {c['id']}]",
            f"    note: 官网自动登记（{c['official_source']} 官方价 {price}{suffix}）；纳入官方调价监控",
        ])
    return "\n".join(lines)


def _official_catalog_lines(items: List[Dict[str, Any]], now: str) -> str:
    lines: List[str] = []
    for c in items:
        api_id = c.get("api_id") or str(c["id"]).split("/", 1)[-1].replace(".", "-")
        display = c["name"] if c["official_source"] == "openai" else c["name"].replace("Claude ", "", 1)
        tiers = c.get("tiers") or [{
            "condition": "default",
            "input_price": c["input_usd_per_m"],
            "output_price": c["output_usd_per_m"],
            "cache_hit": c.get("cache_hit"),
            "cache_write": c.get("cache_write"),
        }]
        lines.extend([
            f"      - canonical: {c['name']}",
            f"        display_name: {display}",
            f"        api_id: {api_id}",
            f"        openrouter_id: {c['id']}",
            # release_date 不拿收录日冒充发布日：未核实前不填，先进入历史型号表
            "        role: 官方 API 标准计费",
            "        availability: official",
            "        modality: text",
            f"        context_tokens: {c.get('context_tokens', 200000)}",
            "        pricing_kind: paid",
            "        pricing:",
            "          tiers:",
        ])
        for t in tiers:
            lines.extend([
                f"          - condition: {t.get('condition') or 'default'}",
                f"            input_price: {float(t['input_price']):g}",
                f"            output_price: {float(t['output_price']):g}",
            ])
            if t.get("cache_hit") is not None:
                lines.append(f"            cache_input_price: {float(t['cache_hit']):g}")
            if t.get("cache_write") is not None:
                lines.append(f"            cache_write_price: {float(t['cache_write']):g}")
        lines.extend([
            "        currency: USD",
            "        unit: per_million_tokens",
            f"        source_url: {c['pricing_url']}",
            f"        verified_at: '{now}'",
            "        featured: false",
        ])
    return "\n".join(lines)


def register_official_models(
    records: List[Dict[str, Any]],
    config_dir: str,
    data_dir: str,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """从官网抓取记录中发现并自动登记新上架模型（官网价为权威口径）。

    只处理带有 ``official_featured`` 标记的官网主推/新品记录；价格取官网
    解析值，不编造、不套渠道价。已登记项自动跳过，幂等。

    Returns:
        {"registered": [...], "skipped": [...], "reason": str}
    """
    cat_path = os.path.join(config_dir, "mainstream_models.yml")
    catalog_vendors = _load_catalog_vendors(cat_path)
    or_ids, nm_canons, cat_ids = _known_sets(config_dir, catalog_vendors)

    to_reg: List[Dict[str, Any]] = []
    skipped: List[Dict[str, str]] = []
    # 先按 (openrouter_id) 聚合同一型号的多个档位（如 OpenAI 短文本 ≤272K / 长文本 >272K）
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    order: List[str] = []
    for rec in records or []:
        if not isinstance(rec, dict) or not rec.get("official_featured"):
            continue
        src = str(rec.get("source") or "")
        if src not in _OFFICIAL_SOURCES:
            continue
        mid = str(rec.get("openrouter_id") or "")
        if not mid:
            continue
        if mid not in grouped:
            grouped[mid] = []
            order.append(mid)
        grouped[mid].append(rec)

    for mid in order:
        group = grouped[mid]
        first = group[0]
        src = str(first.get("source") or "")
        meta = _OFFICIAL_SOURCES[src]
        # 优先使用解析器给出的 canonical 展示名（OpenAI），回退 model_raw（Anthropic）
        name = str(first.get("canonical") or first.get("model_raw") or "")
        if not name:
            continue
        if name in nm_canons:
            skipped.append({"id": mid, "reason": "already_registered"})
            continue
        tiers: List[Dict[str, Any]] = []
        for rec in group:
            inp, out = rec.get("input"), rec.get("output")
            if inp is None or out is None:
                continue
            cond = str(rec.get("condition") or "default")
            # 非 default 的上下文/档位说明保留原 condition，否则归一为 default
            tiers.append({
                "condition": cond if cond else "default",
                "input_price": float(inp),
                "output_price": float(out),
                "cache_hit": rec.get("cache_hit"),
                "cache_write": rec.get("cache_write"),
            })
        if not tiers:
            skipped.append({"id": mid, "reason": "no_price"})
            continue
        # 默认展示档：优先短文本/default 档（group 顺序首条即短档），长档随后
        primary = tiers[0]
        to_reg.append({
            "id": mid,
            "name": name,
            "canonical": name,
            "api_id": first.get("api_id"),
            "family": meta["family"],
            "region": meta["region"],
            "vendor": meta["vendor"],
            "section": meta["section"],
            "context_tokens": meta.get("context_tokens", 200000),
            "official_source": src,
            "pricing_url": meta["pricing_url"],
            "created": datetime.now().strftime("%Y-%m-%d"),
            "input_usd_per_m": primary["input_price"],
            "output_usd_per_m": primary["output_price"],
            "cache_write": primary.get("cache_write"),
            "cache_hit": primary.get("cache_hit"),
            "tiers": tiers,
            "price_origin": "official",
        })

    if not to_reg or dry_run:
        return {"registered": to_reg if dry_run else [], "skipped": skipped,
                "reason": "dry_run" if dry_run else "nothing_to_register"}

    by_vendor: Dict[str, List[Dict[str, Any]]] = {}
    for c in to_reg:
        by_vendor.setdefault(c["vendor"], []).append(c)

    cat_text = ""
    if os.path.exists(cat_path):
        with open(cat_path, encoding="utf-8") as f:
            cat_text = f.read()
    now = _now_iso()
    for vendor, items in by_vendor.items():
        patched = _insert_vendor_block(cat_text, vendor, _official_catalog_lines(items, now))
        if patched is None:
            skipped.extend({"id": c["id"], "reason": "catalog_vendor_not_found"} for c in items)
            to_reg = [c for c in to_reg if c["vendor"] != vendor]
            continue
        cat_text = patched
    if cat_text:
        with open(cat_path, "w", encoding="utf-8") as f:
            f.write(cat_text)

    or_path = os.path.join(config_dir, "openrouter.yml")
    with open(or_path, encoding="utf-8") as f:
        text = _insert_before(f.read(), "# 二次验证阈值", _official_openrouter_lines(to_reg))
    with open(or_path, "w", encoding="utf-8") as f:
        f.write(text)

    nm_path = os.path.join(config_dir, "new_models.yml")
    with open(nm_path, encoding="utf-8") as f:
        text = _insert_before(f.read(), "# 跟进检查清单", _official_new_models_lines(to_reg))
    with open(nm_path, "w", encoding="utf-8") as f:
        f.write(text)

    _write_output(data_dir, to_reg, merge=True)
    return {"registered": to_reg, "skipped": skipped, "reason": "ok"}
