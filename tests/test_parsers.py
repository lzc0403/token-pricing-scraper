"""Parser / 匹配 单元测试（离线，基于 tests/fixtures 已保存的真实 HTML）。

运行：
    pytest tests/test_parsers.py
"""

from __future__ import annotations

import os
import sys

import pytest
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from main import _get_scraper_class  # noqa: E402
from core import currency, matcher  # noqa: E402
from scrapers.base import clean_price  # noqa: E402

FIX_DIR = os.path.join(ROOT, "tests", "fixtures")
SOURCES = {s["id"]: s for s in yaml.safe_load(open(os.path.join(ROOT, "config", "sources.yml")))}
MODELS_CFG = yaml.safe_load(open(os.path.join(ROOT, "config", "models.yml")))

# 每个源对应的 fixture 文件（kimi 为多 URL）
FIXTURE_MAP = {
    "aliyun": ["aliyun.html"],
    "mimo": ["mimo.html"],
    "mimo_intl": ["mimo.html"],
    "volcengine": ["volcengine.html"],
    "tencent": ["tencent.html"],
    "bigmodel": ["bigmodel.html"],
    "deepseek": ["deepseek.html"],
    "minimax": ["minimax.html"],
    "kimi": ["kimi1.html", "kimi2.html", "kimi3.html"],
    "kimi_ai": ["kimi_ai.html"],
    "modelmesh": ["modelmesh.html"],
    "tencent_cn": ["tencent_cn.html"],
    "aliyun_bailian": ["aliyun_bailian.json"],
    "volcengine_intl": ["volcengine_intl.html"],
    "zai": ["zai.html"],
    "anthropic": ["anthropic.html"],
    "gemini": ["gemini.html"],
    "grok": ["grok.html"],
}


def _load(name: str) -> str:
    with open(os.path.join(FIX_DIR, name), "r", encoding="utf-8", errors="ignore") as f:
        return f.read()


def _parse_source(sid: str):
    src = SOURCES[sid]
    cls = _get_scraper_class(src["parser"])
    inst = cls(src)
    recs = []
    for fn in FIXTURE_MAP[sid]:
        recs.extend(inst.parse(_load(fn)))
    return [r for r in recs if r and r.get("model_raw")]


def _all_records():
    recs = []
    for sid in FIXTURE_MAP:
        recs.extend(_parse_source(sid))
    return recs


def test_deepseek_parses_v4_models():
    recs = _parse_source("deepseek")
    models = {r["model_raw"] for r in recs}
    assert "deepseek-v4-flash" in models
    assert "deepseek-v4-pro" in models


def test_deepseek_cache_peak_dual():
    """DeepSeek 官网改版后：缓存命中与输入/输出一样分「空闲/高峰」双档。"""
    recs = _parse_source("deepseek")
    flash = next(r for r in recs if r["model_raw"] == "deepseek-v4-flash")
    assert flash.get("condition") == "峰谷计费"
    # 输入：空闲 1.5 / 高峰 3.0（元/百万tokens，flash 档）
    assert flash["peak_input_low"] == 1.5
    assert flash["peak_input_high"] == 3.0
    # 缓存命中同样双档：空闲 0.05 / 高峰 0.10
    assert flash["peak_cache_low"] == 0.05
    assert flash["peak_cache_high"] == 0.10
    assert flash["cache_hit"] == 0.1  # 主字段 = 高峰档（官网基准价）


def test_tencent_mainland_only():
    recs = _parse_source("tencent")
    assert recs, "tencent 应解析出记录"
    # 新加坡 / 海外区域不应出现（区域过滤）
    joined = " ".join(r["model_raw"] for r in recs)
    assert "新加坡" not in joined


def test_aliyun_qwen37_china_mainland():
    recs = _parse_source("aliyun")
    models = {r["model_raw"] for r in recs}
    assert models == {"Qwen3.7-Max", "Qwen3.7-Plus"}
    max_rec = next(r for r in recs if r["model_raw"] == "Qwen3.7-Max")
    # Hologres 托管模型：元/千 Token -> 元/百万 Token（×1000）
    assert max_rec["input"] == 14.4
    assert max_rec["output"] == 43.2
    # 缓存命中只取「隐式缓存命中」列（0.00288 元/千 -> 2.88 元/百万）
    assert max_rec["cache_hit"] == 2.88
    assert max_rec["currency"] == "CNY"
    plus_rec = next(r for r in recs if r["model_raw"] == "Qwen3.7-Plus")
    # Qwen3.7-Plus 取基础阶梯 ≤256K：0.00240/0.00960/0.00048 元/千 -> ×1000
    assert plus_rec["input"] == 2.4
    assert plus_rec["output"] == 9.6
    assert plus_rec["cache_hit"] == 0.48


def test_aliyun_new_layout_reads_cache_ratio_from_doc_table():
    """2026-09 改版兼容：主表取消缓存列后，缓存命中价由「缓存计费说明」表比率换算。

    fixture aliyun_v2.html 为改版后的真实页面：文本主表仅「输入单价 / 输出单价」
    两列，隐式缓存命中比率（输入单价 × 0.20）在同页说明表中给出。
    """
    src = SOURCES["aliyun"]
    cls = _get_scraper_class(src["parser"])
    inst = cls(src)
    recs = [r for r in inst.parse(_load("aliyun_v2.html")) if r and r.get("model_raw")]
    assert {r["model_raw"] for r in recs} == {"Qwen3.7-Max", "Qwen3.7-Plus"}
    max_rec = next(r for r in recs if r["model_raw"] == "Qwen3.7-Max")
    # 0.01440 元/千 -> 14.4 元/百万；缓存命中 = 14.4 × 0.20 = 2.88
    assert max_rec["input"] == 14.4
    assert max_rec["output"] == 43.2
    assert max_rec["cache_hit"] == 2.88
    plus_rec = next(r for r in recs if r["model_raw"] == "Qwen3.7-Plus")
    assert plus_rec["input"] == 2.4
    assert plus_rec["output"] == 9.6
    assert plus_rec["cache_hit"] == 0.48


def test_mimo_domestic_overseas_split_by_currency():
    """MiMo 同一页面含 ¥ / $ 两张文本表：国内源只取 ¥ 表，海外源只取 $ 表。

    ASR（按输入音频时长）与 TTS（限时免费）均非 token 计价，不得混入记录。
    """
    cn = _parse_source("mimo")
    assert {r["model_raw"] for r in cn} == {"mimo-v2.5", "mimo-v2.5-pro"}
    pro = next(r for r in cn if r["model_raw"] == "mimo-v2.5-pro")
    # 官网国内价：命中缓存 0.025 / 未命中 3.00 / 输出 6.00（元/百万 tokens）
    assert (pro["input"], pro["output"], pro["cache_hit"]) == (3.0, 6.0, 0.025)
    assert pro["currency"] == "CNY"
    lite = next(r for r in cn if r["model_raw"] == "mimo-v2.5")
    assert (lite["input"], lite["output"], lite["cache_hit"]) == (1.0, 2.0, 0.02)

    us = _parse_source("mimo_intl")
    assert {r["model_raw"] for r in us} == {"mimo-v2.5", "mimo-v2.5-pro"}
    pro_us = next(r for r in us if r["model_raw"] == "mimo-v2.5-pro")
    # 官网海外价：0.0036 / 0.435 / 0.87（美元/百万 tokens）
    assert (pro_us["input"], pro_us["output"], pro_us["cache_hit"]) == (0.435, 0.87, 0.0036)
    assert pro_us["currency"] == "USD"
    # 两源不得串档
    assert {r["currency"] for r in cn} == {"CNY"}
    assert {r["currency"] for r in us} == {"USD"}
    names = {r["model_raw"] for r in cn + us}
    assert not any("asr" in n or "tts" in n for n in names)


def test_volcengine_doubao_rows():
    recs = _parse_source("volcengine")
    assert recs, "volcengine 应解析出记录"
    models = {r["model_raw"] for r in recs}
    assert any(m.lower().startswith("doubao") or "seedance" in m.lower() for m in models)


def test_bigmodel_glm():
    recs = _parse_source("bigmodel")
    models = {r["model_raw"] for r in recs}
    # 营销后缀「新品」必须被剥离，否则 matcher 精确匹配会失败
    assert "GLM-5.2" in models
    assert "GLM-5.2 新品" not in models
    assert "GLM-5.1" in models
    glm52 = next(r for r in recs if r["model_raw"] == "GLM-5.2")
    assert glm52["input"] == 8.0
    assert glm52["output"] == 28.0


def test_minimax_m27():
    recs = _parse_source("minimax")
    models = {r["model_raw"] for r in recs}
    assert "MiniMax-M2.7" in models
    # M3 系列（py-4 行）也应被抓取，且取折后实价
    assert "MiniMax-M3" in models
    m3 = [r for r in recs if r["model_raw"] == "MiniMax-M3"]
    # 基础档 ≤512K：输入 2.1 / 输出 8.4 / 缓存读 0.42（元/百万 tokens，折后实价）
    base = next(r for r in m3 if r["input"] == 2.1)
    assert base["output"] == 8.4
    assert base["cache_hit"] == 0.42


def test_kimi_k26():
    recs = _parse_source("kimi")
    models = {r["model_raw"] for r in recs}
    assert "kimi-k2.6" in models


def test_kimi_ai_english_header():
    """kimi_ai（国际站 USD）：英文表头（Model / Input Price (Cache Hit) 等）须正确解析。"""
    recs = _parse_source("kimi_ai")
    assert recs, "kimi_ai 应解析出记录"
    by_model = {r["model_raw"]: r for r in recs}
    k3 = by_model.get("kimi-k3")
    assert k3, "kimi-k3 应被解析"
    # USD 定价：缓存命中 $0.30 / 未命中 $3.00 / 输出 $15.00
    assert k3["cache_hit"] == 0.3
    assert k3["input"] == 3.0
    assert k3["output"] == 15.0
    assert k3["context"] == "1,048,576 tokens"


def test_modelmesh_cards():
    recs = _parse_source("modelmesh")
    assert len(recs) > 10, "modelmesh 应解析出大量卡片"
    models = {r["model_raw"] for r in recs}
    for expected in ["DeepSeek-V4-Pro", "GLM-5.2", "Kimi K2.6", "MiniMax M2.7", "Qwen3.7-Max"]:
        assert expected in models, f"modelmesh 缺少 {expected}"


def test_watchlist_all_configured_targets_matched():
    recs = _all_records()
    # matcher-only synthetic record：验证配置目标覆盖，不伪装成官方 HTML fixture。
    recs.append({"model_raw": "seedance-2.0"})
    recs.append({"model_raw": "kimi-k3"})
    recs.append({"model_raw": "qwen3.8-max"})
    recs.append({"model_raw": "GLM-5.3"})
    recs.append({"model_raw": "GLM-5.3-Flash"})
    # 2026-09 新增目标：DeepSeek 官网新 API 名 deepseek-flash（=V4.1-Flash）、
    # 百炼在售 qwen3.8-flash；小米 MiMo 由 mimo 源与 tencent/modelmesh 渠道覆盖。
    recs.append({"model_raw": "deepseek-flash"})
    recs.append({"model_raw": "qwen3.8-flash"})
    recs.append({"model_raw": "mimo-v2.5"})
    recs.append({"model_raw": "mimo-v2.5-pro"})
    # 2026-12-24 补录国内新型号 synthetic records
    for raw in (
        "GLM-5.4", "qwen4-max", "kimi-k3.1-pro", "kimi-k3.2-flash",
        "MiniMax-M4", "MiniMax-M3.1-Flash",
    ):
        recs.append({"model_raw": raw})
    _, watch = matcher.build_watchlist(recs, MODELS_CFG)
    canons = {r["canonical"] for r in watch}
    targets = {m["canonical"] for m in MODELS_CFG["models"]}
    assert targets <= canons, f"未命中目标模型: {targets - canons}"


# --------------------------------------------------------------------------- #
# 边界与健壮性（需求 6）：价格含千分位、aliyun 回退、未知货币 / None / 非数字 context
# --------------------------------------------------------------------------- #
def test_clean_price_thousands_separator():
    """千分位逗号应被剔除，不报错。"""
    assert clean_price("1,234.5") == 1234.5
    assert clean_price("¥ 1,000 元") == 1000.0
    assert clean_price("2,000.00") == 2000.0


def test_aliyun_overseas_excluded_and_implicit_cache_only():
    """新加坡等海外区域不应出现；缓存命中只取隐式缓存命中，不含显式缓存。"""
    recs = _parse_source("aliyun")
    # 仅含中国内地模型
    assert {r["model_raw"] for r in recs} == {"Qwen3.7-Max", "Qwen3.7-Plus"}
    joined = " ".join(r["model_raw"] for r in recs)
    assert "新加坡" not in joined
    # 隐式缓存命中价已写入 cache_hit（元/百万 Token）
    max_rec = next(r for r in recs if r["model_raw"] == "Qwen3.7-Max")
    assert max_rec["cache_hit"] == 2.88
    # 显式缓存命中（0.00144 元/千 -> 1.44 元/百万）未被采用
    assert max_rec["cache_hit"] != 1.44


def test_get_rate_falls_back_on_empty_or_bad_env(monkeypatch):
    """GitHub 未配置 secret 时 USD_CNY_RATE 被求值为空字符串 ''，必须回退 7.0。"""
    # 空字符串（CI 未配 secret 的真实情况）
    monkeypatch.setenv("USD_CNY_RATE", "")
    assert currency.get_rate() == 7.0
    # 变量不存在
    monkeypatch.delenv("USD_CNY_RATE", raising=False)
    assert currency.get_rate() == 7.0
    # 非数字
    monkeypatch.setenv("USD_CNY_RATE", "not-a-number")
    assert currency.get_rate() == 7.0
    # 合法值应被采用
    monkeypatch.setenv("USD_CNY_RATE", "7.8")
    assert currency.get_rate() == 7.8

def test_robustness_unknown_currency_and_missing_fields():
    """未知货币 / cache_hit=None / context 非数字字符串 不应导致崩溃。"""
    # 货币换算对未知货币与 None 的健壮性（返回原值 / None，不抛异常）
    assert currency.to_rmb(5.0, "EUR", 7.0) == 5.0
    assert currency.to_rmb(None, "USD", 7.0) is None
    assert currency.get_rate() == 7.0  # 默认汇率 7.0

    # 构造一条异常记录，跑完整 enrich + store 流程确认不崩
    rec = {
        "source": "unit",
        "model_raw": "weird-model",
        "input": 1.5,
        "output": None,
        "cache_hit": None,
        "context": "not-a-number-256K",
        "condition": "x",
        "unit": "1M tokens",
        "currency": "EUR",  # 未知货币
    }
    currency.enrich([rec])
    assert rec["input_rmb"] == 1.5  # 未知货币原值
    assert rec["output_rmb"] is None
    # store 写出不应崩溃
    import tempfile
    import json
    from core import store

    td = tempfile.mkdtemp()
    paths = store.write_outputs([rec], td)
    written = json.load(open(paths["prices.json"], encoding="utf-8"))
    assert written[0]["context"] == "not-a-number-256K"


def test_tencent_cn_complete_table_overrides_overview():
    """腾讯云国内站应取完整定价表（table #1），避免概览表低价覆盖。"""
    recs = _parse_source("tencent_cn")
    glm52 = next(r for r in recs if r["model_raw"] == "GLM-5.2")
    assert glm52["input"] == 10.254
    assert glm52["output"] == 32.2282
    assert glm52["cache_hit"] == 1.9044
    k3 = next(r for r in recs if r["model_raw"] == "Kimi K3")
    assert k3["input"] == 21.974
    assert k3["output"] == 109.869
    assert k3["cache_hit"] == 2.197


def test_tencent_cn_conditions_for_deepseek():
    """DeepSeek 应同时解析出「原厂直供」与「腾讯云自建」两档。"""
    recs = _parse_source("tencent_cn")
    flash = [r for r in recs if r["model_raw"] == "DeepSeek-V4-Flash"]
    assert len(flash) == 2
    conds = {r["condition"]: r for r in flash}
    assert "原厂直供" in conds
    assert "腾讯云自建" in conds
    assert conds["原厂直供"]["cache_hit"] == 0.02
    assert conds["腾讯云自建"]["cache_hit"] == 0.2
    pro = [r for r in recs if r["model_raw"] == "DeepSeek-V4-Pro"]
    assert len(pro) == 2
    pro_cond = {r["condition"]: r for r in pro}
    assert pro_cond["原厂直供"]["input"] == 3.0
    assert pro_cond["腾讯云自建"]["input"] == 12.0


def test_tencent_cn_multiword_model_name_preserved():
    """「Kimi K3」等多词模型名不可被截断为「Kimi」。"""
    recs = _parse_source("tencent_cn")
    models = {r["model_raw"] for r in recs}
    assert "Kimi K3" in models
    assert "Kimi K2.7 Code" in models
    assert "Kimi" not in models


def test_bailian_cache_hit_is_20pct_of_input():
    """百炼缓存命中价按输入单价 ×20% 计算。"""
    recs = _parse_source("aliyun_bailian")
    flash = next(r for r in recs if r["model_raw"] == "deepseek-v4-flash")
    assert flash["input"] == 1.0
    assert flash["cache_hit"] == 0.2
    k3 = next(r for r in recs if r["model_raw"] == "kimi-k3")
    assert k3["input"] == 20.0
    assert k3["cache_hit"] == 4.0


def test_bailian_excludes_overseas_regions():
    """百炼应跳过「国际 / 美国 / 日本」等区域行。"""
    recs = _parse_source("aliyun_bailian")
    joined = " ".join(r.get("model_raw", "") for r in recs)
    assert "-us" not in joined
    # 没有显式的区域名残留，进一步断言目标模型存在
    assert any(r["model_raw"] == "deepseek-v4-pro" for r in recs)


def test_bailian_target_models_parsed():
    """百炼应命中目标模型家族：deepseek / glm / kimi / minimax / qwen3.8-flash。"""
    recs = _parse_source("aliyun_bailian")
    models = {r["model_raw"] for r in recs}
    for expected in ["deepseek-v4-flash", "deepseek-v4-pro", "deepseek-v3.2",
                     "kimi-k3", "kimi-k2.6", "kimi-k2.7-code",
                     "glm-5.2", "glm-5.1", "minimax-m3", "minimax-m2.7",
                     "qwen3.8-flash"]:
        assert expected in models, f"aliyun_bailian 缺少 {expected}"


def test_bailian_qwen38_flash_uses_domestic_price_only():
    """qwen3.8-flash 取国内（全球部署）官方原价 0.8 / 2.7，跳过「国际」部署行。

    页面同型号按部署范围分片（全球 0.8/2.7、国际 1.094/3.427），
    「国际」行被 _OVERSEAS_MARK 过滤，避免国际价覆盖国内官方价。
    """
    recs = _parse_source("aliyun_bailian")
    flash = next(r for r in recs if r["model_raw"] == "qwen3.8-flash")
    assert flash["input"] == 0.8
    assert flash["output"] == 2.7
    # 缓存命中 = 输入 × 20%
    assert flash["cache_hit"] == 0.16
    assert flash["currency"] == "CNY"
    assert flash["input"] != 1.094


def test_matcher_no_false_positive_glm5():
    """非目标模型 GLM-5 不应被误匹配为 GLM-5.1（需求#3：非目标不进 watchlist）。"""
    assert matcher.match("GLM-5", MODELS_CFG) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("qwen3.7-max", "Qwen3.7 Max"),
        ("Qwen3.7-Plus", "Qwen3.7 Plus"),
        ("doubao-seed-2.1-pro", "Doubao Seed 2.1 Pro"),
        ("doubao-seed-2.1-turbo", "Doubao Seed 2.1 Turbo"),
        ("kimi-k2.7-code", "Kimi K2.7 Code"),
        ("MiniMax-M3", "MiniMax M3"),
        ("seedance-2.0", "Seedance 2.0"),
    ],
)
def test_matcher_safe_positive_matrix(raw, expected):
    assert matcher.match(raw, MODELS_CFG) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "doubao-seed-2.0-pro",
        "doubao-seed-2.0-code",
        "doubao-seed-2.1-turbo",
    ],
)
def test_doubao_text_never_matches_seedance(raw):
    assert matcher.match(raw, MODELS_CFG) != "Seedance 2.0"


def test_qwen_max_plus_are_distinct():
    assert matcher.match("qwen3.7-max", MODELS_CFG) != matcher.match("qwen3.7-plus", MODELS_CFG)


def test_volcengine_intl_deepseek_glm_only():
    """火山云海外只收录 DeepSeek + GLM 系列。"""
    recs = _parse_source("volcengine_intl")
    assert recs, "volcengine_intl 应解析出记录"
    models = {r["model_raw"] for r in recs}
    # 目标模型全部命中
    for expected in ["deepseek-v4-pro", "deepseek-v4-flash", "deepseek-v3.2",
                     "glm-5.2", "glm-4.7"]:
        assert expected in models, f"volcengine_intl 缺少 {expected}"
    # 非 DeepSeek/GLM 模型被过滤
    assert not any(m.startswith("seed") for m in models), "seed 系列不应出现"
    assert not any(m.startswith("dola") for m in models), "dola 系列不应出现"
    assert not any(m.startswith("gpt-oss") for m in models), "gpt-oss 不应出现"


def test_volcengine_intl_date_suffix_stripped():
    """日期快照后缀（-260425/-251201/-260617/-251222）应被剥离归一。"""
    recs = _parse_source("volcengine_intl")
    models = {r["model_raw"] for r in recs}
    # 归一后不应含日期后缀
    assert "deepseek-v4-pro-260425" not in models
    assert "deepseek-v4-flash-260425" not in models
    assert "deepseek-v3-2-251201" not in models
    assert "glm-5-2-260617" not in models
    assert "glm-4-7-251222" not in models
    # 应为无后缀基准名（版本号「-」已转「.」）
    assert "deepseek-v4-pro" in models
    assert "deepseek-v3.2" in models
    assert "glm-5.2" in models
    assert "glm-4.7" in models


def test_volcengine_intl_ga_suffix_dedup():
    """GA 日期后缀（-ga-260731）应剥离，并与普通快照归一到同一基准名。"""
    recs = _parse_source("volcengine_intl")
    models = {r["model_raw"] for r in recs}
    # GA 版与普通快照都归一到 deepseek-v4-flash（去重后仅一条）
    assert "deepseek-v4-flash-ga" not in models, "GA 后缀未剥离"
    assert "deepseek-v4-flash-ga-260731" not in models
    flash = [r for r in recs if r["model_raw"] == "deepseek-v4-flash"]
    assert len(flash) == 1, f"flash 应去重为 1 条，实为 {len(flash)}"
    assert flash[0]["input"] == 0.14 and flash[0]["output"] == 0.28


def test_volcengine_intl_deepseek_condition():
    """DeepSeek 行应标「火山引擎自部署」condition。"""
    recs = _parse_source("volcengine_intl")
    for r in recs:
        if r["model_raw"].startswith("deepseek"):
            assert r["condition"] == "火山引擎自部署", \
                f"DeepSeek 行 condition 应为「火山引擎自部署」，实为 {r['condition']}"
    # GLM 行 condition 应为 None
    for r in recs:
        if r["model_raw"].startswith("glm"):
            assert r["condition"] is None, \
                f"GLM 行 condition 应为 None，实为 {r['condition']}"


def test_volcengine_intl_currency_usd():
    """火山云海外为 USD 结算。"""
    recs = _parse_source("volcengine_intl")
    assert all(r["currency"] == "USD" for r in recs)


def test_volcengine_intl_tier_dedup_first_row():
    """分层定价的模型（如 deepseek-v3-2）只保留首行（基准档）。"""
    recs = _parse_source("volcengine_intl")
    v32 = [r for r in recs if r["model_raw"] == "deepseek-v3.2"]
    assert len(v32) == 1, f"deepseek-v3.2 应只保留首行，实有 {len(v32)} 条"
    # 首行 = [0, 32] 档：输入 0.28 / 输出 0.42 / 缓存 0.056
    assert v32[0]["input"] == 0.28
    assert v32[0]["output"] == 0.42
    assert v32[0]["cache_hit"] == 0.056


def test_volcengine_intl_skips_batch_and_video_tables():
    """应跳过「批量推理」表和「视频生成」表，只取在线推理标准表。"""
    recs = _parse_source("volcengine_intl")
    # 批量推理表的 glm-4-7 价是 0.3/1.1，在线表是 0.6/2.2；应取在线表
    glm47 = next(r for r in recs if r["model_raw"] == "glm-4.7")
    assert glm47["input"] == 0.6
    assert glm47["output"] == 2.2
    # 视频表（dreamina-seedance / seedance）不应出现
    assert not any("seedance" in r["model_raw"].lower() for r in recs)


# --------------------------------------------------------------------------- #
# 智谱 Z.ai 海外站（USD）
# --------------------------------------------------------------------------- #
def test_zai_text_models_parsed():
    """Z.ai 应解析出 GLM 文本模型系列（USD）。"""
    recs = _parse_source("zai")
    assert recs, "zai 应解析出记录"
    models = {r["model_raw"] for r in recs}
    for expected in ["GLM-5.2", "GLM-5.1", "GLM-5", "GLM-5-Turbo",
                     "GLM-4.7", "GLM-4.6", "GLM-4.5", "GLM-4.5-Air"]:
        assert expected in models, f"zai 缺少 {expected}"


def test_zai_vision_models_excluded():
    """GLM-5V / GLM-4.6V / GLM-OCR 等视觉模型应被过滤。"""
    recs = _parse_source("zai")
    models = {r["model_raw"] for r in recs}
    assert not any("V-Turbo" in m or "4.6V" in m or "4.5V" in m for m in models), \
        "视觉模型不应出现"
    assert not any("ocr" in m.lower() for m in models), "OCR 模型不应出现"


def test_zai_currency_usd():
    """Z.ai 全站 USD 结算。"""
    recs = _parse_source("zai")
    assert recs
    assert all(r["currency"] == "USD" for r in recs)


def test_zai_glm52_pricing():
    """GLM-5.2 定价应为 $1.4/$4.4，缓存 $0.26。"""
    recs = _parse_source("zai")
    glm52 = next(r for r in recs if r["model_raw"] == "GLM-5.2")
    assert glm52["input"] == 1.4
    assert glm52["output"] == 4.4
    assert glm52["cache_hit"] == 0.26


def test_zai_condition_none():
    """Z.ai 是智谱官方国际站原价，无来源类型区分，condition 应为 None。"""
    recs = _parse_source("zai")
    for r in recs:
        assert r["condition"] is None, f"{r['model_raw']} condition 应为 None"


# ---------------------------------------------------------------------------
# 海外厂商官网源（anthropic / gemini / grok）
# ---------------------------------------------------------------------------


def test_anthropic_official_pricing():
    """Anthropic 官网：Opus 5 = $5/$25，5m cache write $6.25，cache hit $0.5。"""
    recs = _parse_source("anthropic")
    assert len(recs) >= 10
    opus = next(r for r in recs if r["model_raw"] == "Claude Opus 5")
    assert opus["input"] == 5.0
    assert opus["output"] == 25.0
    assert opus["cache_hit"] == 0.5
    assert opus["cache_write"] == 6.25
    assert opus["openrouter_id"] == "anthropic/claude-opus-5"
    # 退役/限量模型不收录
    names = {r["model_raw"] for r in recs}
    assert "Claude Opus 4.1" not in names
    assert all(r["model_raw"] in {
        "Claude Fable 5", "Claude Opus 5", "Claude Opus 4.8", "Claude Opus 4.7",
        "Claude Opus 4.6", "Claude Opus 4.5", "Claude Sonnet 5",
        "Claude Sonnet 4.6", "Claude Sonnet 4.5", "Claude Haiku 4.5",
    } for r in recs)


def test_gemini_promo_price_effective():
    """Gemini 官网：促销期取 $0.75/$3.75（through 2026-12-31 未过期）。"""
    recs = _parse_source("gemini")
    names = {r["model_raw"] for r in recs}
    assert {"Gemini 3.8 Flash", "Gemini 3.7 Flash", "Gemini 3.6 Flash"} == names
    # 收录口径：Gemini 只留 3.8/3.7/3.6，旧版（3.5/2.5）一律不收录
    assert not {"Gemini 3.5 Flash", "Gemini 2.5 Pro", "Gemini 2.5 Flash", "Gemini 3.5 Pro"} & names
    f37 = next(r for r in recs if r["model_raw"] == "Gemini 3.7 Flash")
    assert f37["input"] == 0.75  # 促销价生效中，非标准价 $1.50
    assert f37["output"] == 3.75
    assert f37["openrouter_id"] == "google/gemini-3.7-flash"
    # 3.8 Flash（2026-09 GA）与 3.7 同价，同为促销期
    f38 = next(r for r in recs if r["model_raw"] == "Gemini 3.8 Flash")
    assert f38["input"] == 0.75
    assert f38["output"] == 3.75
    assert f38["cache_hit"] == 0.075
    assert f38["openrouter_id"] == "google/gemini-3.8-flash"


def test_gemini_promo_effective_not_standard():
    """促销段取**当前生效的促销价**，不是标准价（标准价 $1.50/$7.50 在 2027-01 才生效）。

    历史 bug 教训（已修 + 模型已下架）：2.5 Pro 曾取 $2.50/>200k 档导致与
    缓存价（≤200k 档）混搭；2.5 Flash 曾把输入价取成音频档 $1.00。现 Gemini
    只收 3.8/3.7/3.6（3.x 无多档位并列，仅促销段），此回归测试保住「取生效价」
    的语义。
    """
    recs = _parse_source("gemini")
    f36 = next(r for r in recs if r["model_raw"] == "Gemini 3.6 Flash")
    assert f36["input"] == 0.75     # 促销价，非 1.5 标准价
    assert f36["output"] == 3.75    # 促销价，非 7.5 标准价
    assert f36["cache_hit"] == 0.075
    # 所有在册 3.x 模型输入/输出一致（同一促销档）
    for r in recs:
        assert r["input"] == 0.75 and r["output"] == 3.75


def test_gemini_cache_storage_price():
    """缓存存储价单独落 cache_storage（$/1M tokens/小时），不混入 cache_write。"""
    recs = _parse_source("gemini")
    f38 = next(r for r in recs if r["model_raw"] == "Gemini 3.8 Flash")
    assert f38["cache_storage"] == 0.5   # 促销期 storage 价
    f37 = next(r for r in recs if r["model_raw"] == "Gemini 3.7 Flash")
    assert f37["cache_storage"] == 0.5
    # Google 无按 token 的缓存写入价
    assert all(r.get("cache_write") is None for r in recs)


def test_grok_official_dual_tier():
    """Grok 官网：4.6 标准档 $2/$6，长上下文档 $4/$12，缓存 $0.5/$1.0。"""
    recs = _parse_source("grok")
    std = next(r for r in recs if r.get("condition") == "default")
    assert std["input"] == 2.0
    assert std["output"] == 6.0
    assert std["cache_hit"] == 0.5
    assert std["openrouter_id"] == "x-ai/grok-4.6"
    longr = next(r for r in recs if "长上下文" in str(r.get("condition") or ""))
    assert longr["input"] == 4.0
    assert longr["output"] == 12.0
    # 官网无缓存写入价字段
    assert all(r.get("cache_write") is None for r in recs)


def test_anthropic_official_two_level_header():
    """Anthropic 官网改版后：两级表头 + 描述贴型号 + rowspan 双档取基准档。"""
    html = """
    <table>
      <tr><th>Model</th><th>Base tokens</th><th>Prompt caching</th></tr>
      <tr><th>Name</th><th>Input</th><th>Output</th><th>5m writes</th>
          <th>1h writes</th><th>Hits and refreshes</th></tr>
      <tr data-featured=""><td><a href="/docs/en/models/opus-5-6/overview">Claude Opus 5.6</a>
          <span>For long-running agentic coding and knowledge work</span></td>
          <td>$4 / MTok</td><td>$20 / MTok</td><td>$5 / MTok</td><td>$8 / MTok</td><td>$0.20 / MTok</td></tr>
      <tr data-featured=""><td><a>Claude Sonnet 5.6</a><span>The best combination</span></td>
          <td>$2 / MTok</td><td>$10 / MTok</td><td>$2.50 / MTok</td><td>$4 / MTok</td><td>$0.10 / MTok</td></tr>
      <tr><td rowspan="2"><a>Claude Haiku 5.5</a><span>For high-volume tasks</span></td>
          <td>$0.10 / MTokfor prompts up to 100,000 tokens</td><td>$0.50 / MTok</td>
          <td>$0.125 / MTok</td><td>$0.20 / MTok</td><td>$0.01 / MTok</td></tr>
      <tr><td>$0.50 / MTokfor prompts over 100,000 tokens</td><td>$2.50 / MTok</td>
          <td>$0.625 / MTok</td><td>$1 / MTok</td><td>$0.05 / MTok</td></tr>
      <tr><td>Claude Opus 4.1\ue0f0</td><td>$15 / MTok</td><td>$75 / MTok</td>
          <td>$18.75 / MTok</td><td>$30 / MTok</td><td>$1.50 / MTok</td></tr>
      <tr><td>Claude Mythos 5.2\ue0a1</td><td>$8 / MTok</td><td>$40 / MTok</td>
          <td>$10 / MTok</td><td>$16 / MTok</td><td>$0.20 / MTok</td></tr>
    </table>
    """
    from scrapers.anthropic import AnthropicScraper

    src = SOURCES["anthropic"]
    recs = AnthropicScraper(src).parse(html)
    assert [r["model_raw"] for r in recs] == [
        "Claude Opus 5.6", "Claude Sonnet 5.6", "Claude Haiku 5.5",
    ]
    opus = recs[0]
    assert (opus["input"], opus["output"], opus["cache_write"], opus["cache_hit"]) == (4.0, 20.0, 5.0, 0.2)
    assert opus["openrouter_id"] == "anthropic/claude-opus-5.6"
    assert opus["official_featured"] is True
    sonnet = recs[1]
    assert (sonnet["input"], sonnet["output"], sonnet["cache_write"], sonnet["cache_hit"]) == (2.0, 10.0, 2.5, 0.1)
    haiku = recs[2]
    # 多档位单元格取基准档 prices[0]
    assert (haiku["input"], haiku["output"], haiku["cache_write"], haiku["cache_hit"]) == (0.1, 0.5, 0.125, 0.01)


def test_gemini_markdown_layout_and_promo_metadata():
    """Gemini 官网改版（无 h2/h3，Markdown 标题）+ 促销截止日与调后价。"""
    html = """
    ## Gemini 3.8 Flash {#gemini-3.8-flash}
    *[`gemini-3.8-flash`](/docs/models/gemini-3.8-flash)*
    Standard
    <table>
      <tr><th>Feature</th><th>Free Tier</th><th>Paid Tier, per 1M tokens in USD</th></tr>
      <tr><td>Input price</td><td>Free of charge</td>
          <td>$0.75 through December 31, 2026. $1.50 starting January 1, 2027.</td></tr>
      <tr><td>Output price (including thinking tokens)</td><td>Free of charge</td>
          <td>$3.75 through December 31, 2026. $7.50 starting January 1, 2027.</td></tr>
      <tr><td>Context caching price</td><td>Free of charge</td>
          <td>$0.075 through December 31, 2026. $0.15 starting January 1, 2027.
              $0.50 / 1,000,000 tokens per hour (storage price) through December 31, 2026.
              $1.00 / 1,000,000 tokens per hour (storage price) starting January 1, 2027.</td></tr>
    </table>
    ## Gemini 3.8 Flash TTS {#gemini-3.8-flash-tts}
    <table><tr><td>Input price</td><td>Free</td><td>$0.10</td></tr></table>
    """
    from scrapers.gemini import GeminiScraper

    recs = GeminiScraper(SOURCES["gemini"]).parse(html)
    assert len(recs) == 1
    r = recs[0]
    assert (r["model_raw"], r["input"], r["output"], r["cache_hit"], r["cache_storage"]) == (
        "Gemini 3.8 Flash", 0.75, 3.75, 0.075, 0.5,
    )
    assert r["promo_until"] == "2026-12-31"
    assert r["promo_after"] == {
        "input": 1.5, "output": 7.5, "cache_hit": 0.15, "cache_storage": 1.0,
    }


def test_openai_deprecated_label_dict():
    """OpenAI 官网把 deprecated 行模型名包成 dict，需解出 label 不崩溃。"""
    from scrapers.openai import OpenaiScraper

    rows = [1, [[1, [[0, {"label": [0, "gpt-4o"], "deprecated": [0, True]}],
                     [0, 2.5], [0, 1.25], [0, 10]]]]]
    items = OpenaiScraper._parse_rows_value(rows)
    assert items == [("gpt-4o", [2.5, 1.25, 10.0])]


def test_openai_zh_short_long_context_tiers():
    """zh-Hans 官网页：Standard 11 列长短上下文分档 + deprecated/mini 过滤 + GPT-4o 保留。"""
    import json as _json

    from scrapers.openai import OpenaiScraper

    props_standard = {
        "tier": [0, "standard"],
        "rows": [1, [
            [1, [[0, "gpt-6.3-astra"], [0, 8], [0, 0.4], [0, 10], [0, 40]]],
            [1, [[0, "gpt-5.5 (<272K 上下文长度)"], [0, 5], [0, 0.5], [0, "-"], [0, 30]]],
            [1, [[0, "gpt-5.4-mini"], [0, 0.75], [0, 0.075], [0, 4.5]]],
            [1, [[0, {"label": [0, "gpt-5.1"], "deprecated": [0, True]}], [0, 1.25], [0, 0.125], [0, 10]]],
            [1, [[0, {"label": [0, "gpt-4o"], "deprecated": [0, True]}], [0, 2.5], [0, 1.25], [0, 10]]],
        ]],
    }
    props_fast = {
        "tier": [0, "fast"],
        "rows": [1, [
            [1, [[0, "gpt-6.3-astra"], [0, 16], [0, 0.8], [0, 20], [0, 80]]],
        ]],
    }
    md = (
        "# 定价\n\n### Standard pricing data\n\n"
        "| 模型 | 短上下文输入 | 短上下文输出 | 短上下文已缓存输入 | 短上下文缓存写入（30 分钟） | 短上下文缓存写入（12 小时） | 长上下文输入 | 长上下文输出 | 长上下文已缓存输入 | 长上下文缓存写入（30 分钟） | 长上下文缓存写入（12 小时） |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| gpt-6.3-astra | $8.00 | $40.00 | $0.40 | $10.00 | $20.00 | $16.00 | $60.00 | $0.80 | $20.00 | $40.00 |\n"
        "| gpt-5.5 (<272K 上下文长度) | $5.00 | $30.00 | $0.50 | - | - | $10.00 | $45.00 | $1.00 | - | - |\n\n"
        "| 模型 | 输入 | 输出 | 缓存输入 |\n| --- | --- | --- | --- |\n"
        "| gpt-5.1 | $1.25 | $10.00 | $0.125 |\n"
        "| gpt-4o | $2.50 | $10.00 | $1.25 |\n\n"
        "### Fast pricing data\n\n"
        "| 模型 | 输入 | 输出 | 缓存输入 |\n| --- | --- | --- | --- |\n"
        "| gpt-6.3-astra | $16.00 | $80.00 | $0.80 |\n"
    )
    html = (
        f'<astro-island component-export="TextTokenPricingTables" props=\'{_json.dumps(props_standard)}\'></astro-island>'
        f'<astro-island component-export="TextTokenPricingTables" props=\'{_json.dumps(props_fast)}\'></astro-island>'
        f'<script type="application/json" data-localized-copy>{_json.dumps(md)}</script>'
    )
    s = OpenaiScraper({"id": "openai", "parser": "openai", "currency": "USD", "url": "https://developers.openai.com/zh-Hans/api/docs/pricing"})
    rs = s.parse(html)
    by_key = {(r["canonical"], r["condition"]): r for r in rs}
    canons = {r["canonical"] for r in rs}

    # 新型号 GPT-6.3 Astra 短/长双档 + 缓存命中 + 30m 缓存写入，不受 fast 档干扰
    assert by_key[("GPT-6.3 Astra", "短文本 · ≤272K")]["input"] == 8.0
    assert by_key[("GPT-6.3 Astra", "短文本 · ≤272K")]["output"] == 40.0
    assert by_key[("GPT-6.3 Astra", "短文本 · ≤272K")]["cache_write"] == 10.0
    long_r = by_key[("GPT-6.3 Astra", "长文本 · >272K")]
    assert (long_r["input"], long_r["output"], long_r["cache_hit"], long_r["cache_write"]) == (16.0, 60.0, 0.8, 20.0)

    # 中文 (<272K 上下文长度) 后缀剥离
    assert by_key[("GPT-5.5", "长文本 · >272K")]["model_raw"] == "gpt-5.5"
    assert by_key[("GPT-5.5", "长文本 · >272K")]["output"] == 45.0

    # 过滤规则：deprecated 的 5.1 剔除，mini 剔除，GPT-4o 保留且不进卡片目录登记
    assert "GPT-5.1" not in canons
    assert "GPT-5.4 Mini" not in canons
    assert "GPT-4o" in canons
    r4o = by_key[("GPT-4o", "default")]
    assert (r4o["input"], r4o["output"], r4o["cache_hit"]) == (2.5, 10.0, 1.25)
    assert r4o["official_featured"] is False


# --------------------------------------------------------------------------- #
# 2026-12-24 官网改版后的新布局单元测试（不依赖真实 data/）
# --------------------------------------------------------------------------- #
def test_kimi_merged_single_page_multi_table_headers():
    """K3 表带合并组表头 + 5m/1h 缓存写入列；缓存命中必须取「缓存命中」而非写入价。"""
    html = """
    <html><body>
    <table>
      <tr><th>模型</th><th>基础 tokens</th><th></th><th>上下文缓存</th><th></th><th></th></tr>
      <tr><th>名称</th><th>输入</th><th>输出</th><th>缓存命中</th><th>缓存写入（5min）</th><th>缓存写入（1h）</th></tr>
      <tr><td>kimi-k3.2-flash</td><td>¥2.00 / MTok</td><td>¥8.00 / MTok</td><td>¥0.04 / MTok</td><td>¥2.00</td><td>¥4.00</td></tr>
      <tr><td>kimi-k3.1-pro</td><td>¥13.00 / MTok</td><td>¥68.00 / MTok</td><td>¥1.30 / MTok</td><td>¥13.00</td><td>¥26.00</td></tr>
    </table>
    <table>
      <tr><th>Model</th><th>Base tokens</th><th>Prompt caching</th></tr>
      <tr><th>Name</th><th>Input</th><th>Output</th><th>Cached Input</th><th>5m writes</th><th>1h writes</th></tr>
      <tr><td>kimi-k3.1-pro</td><td>$2.00</td><td>$10.00</td><td>$0.20</td><td>$2.00</td><td>$4.00</td></tr>
    </table>
    </body></html>
    """
    inst = _get_scraper_class("kimi")({"id": "kimi", "currency": "CNY"})
    rs = inst.parse(html)
    assert [r["model_raw"] for r in rs] == ["kimi-k3.2-flash", "kimi-k3.1-pro"]
    assert (rs[0]["input"], rs[0]["output"], rs[0]["cache_hit"]) == (2.0, 8.0, 0.04)
    assert rs[0]["cache_write"] is None
    assert (rs[1]["input"], rs[1]["output"], rs[1]["cache_hit"]) == (13.0, 68.0, 1.3)


def test_minimax_new_table_promo_and_highspeed_excluded():
    """MiniMax 新 <table>：划线原价+折后价取折后价；排除 M4-Highspeed 与 M4-Internal。"""
    html = """
    <table>
      <tr><th>模型</th><th>输入长度</th><th>输入价格</th><th>输出价格</th><th>缓存命中</th></tr>
      <tr><td>MiniMax-M4</td><td>≤ 1M</td><td>5.00</td><td>20.00</td><td>0.30</td></tr>
      <tr><td>MiniMax-M4-Highspeed</td><td>≤ 1M</td><td>10.00</td><td>40.00</td><td>0.60</td></tr>
      <tr><td>MiniMax-M3.1-Flash</td><td>≤ 1M</td><td>1.00</td><td>4.00</td><td>0.10</td></tr>
      <tr><td>MiniMax-M3</td><td>≤ 512K</td><td><del>4.20</del> 2.10</td><td><del>16.8</del> 8.4</td><td>0.42</td></tr>
    </table>
    """
    inst = _get_scraper_class("minimax")({"id": "minimax", "currency": "CNY"})
    rs = inst.parse(html)
    names = {r["model_raw"] for r in rs}
    assert "MiniMax-M4-Highspeed" not in names and "MiniMax-M4" in names
    by_name = {r["model_raw"]: r for r in rs}
    assert (by_name["MiniMax-M4"]["input"], by_name["MiniMax-M4"]["output"], by_name["MiniMax-M4"]["cache_hit"]) == (5.0, 20.0, 0.3)
    assert (by_name["MiniMax-M3"]["input"], by_name["MiniMax-M3"]["output"]) == (2.1, 8.4)


def test_bigmodel_card_layout_and_exclusions():
    """BigModel 新卡片：排除 OCR / TTS / 视觉 V 系列；划线原价排除。"""
    html = """
    <div class="card-body">
      <div class="card-title">GLM-5.4</div>
      <table class="price-table">
        <tr><td>上下文</td><td>1M</td></tr>
        <tr><td>输入单价</td><td>8元 / M</td></tr>
        <tr><td>输出单价</td><td>28元 / M</td></tr>
        <tr><td>缓存命中</td><td>2元 / M</td></tr>
      </table>
    </div>
    <div class="card-body">
      <div class="card-title">GLM-OCR</div>
      <table class="price-table"><tr><td>输入单价</td><td>1元 / M</td></tr><tr><td>输出单价</td><td>1元 / M</td></tr></table>
    </div>
    <div class="service-card">
      <div class="card-title">GLM-5.3-Flash</div>
      <div class="field-group"><span class="field-label">输入价格</span><span class="field-value"><del>0.8</del> 0.4元</span></div>
      <div class="field-group"><span class="field-label">输出价格</span><span class="field-value">2.8元</span></div>
    </div>
    """
    inst = _get_scraper_class("bigmodel")({"id": "bigmodel", "currency": "CNY"})
    rs = inst.parse(html)
    assert {r["model_raw"] for r in rs} == {"GLM-5.4", "GLM-5.3-Flash"}
    m54 = next(r for r in rs if r["model_raw"] == "GLM-5.4")
    assert (m54["input"], m54["output"], m54["cache_hit"]) == (8.0, 28.0, 2.0)


def test_gemini_markdown_layout_gemini4_codenames():
    """Gemini 新版 Markdown 转义表：4 代号系列解析，已弃用 Argon 不收录。"""
    import html as _h
    inner = (
        "## Gemini Helium {#gemini-helium}\n"
        "<table><tr><th>Tier</th><th>Free</th><th>Paid</th></tr>"
        "<tr><td>Input price</td><td>Free</td><td>$1.50</td></tr>"
        "<tr><td>Output price</td><td>Free</td><td>$7.50</td></tr>"
        "<tr><td>Context caching</td><td>—</td><td>$0.075</td></tr></table>\n"
        "## Gemini 4 Argon {#gemini-4-argon}\n"
        "<table><tr><td>Input price</td><td>Free</td><td>$4.00</td></tr></table>\n"
    )
    page = f"<noscript><pre>{_h.escape(inner)}</pre></noscript>"
    # 解析器对 html.unescape 后的文本匹配（与实际官网 noscript 流程一致）
    inst = _get_scraper_class("gemini")({"id": "gemini", "currency": "USD"})
    unescaped = inst.parse(page) or None
    if not unescaped:
        rs = inst.parse(_h.unescape(page))
    else:
        rs = unescaped
    by_name = {r["model_raw"]: r for r in rs}
    assert "Gemini Helium" in by_name
    assert "Argon" not in " ".join(by_name)
    h = by_name["Gemini Helium"]
    assert (h["input"], h["output"], h["cache_hit"]) == (1.5, 7.5, 0.075)
    assert h["openrouter_id"] == "google/gemini-helium"


def test_grok_47_standard_and_long_context():
    """Grok 4.7 标准档与 ≥200K 长上下文档分列。"""
    import json as _json
    payload = {"clusterConfigs": [{"languageModels": [{
        "name": "grok-4.7",
        "promptTextTokenPrice": "20000", "completionTextTokenPrice": "60000",
        "cachedPromptTokenPrice": "5000",
        "promptTextTokenPriceLongContext": "40000", "completionTokenPriceLongContext": "120000",
        "cachedPromptTokenPriceLongContext": "10000",
        "longContextThreshold": "200000", "maxPromptLength": 500000,
    }]}]}
    page = f"<script>globalThis.__XAI_PUBLIC_MODELS__ = {_json.dumps(payload)};</script>"
    inst = _get_scraper_class("grok")({"id": "grok", "currency": "USD"})
    rs = inst.parse(page)
    by_c = {r["condition"]: r for r in rs}
    assert by_c["default"]["input"] == 2.0 and by_c["default"]["output"] == 6.0
    assert by_c["长上下文 · ≥200K"]["input"] == 4.0 and by_c["长上下文 · ≥200K"]["output"] == 12.0
    assert by_c["default"]["openrouter_id"] == "x-ai/grok-4.7"


def test_bailian_qwen4_max_explicit_cache_and_highspeed_separate():
    """百炼：qwen4-max 收录；内嵌显式缓存价优先；highspeed 不并入标准版。"""
    import json as _json
    body = """
    <table>
      <tr><th>模型</th><th>阶梯</th><th>输入</th><th>输出</th></tr>
      <tr><td>qwen4-max<br/>上下文缓存享有折扣</td><td>0&lt;Token≤1M</td><td>10元</td><td>30元</td></tr>
      <tr><td>kimi-k3.1-pro</td><td>默认</td><td>13元缓存命中输入：1.3元</td><td>68元</td></tr>
      <tr><td>kimi-k3.1-pro-highspeed</td><td>默认</td><td>26元缓存命中输入：1.3元</td><td>136元</td></tr>
    </table>
    """
    page = _json.dumps({"data": {"content": body}})
    inst = _get_scraper_class("bailian")({"id": "aliyun_bailian", "currency": "CNY"})
    by_raw = {r["model_raw"]: r for r in inst.parse(page)}
    assert (by_raw["qwen4-max"]["input"], by_raw["qwen4-max"]["output"], by_raw["qwen4-max"]["cache_hit"]) == (10.0, 30.0, 2.0)
    assert (by_raw["kimi-k3.1-pro"]["input"], by_raw["kimi-k3.1-pro"]["cache_hit"]) == (13.0, 1.3)
    assert by_raw["kimi-k3.1-pro-highspeed"]["input"] == 26.0
