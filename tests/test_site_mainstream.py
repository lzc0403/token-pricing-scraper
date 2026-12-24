from __future__ import annotations

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import site  # noqa: E402


def test_site_data_merges_catalog_canons_into_filters():
    data = site._build_site_data(os.path.join(ROOT, "data"))
    catalog_canons = {
        m["canonical"]
        for vendors in data["mainstream_sections"].values()
        for vendor in vendors
        for m in vendor["models"]
    }
    assert catalog_canons <= set(data["filter_meta"]["models"])


def test_site_data_has_five_domestic_vendor_slots():
    data = site._build_site_data(os.path.join(ROOT, "data"))
    assert [v["id"] for v in data["mainstream_sections"]["domestic"]] == [
        "deepseek", "qwen", "glm", "kimi", "minimax"
    ]


def test_site_data_has_three_overseas_vendor_slots():
    data = site._build_site_data(os.path.join(ROOT, "data"))
    assert [v["id"] for v in data["mainstream_sections"]["overseas"]] == [
        "openai", "anthropic", "google", "grok"
    ]


def test_site_data_claude_four_models_renderable():
    data = site._build_site_data(os.path.join(ROOT, "data"))
    overseas = data["mainstream_sections"]["overseas"]
    anthropic = next(v for v in overseas if v["id"] == "anthropic")
    canons = {m["canonical"] for m in anthropic["models"]}
    assert {
        "Claude Fable 5", "Claude Opus 4.8", "Claude Sonnet 5", "Claude Haiku 4.5"
    } <= canons


def test_site_data_mainstream_models_have_display_tier():
    data = site._build_site_data(os.path.join(ROOT, "data"))
    for vendors in data["mainstream_sections"].values():
        for vendor in vendors:
            for model in vendor["models"]:
                assert "display_tier" in model
                assert "context_label" in model
                assert "has_channel_price" in model


def test_site_data_has_mainstream_flags():
    data = site._build_site_data(os.path.join(ROOT, "data"))
    assert "has_domestic_mainstream" in data
    assert "has_overseas_mainstream" in data
    assert isinstance(data["has_domestic_mainstream"], bool)
    assert isinstance(data["has_overseas_mainstream"], bool)


def test_build_site_generates_without_error(tmp_path):
    out = tmp_path / "index.html"
    site.build_site(os.path.join(ROOT, "data"), str(out))
    html = out.read_text(encoding="utf-8")
    assert len(html) > 1000


def test_generated_html_has_symmetric_mainstream_sections(tmp_path):
    out = tmp_path / "index.html"
    site.build_site(os.path.join(ROOT, "data"), str(out))
    html = out.read_text(encoding="utf-8")
    assert 'data-section="domestic-mainstream"' in html
    assert 'data-section="overseas-mainstream"' in html
    assert html.count('data-vendor="') >= 9
    assert 'data-vendor-group="openai"' in html
    assert 'data-vendor-group="deepseek"' in html
    assert "ms-legacy-table" in html
    for name in ["Fable 5", "Opus 4.8", "Sonnet 5", "Haiku 4.5"]:
        assert name in html


def test_generated_html_claude_context_attributes(tmp_path):
    out = tmp_path / "index.html"
    site.build_site(os.path.join(ROOT, "data"), str(out))
    html = out.read_text(encoding="utf-8")
    # Fable 5, Opus 4.8, Sonnet 5 = 1M; Haiku 4.5 = 200K
    assert 'data-context="1000000"' in html
    assert 'data-context="200000"' in html


def test_generated_html_model_cards_have_canonical_attr(tmp_path):
    out = tmp_path / "index.html"
    site.build_site(os.path.join(ROOT, "data"), str(out))
    html = out.read_text(encoding="utf-8")
    assert 'data-canonical="Claude Fable 5"' in html
    assert 'data-canonical="DeepSeek V3.2"' in html


def test_generated_html_no_seedance_in_domestic_mainstream(tmp_path):
    out = tmp_path / "index.html"
    site.build_site(os.path.join(ROOT, "data"), str(out))
    html = out.read_text(encoding="utf-8")
    # Seedance is a video model, must not appear in domestic text mainstream cards
    domestic_start = html.find('data-section="domestic-mainstream"')
    overseas_start = html.find('data-section="overseas-mainstream"')
    if domestic_start >= 0 and overseas_start >= 0:
        domestic_html = html[domestic_start:overseas_start]
        assert "Seedance" not in domestic_html


def test_qwen_cards_show_cache_hit_and_no_pending_badge(tmp_path):
    """Qwen 官网已有隐式缓存命中价，卡片必须展示，不能再显示「待补」。"""
    out = tmp_path / "index.html"
    site.build_site(os.path.join(ROOT, "data"), str(out))
    html = out.read_text(encoding="utf-8")
    domestic_start = html.find('data-section="domestic-mainstream"')
    overseas_start = html.find('data-section="overseas-mainstream"')
    assert domestic_start >= 0 and overseas_start > domestic_start
    domestic = html[domestic_start:overseas_start]
    assert 'data-canonical="Qwen3.7 Max"' in domestic
    assert 'data-canonical="Qwen3.7 Plus"' in domestic
    # 缓存命中价（Hologres 隐式）：Max 2.88 / Plus 0.48
    assert "2.88" in domestic
    assert "0.48" in domestic
    qwen_idx = domestic.find('data-canonical="Qwen3.7 Max"')
    qwen_snip = domestic[qwen_idx : qwen_idx + 900]
    assert "待补" not in qwen_snip
    assert "官方价格页待修复" not in domestic


def test_domestic_vendor_groups_and_release_split(tmp_path):
    """按厂家分子区块；近 180 天发布进卡片，前代老型号完整收录在早期型号表。"""
    import re

    out = tmp_path / "index.html"
    site.build_site(os.path.join(ROOT, "data"), str(out))
    html = out.read_text(encoding="utf-8")
    domestic_start = html.find('data-section="domestic-mainstream"')
    overseas_start = html.find('data-section="overseas-mainstream"')
    domestic = html[domestic_start:overseas_start]

    vgroups = re.findall(r'data-vendor-group="([^"]+)"', domestic)
    assert vgroups[:5] == ["deepseek", "qwen", "glm", "kimi", "minimax"]

    # DeepSeek 卡片只有近半年新品 V4.1 Flash；V4 Pro / V3.2 进历史表而非卡片
    card_canons = re.findall(r'<article class="model-pick" data-canonical="([^"]+)"', domestic)
    assert "DeepSeek V4.1 Flash" in card_canons
    assert "DeepSeek V3.2" not in card_canons
    assert "DeepSeek V4 Pro" not in card_canons
    assert "DeepSeek V3.2" in re.findall(r'<tr class="ms-legacy-row" data-canonical="([^"]+)"', domestic)

    # 海外 GPT-4o 收录在册但不做卡片（2024 年发布）
    overseas = html[overseas_start:]
    overseas_cards = re.findall(r'<article class="model-pick" data-canonical="([^"]+)"', overseas)
    assert "GPT-4o" not in overseas_cards
    assert 'data-canonical="GPT-4o"' in overseas

    # 小米 MiMo / 豆包按用户拍板彻底移出国内主流区（卡片与早期型号表都不出现）
    assert "mimo" not in vgroups
    assert "doubao" not in vgroups
    assert "MiMo" not in domestic
    assert "Doubao" not in domestic


def test_official_rows_vendor_grouped_with_qwen_cache(tmp_path):
    """官方区 Qwen 分组 + aliyun 缓存价（不依赖真实 data/，用合成 fixture）。

    背景：aliyun 源 2026-08 线上抓 0 条（help.aliyun.com 改版/限流），
    该测试若读真实 data/watchlist.json 会因缺 Qwen 记录而 flaky。
    这里直接注入合成 watchlist，稳定验证「官方区按厂商分组 + 缓存价透传」。
    """
    import json

    wl = [
        # aliyun（Hologres，官方区）Qwen3.7 Max/Plus —— 缓存价 2.88 / 0.48
        {"source": "aliyun", "model_raw": "qwen3.7-max", "canonical": "Qwen3.7 Max",
         "input": 2.0, "output": 8.0, "cache_hit": 2.88, "currency": "CNY",
         "input_rmb": 2.0, "output_rmb": 8.0, "unit": "1M tokens"},
        {"source": "aliyun", "model_raw": "qwen3.7-plus", "canonical": "Qwen3.7 Plus",
         "input": 1.0, "output": 4.0, "cache_hit": 0.48, "currency": "CNY",
         "input_rmb": 1.0, "output_rmb": 4.0, "unit": "1M tokens"},
        # 其他官方源（deepseek / openai）各一条，验证分组连续性
        {"source": "deepseek", "model_raw": "deepseek-v4-pro", "canonical": "DeepSeek V4 Pro",
         "input": 4.0, "output": 12.0, "cache_hit": 0.8, "currency": "CNY",
         "input_rmb": 4.0, "output_rmb": 12.0, "unit": "1M tokens"},
        {"source": "openai", "model_raw": "gpt-5.6-sol", "canonical": "GPT-5.6 Sol",
         "input": 5.0, "output": 30.0, "cache_hit": 0.5, "currency": "USD",
         "input_rmb": 35.0, "output_rmb": 210.0, "unit": "1M tokens",
         "openrouter_id": "openai/gpt-5.6", "condition": "短文本 · ≤272K"},
    ]
    data_dir = tmp_path
    with open(data_dir / "watchlist.json", "w", encoding="utf-8") as f:
        json.dump(wl, f, ensure_ascii=False)

    data = site._build_site_data(str(data_dir))
    rows = data["official_rows"]
    qwen = [r for r in rows if str(r.get("canonical", "")).startswith("Qwen")]
    assert qwen, "官方区应含 Qwen 记录"
    assert any(r.get("cache_hit") == 2.88 for r in qwen)
    assert any(r.get("cache_hit") == 0.48 for r in qwen)

    sources = [r["source"] for r in rows]

    def contiguous(src: str) -> bool:
        idx = [i for i, s in enumerate(sources) if s == src]
        if not idx:
            return True
        return idx[-1] - idx[0] + 1 == len(idx)

    assert contiguous("deepseek")
    assert contiguous("aliyun")
    assert contiguous("bigmodel")


def test_split_models_by_release_rules():
    """纯函数验证：180 天窗口、最新批次保底、已下线不进卡片、≤45 天新品角标、发布日缺失进历史。"""
    from datetime import date
    from core.site_data import _split_models_by_release

    today = date(2026, 12, 24)
    ms = [
        {"canonical": "NewA", "release_date": "2026-12-01"},          # 23 天前 → 卡片 + 新品
        {"canonical": "RecentB", "release_date": "2026-07-01"},      # 近半年内 → 卡片非新品
        {"canonical": "OldC", "release_date": "2026-04-01"},         # 超半年 → 历史
        {"canonical": "VeryOldD", "release_date": "2024-05-13"},     # 老款 → 历史
        {"canonical": "NoDateE", "release_date": None},              # 无发布日 → 历史不冒充新品
        {"canonical": "DiscNewF", "release_date": "2026-11-01", "lifecycle": "discontinued"},  # 下线 → 历史
    ]
    recent, legacy, cutoff = _split_models_by_release(ms, today=today)
    assert [m["canonical"] for m in recent] == ["NewA", "RecentB"]
    assert recent[0]["is_new"] is True and recent[1]["is_new"] is False
    assert {m["canonical"] for m in legacy} == {"OldC", "VeryOldD", "NoDateE", "DiscNewF"}
    assert cutoff.isoformat() == "2026-06-27"

    # 厂商最新批次保底：全部超 180 天但仍在售 → 最新一次发布日那一批保留为卡片
    ms2 = [
        {"canonical": "B1", "release_date": "2026-06-23"},
        {"canonical": "B2", "release_date": "2026-06-23"},
        {"canonical": "Old", "release_date": "2026-01-10"},
    ]
    recent2, legacy2, _ = _split_models_by_release(ms2, today=today)
    assert {m["canonical"] for m in recent2} == {"B1", "B2"}
    assert all(m["is_latest_batch"] for m in recent2)
    assert [m["canonical"] for m in legacy2] == ["Old"]

    # 已下线型号绝不因保底进入卡片；仅剩在售旧款时保留该在售款，全部下线时 0 卡片
    ms3 = [
        {"canonical": "Disc1", "release_date": "2026-04-23", "lifecycle": "discontinued"},
        {"canonical": "Old2", "release_date": "2025-01-01"},
    ]
    recent3, legacy3, _ = _split_models_by_release(ms3, today=today)
    assert [m["canonical"] for m in recent3] == ["Old2"] and recent3[0]["is_latest_batch"]
    assert [m["canonical"] for m in legacy3] == ["Disc1"]
    recent4, legacy4, _ = _split_models_by_release([ms3[0]], today=today)
    assert recent4 == [] and len(legacy4) == 1


def test_excel_export_includes_mainstream_sheets(tmp_path):
    """验证 Excel 导出数据包含国内/海外主流目录行。"""
    data = site._build_site_data(os.path.join(ROOT, "data"))
    ms = data.get("mainstream_sections") or {}
    domestic_models = [m for v in ms.get("domestic", []) for m in v.get("models", [])]
    overseas_models = [m for v in ms.get("overseas", []) for m in v.get("models", [])]
    # 国内主流应包含 DeepSeek V3.2
    assert any(m["canonical"] == "DeepSeek V3.2" for m in domestic_models)
    # 海外主流应包含 Claude 四款
    claude_canons = {m["canonical"] for m in overseas_models if "Claude" in m.get("canonical", "")}
    assert {"Claude Fable 5", "Claude Opus 4.8", "Claude Sonnet 5", "Claude Haiku 4.5"} <= claude_canons
    # Seedance 不应出现在国内文本主流
    assert not any(m["canonical"] == "Seedance 2.0" for m in domestic_models)
