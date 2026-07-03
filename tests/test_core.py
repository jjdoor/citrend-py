from citrend import core

MIN = 60_000
HOUR = 3_600_000
DAY = 86_400_000
WEEK = 604_800_000


def test_parse_duration_handles_all_units_and_bare_numbers():
    assert core.parse_duration("30s") == 30_000
    assert core.parse_duration("5m") == 5 * MIN
    assert core.parse_duration("2h") == 2 * HOUR
    assert core.parse_duration("1d") == DAY
    assert core.parse_duration("1w") == WEEK
    assert core.parse_duration(90) == 90_000
    try:
        core.parse_duration("soon")
        assert False, "should have raised"
    except ValueError:
        pass


def test_parse_duration_rejects_absurdly_large_durations():
    import pytest
    with pytest.raises(ValueError, match="too large"):
        core.parse_duration("1" * 400 + "s")
    with pytest.raises(ValueError, match="too large"):
        core.parse_duration(1e400)  # overflows to inf as a Python float literal
    assert core.parse_duration("99w") == 99 * WEEK  # sanity: large-but-sane still works


def test_format_duration_is_compact_and_two_unit_max():
    assert core.format_duration(0) == "0s"
    assert core.format_duration(90_000) == "1m 30s"
    assert core.format_duration(DAY + 3 * HOUR) == "1d 3h"
    assert core.format_duration(-5) == "0s"


def test_format_duration_rounds_positive_sub_second_up_to_1s():
    assert core.format_duration(999) == "1s"
    assert core.format_duration(1) == "1s"
    assert core.format_duration(500) == "1s"
    assert core.format_duration(1000) == "1s"


def test_format_duration_handles_nan_and_infinity_gracefully():
    assert core.format_duration(float("nan")) == "0s"
    assert core.format_duration(float("inf")) == "0s"


def test_is_settled_null_conclusion_means_in_progress():
    assert core.is_settled({"conclusion": None}) is False
    assert core.is_settled({"conclusion": "success"}) is True
    assert core.is_settled({"conclusion": "failure"}) is True


def test_is_wasted_success_and_skipped_are_not_wasted():
    assert core.is_wasted({"conclusion": "success"}) is False
    assert core.is_wasted({"conclusion": "skipped"}) is False
    assert core.is_wasted({"conclusion": None}) is False
    assert core.is_wasted({"conclusion": "failure"}) is True
    assert core.is_wasted({"conclusion": "cancelled"}) is True
    assert core.is_wasted({"conclusion": "timed_out"}) is True
    assert core.is_wasted({"conclusion": "some_future_value_github_adds"}) is True


def test_compute_stats_basic_counts_and_rates():
    runs = [
        {"conclusion": "success", "durationMs": 1000},
        {"conclusion": "success", "durationMs": 2000},
        {"conclusion": "failure", "durationMs": 500},
        {"conclusion": "skipped", "durationMs": 0},
        {"conclusion": None, "durationMs": 0},
    ]
    s = core.compute_stats(runs)
    assert s["total"] == 5
    assert s["settled"] == 4
    assert s["inProgress"] == 1
    assert s["success"] == 2
    assert s["wasted"] == 1
    assert s["skipped"] == 1
    assert round(s["successRate"] * 1000) / 1000 == 0.667
    assert round(s["wastedRate"] * 1000) / 1000 == 0.333
    assert s["totalDurationMs"] == 3500
    assert s["wastedDurationMs"] == 500


def test_compute_stats_empty_input_gives_null_rates():
    s = core.compute_stats([])
    assert s["total"] == 0
    assert s["successRate"] is None
    assert s["wastedRate"] is None


def test_compute_stats_all_skipped_gives_null_rates():
    s = core.compute_stats([{"conclusion": "skipped", "durationMs": 0}])
    assert s["successRate"] is None
    assert s["wastedRate"] is None


def test_compute_stats_negative_or_non_finite_duration_treated_as_zero():
    s = core.compute_stats([
        {"conclusion": "success", "durationMs": -500},
        {"conclusion": "success", "durationMs": float("nan")},
    ])
    assert s["totalDurationMs"] == 0


def test_compute_stats_extremely_small_rate_rounds_down_to_exactly_zero():
    # 1 success out of 200,000 settled runs -> raw rate 5e-6, well below the
    # 4-decimal rounding floor (1e-4) -> rounds to 0, not a tiny fraction
    # whose scientific-notation formatting could diverge between languages.
    runs = [{"conclusion": "success", "durationMs": 0}]
    runs += [{"conclusion": "failure", "durationMs": 0}] * 199999
    s = core.compute_stats(runs)
    assert s["successRate"] == 0


def test_compute_stats_rate_at_1e_minus_4_floor_stays_decimal_not_scientific():
    # 1 success out of 10,000 settled runs -> exactly 0.0001 — the boundary
    # case: Python's float repr goes scientific below 1e-4, so a value AT
    # 1e-4 must render as "0.0001", not "1e-04".
    runs = [{"conclusion": "success", "durationMs": 0}]
    runs += [{"conclusion": "failure", "durationMs": 0}] * 9999
    s = core.compute_stats(runs)
    assert s["successRate"] == 0.0001
    assert "e" not in repr(s["successRate"])


def test_bucket_runs_groups_by_fixed_width_window_oldest_first():
    now = 10 * WEEK
    runs = [
        {"startedAtMs": now - WEEK - 100, "conclusion": "success", "durationMs": 100},
        {"startedAtMs": now - 100, "conclusion": "failure", "durationMs": 200},
    ]
    buckets = core.bucket_runs(runs, now, WEEK, 2)
    assert len(buckets) == 2
    assert buckets[0]["stats"]["total"] == 1
    assert buckets[0]["stats"]["success"] == 1
    assert buckets[1]["stats"]["total"] == 1
    assert buckets[1]["stats"]["wasted"] == 1


def test_bucket_runs_empty_buckets_still_appear():
    now = 10 * WEEK
    buckets = core.bucket_runs([], now, WEEK, 3)
    assert len(buckets) == 3
    for b in buckets:
        assert b["stats"]["total"] == 0


def test_normalize_run_computes_duration_from_started_to_updated():
    raw = {
        "id": 42,
        "name": "CI",
        "event": "push",
        "head_branch": "main",
        "conclusion": "success",
        "run_started_at": "2026-07-01T10:00:00Z",
        "updated_at": "2026-07-01T10:05:00Z",
    }
    r = core.normalize_run(raw)
    assert r["id"] == 42
    assert r["name"] == "CI"
    assert r["branch"] == "main"
    assert r["durationMs"] == 5 * MIN


def test_normalize_run_falls_back_to_created_at():
    raw = {
        "id": 1,
        "created_at": "2026-07-01T10:00:00Z",
        "updated_at": "2026-07-01T10:01:00Z",
        "conclusion": None,
    }
    r = core.normalize_run(raw)
    assert r["durationMs"] == MIN
    assert r["conclusion"] is None


def test_normalize_run_does_not_treat_epoch_zero_run_started_at_as_missing():
    # run_started_at parsing to epoch 0 is falsy but not "missing" — must not
    # fall through to created_at (an `or`-based fallback would get this wrong).
    raw = {
        "id": 1,
        "run_started_at": "1970-01-01T00:00:00Z",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "1970-01-01T00:00:10Z",
    }
    r = core.normalize_run(raw)
    assert r["startedAtMs"] == 0
    assert r["durationMs"] == 10_000


def test_normalize_run_name_falls_back_to_workflow_id_then_unknown():
    assert core.normalize_run({"id": 1, "workflow_id": 99, "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"})["name"] == "99"
    assert core.normalize_run({"id": 1, "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"})["name"] == "unknown"


def test_normalize_run_never_produces_negative_duration():
    raw = {"id": 1, "run_started_at": "2026-07-01T10:05:00Z", "updated_at": "2026-07-01T10:00:00Z", "conclusion": "success"}
    assert core.normalize_run(raw)["durationMs"] == 0


def test_units_exposes_week():
    assert core.UNITS["w"] == WEEK


def test_parse_github_timestamp_ms_accepts_exact_shape_rejects_others():
    from datetime import datetime, timezone
    expected = int(datetime(2026, 7, 1, 10, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    assert core._parse_github_timestamp_ms("2026-07-01T10:00:00Z") == expected
    assert core._parse_github_timestamp_ms(None) is None
    assert core._parse_github_timestamp_ms("") is None
    assert core._parse_github_timestamp_ms("2026-07-01T10:00:00.123Z") is None
    assert core._parse_github_timestamp_ms("2026-07-01T10:00:00+00:00") is None
    assert core._parse_github_timestamp_ms("not a timestamp") is None


def test_now_ms_returns_a_plausible_epoch_millisecond_value():
    t = core.now_ms()
    assert t > 1_700_000_000_000  # sometime after 2023
