"""Offline unit test for the live-lane probe's summary arithmetic.

Fixed synthetic latencies only: no network, no key, no inference. The percentiles are
nearest-rank, and the timeout fractions are counted over the calls that actually answered.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import probe_live_lane as probe  # noqa: E402

LAT = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 100.0]


def _row(i, wall, **kw):
    row = {
        "phase": "A", "i": i, "http_status": 200, "wall_s": wall,
        "prompt_tokens": 600, "completion_tokens": 200, "reasoning_tokens": 0,
        "finish_reason": "stop", "content_empty": False, "parse_ok": True,
        "receipt_ok": True, "req_hash_ok": True, "resp_hash_ok": True, "signer_ok": True,
    }
    row.update(kw)
    return row


def _rows():
    rows = [_row(i, v) for i, v in enumerate(LAT)]
    rows[0]["parse_ok"] = False
    rows[1]["finish_reason"] = "length"
    rows[2]["receipt_ok"] = False
    rows[3]["req_hash_ok"] = False
    rows[4]["resp_hash_ok"] = False
    rows[5]["signer_ok"] = False
    rows[6]["content_empty"] = True
    rows.append({"phase": "A", "i": 10, "http_status": 500, "error": "HTTPError",
                 "statuses": [500]})
    return rows


def test_percentile_is_nearest_rank():
    assert probe.percentile(LAT, 0.50) == 5.0   # ceil(5.0) = 5th value
    assert probe.percentile(LAT, 0.90) == 9.0   # ceil(9.0) = 9th value
    assert probe.percentile(LAT, 0.95) == 100.0  # ceil(9.5) = 10th value
    assert probe.percentile(LAT, 0.99) == 100.0
    assert probe.percentile([], 0.5) is None


def test_summary_counts_failures_and_tokens():
    s = probe.summarise(_rows())
    assert s["n_attempted"] == 11
    assert s["n_ok"] == 10
    assert s["latency"]["n"] == 10
    assert s["latency"]["p50"] == 5.0
    assert s["latency"]["p90"] == 9.0
    assert s["latency"]["p95"] == 100.0
    assert s["latency"]["p99"] == 100.0
    assert s["latency"]["max"] == 100.0
    assert s["latency"]["mean"] == 14.5
    assert (s["over_30"], s["over_60"], s["over_90"]) == (1, 1, 1)
    assert s["frac_over_30"] == 0.1
    assert s["frac_over_90"] == 0.1
    assert s["unparseable"] == 1
    assert s["finish_length"] == 1
    assert s["receipt_fail"] == 1
    assert s["req_hash_mismatch"] == 1
    assert s["resp_hash_mismatch"] == 1
    assert s["signer_fail"] == 1
    assert s["empty_content"] == 1
    assert s["errors"] == {"HTTPError": 1}
    assert s["mean_prompt_tokens"] == 600.0
    assert s["mean_completion_tokens"] == 200.0
    assert s["n_usage"] == 10


def test_error_rows_do_not_enter_latency():
    s = probe.summarise([{"phase": "A", "http_status": None, "error": "Timeout"}])
    assert s["n_ok"] == 0
    assert s["latency"]["n"] == 0
    assert s["latency"]["p50"] is None
    assert s["frac_over_90"] is None
    assert s["errors"] == {"Timeout": 1}


def test_wilson_interval_brackets_the_point_estimate():
    lo, hi = probe.wilson(1, 10)
    assert 0.0 <= lo < 0.1 < hi <= 1.0
    assert probe.wilson(0, 0) == (None, None)
    assert probe.wilson(0, 10)[0] == 0.0


def test_derive_uses_measured_mean_and_tokens():
    s = probe.summarise(_rows())
    d = probe.derive(s, turns=460, turns_per_seat=79, seats=6)
    assert d["expected_timeouts_per_table"] == 46.0      # 460 * 0.1
    lo, hi = d["timeout_ci_per_table"]
    assert lo < 46.0 < hi
    assert d["sequential_seconds_per_table"] == 6670     # 460 * 14.5
    assert d["ninety_second_worst_case_hours"] == 11.5   # 460 * 90 / 3600
    assert d["usd_per_turn"] == 0.00019                  # (600*0.15 + 200*0.5) / 1e6
    assert d["usd_per_seat"] == 0.015
    assert d["usd_per_table"] == 0.0901
