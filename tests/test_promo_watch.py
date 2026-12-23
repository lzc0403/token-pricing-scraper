"""core/promo_watch.py 单元测试：官网小字优惠期截止日提醒。"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from core import promo_watch, report


def _record(until: str = "2026-12-31", cur: float = 0.75, after: float = 1.5) -> dict:
    return {
        "source": "gemini",
        "canonical": "Gemini 3.8 Flash",
        "model_raw": "Gemini 3.8 Flash",
        "input": cur,
        "output": 3.75,
        "cache_hit": 0.075,
        "cache_storage": 0.5,
        "promo_until": until,
        "promo_after": {
            "input": after,
            "output": 7.5,
            "cache_hit": 0.15,
            "cache_storage": 1.0,
        },
    }


def test_promo_watch_critical_and_writes_file(tmp_path: Path):
    res = promo_watch.scan([_record()], str(tmp_path), today=date(2026, 12, 23))
    assert len(res["alerts"]) == 1
    a = res["alerts"][0]
    assert a["urgency"] == "critical"
    assert a["days_left"] == 8
    assert a["until"] == "2026-12-31"
    inp = next(f for f in a["fields"] if f["field"] == "input")
    assert (inp["current"], inp["after"], inp["pct"]) == (0.75, 1.5, 100.0)
    saved = json.loads((tmp_path / "promo_alerts.json").read_text(encoding="utf-8"))
    assert saved["alerts"] == res["alerts"]
    text = promo_watch.report_section(res)
    assert "官方优惠期到期提醒" in text
    assert "$0.75 → $1.5" in text


def test_promo_watch_warning_and_expired():
    warn = promo_watch.scan([_record("2027-01-15")], today=date(2026, 12, 23))
    assert len(warn["alerts"]) == 1
    assert warn["alerts"][0]["urgency"] == "warning"
    assert warn["alerts"][0]["days_left"] == 23

    beyond = promo_watch.scan([_record("2027-03-01")], today=date(2026, 12, 23))
    assert beyond["alerts"] == []

    expired = promo_watch.scan([_record("2026-12-20")], today=date(2026, 12, 23))
    assert expired["alerts"][0]["urgency"] == "expired"
    assert expired["alerts"][0]["days_left"] == -3


def test_promo_in_report_and_issue_body():
    res = promo_watch.scan([_record()], today=date(2026, 12, 23))
    report_md, issue_md = report.build_report([], [], {}, promo_alerts=res)
    assert "官方优惠期到期提醒" in report_md
    assert "官方优惠期到期提醒" in issue_md
