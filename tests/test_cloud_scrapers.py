"""Azure OpenAI / Google Model Garden 解析器与跨平台价差对比单元测试（离线 fixture）。"""

from __future__ import annotations

import os
from datetime import date

from core import cloud_compare, promo_watch
from scrapers.azure_openai import AzureOpenaiScraper
from scrapers.model_garden import ModelGardenScraper

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX_DIR = os.path.join(ROOT, "tests", "fixtures")


def _load(name: str) -> str:
    with open(os.path.join(FIX_DIR, name), encoding="utf-8") as f:
        return f.read()


def _by_key(recs):
    return {(r["canonical"], r["condition"]): r for r in recs}


# --------------------------------------------------------------------------- #
# Azure OpenAI
# --------------------------------------------------------------------------- #

def test_azure_only_global_and_official_tiers():
    recs = AzureOpenaiScraper({"id": "azure_openai", "currency": "USD"}).parse(
        _load("azure_openai.html")
    )
    assert len(recs) >= 20
    for r in recs:
        assert r["source"] == "azure_openai"
        assert r["currency"] == "USD"
        assert r.get("deployment") == "Global"
        assert r.get("official_featured") is False
        # 无 Data Zone / Regional 专属标签，也无 mini/nano/codex/realtime 混入
        low = r["model_raw"].lower()
        for bad in ("data zone", "regional", "mini", "nano", "codex", "realtime"):
            assert bad not in low


def test_azure_values_and_snapshot_selection():
    by = _by_key(AzureOpenaiScraper({"id": "azure_openai", "currency": "USD"}).parse(
        _load("azure_openai.html")
    ))
    a_short = by[("GPT-6.3 Astra", "短文本 · ≤272K")]
    assert (a_short["input"], a_short["output"]) == (8.0, 40.0)
    assert a_short["cache_hit"] == 0.4
    assert a_short["cache_write"] == 10.0  # 30 分钟档，非 12 小时 $20

    a_long = by[("GPT-6.3 Astra", "长文本 · >272K")]
    assert (a_long["input"], a_long["output"]) == (16.0, 60.0)

    # GPT-4o 应取 2024-1120 现价 $2.5/$10，而非旧快照 2024-0513 的 $5/$15
    g4o = by[("GPT-4o", "default")]
    assert (g4o["input"], g4o["output"], g4o["cache_hit"]) == (2.5, 10.0, 1.25)

    # 不与官网冲突的键唯一（无重复 (canonical, condition)）
    assert len(by) == len(list(by.keys()))


# --------------------------------------------------------------------------- #
# Model Garden 主站（Gemini + 促销截止）
# --------------------------------------------------------------------------- #

def test_mg_main_flash_promo_and_after_price():
    recs = ModelGardenScraper({
        "id": "model_garden",
        "currency": "USD",
        "url": "https://cloud.google.com/model-garden/pricing?hl=en",
    }).parse(_load("model_garden.html"))
    by = {r["canonical"]: r for r in recs}
    assert set(by) == {"Gemini 3.8 Flash", "Gemini 3.7 Flash", "Gemini 3.6 Flash"}
    for r in recs:
        # 2026-12-31 前当前生效为促销价 $0.75/$3.75
        assert r["condition"] is None
        assert r["promo_until"] == "2026-12-31"
        assert r["promo_after"] == {"input": 1.5, "output": 7.5}
        assert r["cache_hit"] == 0.075
    assert (by["Gemini 3.8 Flash"]["input"], by["Gemini 3.8 Flash"]["output"]) == (0.75, 3.75)


def test_mg_promo_expired_switch_to_starting_block():
    # 构造 2027-01-05（已过促销截止日）的纯函数选择测试
    blocks = [
        (date(2026, 12, 31), None, {"input": 0.75, "output": 3.75}),
        (None, date(2027, 1, 1), {"input": 1.5, "output": 7.5}),
    ]
    chosen = ModelGardenScraper._choose_effective_block(blocks, date(2026, 12, 23))
    assert chosen is not None and chosen[2]["input"] == 0.75

    chosen_after = ModelGardenScraper._choose_effective_block(blocks, date(2027, 1, 5))
    assert chosen_after is not None and chosen_after[2]["input"] == 1.5

    # Gemini 4 Carbon 那种 through 2026-11-30 已过期块：今天 2026-12-23 应取 Starting Dec 1 块
    expired_blocks = [
        (date(2026, 11, 30), None, {"input": 2.0, "output": 10.0}),
        (None, date(2026, 12, 1), {"input": 4.0, "output": 20.0}),
    ]
    eff = ModelGardenScraper._choose_effective_block(expired_blocks, date(2026, 12, 23))
    assert eff is not None and eff[2]["input"] == 4.0


# --------------------------------------------------------------------------- #
# Model Garden 合作模型（Global tab + Claude/GPT canonical 对齐）
# --------------------------------------------------------------------------- #

def test_mg_partner_global_tab_prices():
    recs = ModelGardenScraper({
        "id": "model_garden_partner",
        "currency": "USD",
        "url": "https://cloud.google.com/model-garden/partner-models/pricing?hl=en",
    }).parse(_load("model_garden_partner.html"))
    by = _by_key(recs)
    # Global 区 Opus 5.6 为 $4/$20（非 US Multi-Region 的 $4.4/$22，也非单区域更高价）
    opus = by[("Claude Opus 5.6", None)]
    assert (opus["input"], opus["output"]) == (4.0, 20.0)
    assert opus["cache_hit"] == 0.2 and opus["cache_write"] == 5.0  # 5m 缓存写入，非 1h $8

    # Haiku 5.5 Global 区 ≤100K 为 $0.1/$0.5（100K 列正确识别，非欧洲区 0.11/0.55）
    hau = by[("Claude Haiku 5.5", None)]
    assert (hau["input"], hau["output"]) == (0.1, 0.5)
    assert hau["cache_hit"] == 0.01

    # OpenAI 型号 canonical 与官网一致（含 GPT 6.0 Astra → GPT-6 Astra 归一）
    assert ("GPT-6 Astra", "短文本 · ≤272K") in by
    g63 = by[("GPT-6.3 Astra", "短文本 · ≤272K")]
    assert (g63["input"], g63["output"]) == (8.0, 40.0)
    g63_l = by[("GPT-6.3 Astra", "长文本 · >272K")]
    assert (g63_l["input"], g63_l["output"]) == (16.0, 60.0)

    # 不含 deprecated 型号、1h Cache Write、Batch 行
    for r in recs:
        assert "deprecated" not in r["canonical"].lower()


# --------------------------------------------------------------------------- #
# 跨平台价差对比
# --------------------------------------------------------------------------- #

def test_cloud_compare_pairs_official_vs_cloud():
    records = [
        {"source": "openai", "canonical": "GPT-X", "condition": "短文本 · ≤272K",
         "input": 10.0, "output": 40.0, "cache_hit": 1.0, "cache_write": 12.5, "currency": "USD"},
        {"source": "openai", "canonical": "GPT-Y", "condition": "default",
         "input": 2.0, "output": 8.0, "cache_hit": 0.2, "currency": "USD"},
        {"source": "azure_openai", "canonical": "GPT-X", "condition": "短文本 · ≤272K",
         "input": 11.0, "output": 40.0, "cache_hit": 1.1, "cache_write": 12.5, "currency": "USD"},
        {"source": "model_garden_partner", "canonical": "GPT-Y", "condition": "default",
         "input": 2.0, "output": 8.0, "cache_hit": 0.2, "currency": "USD"},
        {"source": "model_garden_partner", "canonical": "GPT-Z", "condition": "default",
         "input": 1.0, "output": 3.0, "currency": "USD"},
    ]
    res = cloud_compare.build_comparison(records)
    by = {(p["cloud_source"], p["canonical"]): p for p in res["pairs"]}
    p_az = by[("azure_openai", "GPT-X")]
    assert p_az["status"] == "higher"
    assert p_az["fields"]["input"]["pct"] == 10.0
    assert p_az["fields"]["output"]["diff"] == 0.0

    p_mg = by[("model_garden_partner", "GPT-Y")]
    assert p_mg["status"] == "same"

    assert by[("model_garden_partner", "GPT-Z")]["status"] == "no_official_match"


def test_promo_watch_dedupes_same_promo_across_sources(tmp_path):
    records = [
        {"source": "model_garden", "canonical": "Gemini 3.8 Flash", "input": 0.75, "output": 3.75,
         "promo_until": "2026-12-31", "promo_after": {"input": 1.5, "output": 7.5}},
        {"source": "gemini", "canonical": "Gemini 3.8 Flash", "input": 0.75, "output": 3.75,
         "promo_until": "2026-12-31", "promo_after": {"input": 1.5, "output": 7.5}},
    ]
    res = promo_watch.scan(records, str(tmp_path), today=date(2026, 12, 23))
    assert len(res["alerts"]) == 1
    a = res["alerts"][0]
    assert a["source"] == "gemini"  # 官网源优先
    assert "Google Cloud 模型广场" in a["source_label"]
    assert a["urgency"] == "critical"
