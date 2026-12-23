"""core/auto_register.py 单元测试：自动登记、幂等与目录合法性。"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
import yaml

from core import auto_register, mainstream_catalog, site_data

ROOT = Path(__file__).resolve().parents[1]
CONFIG_FILES = ("openrouter.yml", "new_models.yml", "mainstream_models.yml")


def _candidate(mid: str, name: str, provider: str, family: str, region: str,
               inp: float, out: float, flagship: bool = True) -> dict:
    return {
        "id": mid,
        "name": name,
        "provider": provider,
        "family": family,
        "region": region,
        "created": "2026-12-21",
        "age_days": 0,
        "input_usd_per_m": inp,
        "output_usd_per_m": out,
        "context": "1.05M",
        "flagship": flagship,
        "registered": False,
    }


# CI 自动登记会改写真实 config/ 并推回仓库；fixture 按 auto_register 写入的专属标记剥离这些自动项，
# 使测试始终在「干净基线」上运行，不随线上目录增长而失败（保留 GPT-5.5 等手工存量项用于对照）。


def _strip_list_blocks(text: str, item_prefix: str, should_drop) -> str:
    """剔除 YAML 列表中匹配的顶层 item 文本块（不触碰其余行的缩进与格式）。"""
    lines = text.splitlines(keepends=True)
    indent = len(item_prefix) - len(item_prefix.lstrip())
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith(item_prefix):
            j = i + 1
            while j < len(lines):
                nxt = lines[j]
                nxt_stripped = nxt.strip()
                nxt_indent = len(nxt) - len(nxt.lstrip())
                if nxt_stripped and (nxt.startswith(item_prefix) or nxt_indent < indent):
                    break
                # 空行归属前一个块（跳过它以免残留多余空行），非空行且缩进更浅也结束
                j += 1
            block = "".join(lines[i:j])
            if not should_drop(block):
                out.append(block)
            i = j
        else:
            out.append(line)
            i += 1
    return "".join(out)


@pytest.fixture
def sandbox(tmp_path: Path):
    cfg = tmp_path / "config"
    data = tmp_path / "data"
    cfg.mkdir()
    data.mkdir()
    nm_doc = yaml.safe_load((ROOT / "config" / "new_models.yml").read_text(encoding="utf-8")) or {}
    auto_canons = {m["canonical"] for m in (nm_doc.get("models") or []) if m.get("auto_registered") and m.get("canonical")}

    def _has_canon(b: str) -> bool:
        return any(line.strip() in {f"- canonical: {c}" for c in auto_canons} for line in b.splitlines())

    for name in CONFIG_FILES:
        raw = (ROOT / "config" / name).read_text(encoding="utf-8")
        if name == "mainstream_models.yml":
            raw = _strip_list_blocks(raw, "      - canonical: ", _has_canon)
        elif name == "new_models.yml":
            raw = _strip_list_blocks(raw, "  - canonical: ", _has_canon)
        elif name == "openrouter.yml":
            raw = _strip_list_blocks(
                raw, "  - id: ",
                lambda b: any(line.strip() in {f"model: {c}" for c in auto_canons} for line in b.splitlines()),
            )
        (cfg / name).write_text(raw, encoding="utf-8")
    cands = [
        _candidate("openai/gpt-6.2-cyber", "GPT-6.2 Cyber", "openai", "OpenAI", "overseas", 40.0, 200.0),
        _candidate("anthropic/claude-mythos-5", "Claude Mythos 5", "anthropic", "Anthropic", "overseas", 10.0, 50.0),
        _candidate("qwen/qwen4-max", "Qwen4 Max", "qwen", "通义千问", "domestic", 1.425, 4.275),
        _candidate("mistralai/pixtral-large-2502", "Pixtral Large 2502", "mistralai", "Mistral", "overseas", 2.0, 6.0),
        _candidate("openai/gpt-6.2-extra", "GPT-6.2 Extra", "openai", "OpenAI", "overseas", 4.0, 20.0, flagship=False),
    ]
    (data / "new_model_candidates.json").write_text(
        json.dumps({"candidates": cands, "flagship_count": 4}, ensure_ascii=False),
        encoding="utf-8",
    )
    return str(cfg), str(data)


def test_register_flagship_and_idempotent(sandbox):
    cfg, data = sandbox
    res = auto_register.register_flagships(data, cfg)
    ids = {c["id"] for c in res["registered"]}
    assert ids == {
        "openai/gpt-6.2-cyber",
        "anthropic/claude-mythos-5",
        "qwen/qwen4-max",
    }
    skipped = {s["id"]: s["reason"] for s in res["skipped"]}
    assert skipped["mistralai/pixtral-large-2502"] == "unsupported_vendor"

    # 三个配置文件可解析，主流目录校验零错误
    or_cfg = yaml.safe_load(open(os.path.join(cfg, "openrouter.yml"), encoding="utf-8"))
    assert "openai/gpt-6.2-cyber" in {w["id"] for w in or_cfg["whitelist"]}
    nm_cfg = yaml.safe_load(open(os.path.join(cfg, "new_models.yml"), encoding="utf-8"))
    auto = [m for m in nm_cfg["models"] if m.get("auto_registered")]
    assert len(auto) == 3
    assert all(m["status"] == "active" for m in auto)
    cat = mainstream_catalog.load_catalog(os.path.join(cfg, "mainstream_models.yml"))
    assert mainstream_catalog.validate_catalog(cat) == []
    canons = set(mainstream_catalog.catalog_canons(cat, "overseas")) | set(
        mainstream_catalog.catalog_canons(cat, "domestic")
    )
    assert {"GPT-6.2 Cyber", "Claude Mythos 5", "Qwen4 Max"} <= canons

    log = json.load(open(os.path.join(data, "auto_registered.json"), encoding="utf-8"))
    assert len(log["registered"]) == 3

    # 二次运行幂等：不再重复登记
    again = auto_register.register_flagships(data, cfg)
    assert again["registered"] == []
    assert all(s["reason"] == "already_registered" for s in again["skipped"] if s["reason"] != "unsupported_vendor")


def test_dry_run_does_not_write(sandbox):
    cfg, data = sandbox
    before = {n: open(os.path.join(cfg, n), encoding="utf-8").read() for n in CONFIG_FILES}
    res = auto_register.register_flagships(data, cfg, dry_run=True)
    assert len(res["registered"]) == 3
    after = {n: open(os.path.join(cfg, n), encoding="utf-8").read() for n in CONFIG_FILES}
    assert before == after
    assert not os.path.exists(os.path.join(data, "auto_registered.json"))


def test_site_order_extends_auto_registered(sandbox):
    cfg, data = sandbox
    auto_register.register_flagships(data, cfg)
    orig_root = site_data._ROOT_DIR
    orig_sort = list(site_data.MAINSTREAM_SORT_ORDER)
    orig_order = list(site_data.MODEL_ORDER)
    orig_domestic = set(site_data.DOMESTIC_MODELS)
    try:
        site_data._ROOT_DIR = os.path.dirname(cfg)
        site_data._extend_order_with_auto_registered()
        assert "GPT-6.2 Cyber" in site_data.MAINSTREAM_SORT_ORDER
        assert "GPT-6.2 Cyber" in site_data.MODEL_ORDER
        assert "Qwen4 Max" in site_data.DOMESTIC_MODELS
    finally:
        site_data._ROOT_DIR = orig_root
        site_data.MAINSTREAM_SORT_ORDER[:] = orig_sort
        site_data.MODEL_ORDER[:] = orig_order
        site_data.DOMESTIC_MODELS.clear()
        site_data.DOMESTIC_MODELS.update(orig_domestic)


def _official_rec(name: str, or_id: str, inp: float, out: float) -> dict:
    return {
        "source": "anthropic",
        "model_raw": name,
        "openrouter_id": or_id,
        "input": inp,
        "output": out,
        "cache_write": round(inp * 1.25, 6),
        "cache_hit": 0.2,
        "official_featured": True,
    }


def test_register_official_models_and_idempotent(sandbox):
    """官网新上架模型以官方价自动登记，进官方源映射且幂等。"""
    cfg, data = sandbox
    recs = [
        _official_rec("Claude Opus 5.6", "anthropic/claude-opus-5.6", 4.0, 20.0),
        _official_rec("Claude Sonnet 5.6", "anthropic/claude-sonnet-5.6", 2.0, 10.0),
    ]
    res = auto_register.register_official_models(recs, cfg, data)
    assert {c["id"] for c in res["registered"]} == {
        "anthropic/claude-opus-5.6", "anthropic/claude-sonnet-5.6",
    }
    assert all(c["price_origin"] == "official" for c in res["registered"])
    cat = mainstream_catalog.load_catalog(os.path.join(cfg, "mainstream_models.yml"), config_dir=cfg)
    assert mainstream_catalog.validate_catalog(cat, config_dir=cfg) == []
    or_cfg = yaml.safe_load(open(os.path.join(cfg, "openrouter.yml"), encoding="utf-8"))
    assert "anthropic/claude-opus-5.6" in {w["id"] for w in or_cfg["whitelist"]}
    nm_cfg = yaml.safe_load(open(os.path.join(cfg, "new_models.yml"), encoding="utf-8"))
    official = [m for m in nm_cfg["models"] if m.get("official_source") == "anthropic"]
    assert len(official) == 2

    orig_root = site_data._ROOT_DIR
    orig_official = dict(site_data.OFFICIAL_SOURCE)
    try:
        site_data._ROOT_DIR = os.path.dirname(cfg)
        site_data._extend_order_with_auto_registered()
        assert site_data.OFFICIAL_SOURCE["Claude Opus 5.6"] == "anthropic"
        assert "Claude Sonnet 5.6" in site_data.MAINSTREAM_SORT_ORDER
    finally:
        site_data._ROOT_DIR = orig_root
        site_data.OFFICIAL_SOURCE.clear()
        site_data.OFFICIAL_SOURCE.update(orig_official)

    again = auto_register.register_official_models(recs, cfg, data)
    assert again["registered"] == []

    # 官网登记与雷达登记回执共存
    auto_register.register_flagships(data, cfg)
    log = json.load(open(os.path.join(data, "auto_registered.json"), encoding="utf-8"))
    assert len(log["registered"]) == 5


def test_register_official_models_dry_run(sandbox):
    cfg, data = sandbox
    recs = [_official_rec("Claude Opus 5.6", "anthropic/claude-opus-5.6", 4.0, 20.0)]
    before = {n: open(os.path.join(cfg, n), encoding="utf-8").read() for n in CONFIG_FILES}
    res = auto_register.register_official_models(recs, cfg, data, dry_run=True)
    assert len(res["registered"]) == 1
    assert before == {n: open(os.path.join(cfg, n), encoding="utf-8").read() for n in CONFIG_FILES}
    assert not os.path.exists(os.path.join(data, "auto_registered.json"))


def test_register_official_openai_short_long_tiers(sandbox):
    """OpenAI 官网新型号短/长双档合并进一张官方卡片；已在目录的存量型号不重复建卡。"""
    cfg, data = sandbox

    def _oai(slug: str, canon: str, cond: str, inp: float, out: float, ch=None, cw=None) -> dict:
        return {
            "source": "openai",
            "model_raw": slug,
            "canonical": canon,
            "api_id": slug,
            "openrouter_id": f"openai/{slug}",
            "input": inp,
            "output": out,
            "cache_hit": ch,
            "cache_write": cw,
            "condition": cond,
            "official_featured": True,
        }

    recs = [
        _oai("gpt-6.3-astra", "GPT-6.3 Astra", "短文本 · ≤272K", 8.0, 40.0, 0.4, 10.0),
        _oai("gpt-6.3-astra", "GPT-6.3 Astra", "长文本 · >272K", 16.0, 60.0, 0.8, 20.0),
        _oai("gpt-6.2-sol", "GPT-6.2 Sol", "短文本 · ≤272K", 2.0, 10.0, 0.1, 2.5),
        _oai("gpt-6.2-sol", "GPT-6.2 Sol", "长文本 · >272K", 4.0, 15.0, 0.2, 5.0),
        # 存量已在 mainstream_models.yml 中的型号：即使带了 official_featured 也不重复建卡
        _oai("gpt-5.5", "GPT-5.5", "短文本 · ≤272K", 5.0, 30.0, 0.5, None),
    ]
    res = auto_register.register_official_models(recs, cfg, data)
    assert {c["name"] for c in res["registered"]} == {"GPT-6.3 Astra", "GPT-6.2 Sol"}
    assert all(c["official_source"] == "openai" for c in res["registered"])

    cat = mainstream_catalog.load_catalog(os.path.join(cfg, "mainstream_models.yml"), config_dir=cfg)
    assert mainstream_catalog.validate_catalog(cat, config_dir=cfg) == []
    overseas = cat["sections"]["overseas"]["vendors"]
    openai_v = next(v for v in overseas if v["id"] == "openai")
    by_canon = {}
    for m in openai_v["models"]:
        by_canon.setdefault(m["canonical"], []).append(m)
    assert len(by_canon["GPT-5.5"]) == 1  # 未重复建卡
    tiers = by_canon["GPT-6.3 Astra"][0]["pricing"]["tiers"]
    assert [t["condition"] for t in tiers] == ["短文本 · ≤272K", "长文本 · >272K"]
    assert (tiers[0]["input_price"], tiers[0]["output_price"], tiers[0]["cache_input_price"], tiers[0]["cache_write_price"]) == (8.0, 40.0, 0.4, 10.0)
    assert (tiers[1]["input_price"], tiers[1]["output_price"]) == (16.0, 60.0)
    assert by_canon["GPT-6.3 Astra"][0]["source_url"] == "https://developers.openai.com/zh-Hans/api/docs/pricing"

    again = auto_register.register_official_models(recs, cfg, data)
    assert again["registered"] == []
