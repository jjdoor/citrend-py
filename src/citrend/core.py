"""citrend core — pure CI run aggregation logic. No fs, no clock, no network.

Timestamps and durations are epoch **milliseconds** to match the Node
implementation byte-for-byte (both read/write the same
``~/.citrend/<owner>__<repo>/runs.jsonl``).

A "run" record (as stored/consumed here) has the shape::

    {id, name, event, branch, conclusion, startedAtMs, durationMs}

``conclusion`` is GitHub's vocabulary: ``success`` | ``failure`` |
``cancelled`` | ``skipped`` | ``timed_out`` | ``action_required`` |
``neutral`` | ``stale`` | ``startup_failure`` | ``None`` (still in progress).
"""

import math
import re
import time
from datetime import datetime, timezone

UNITS = {"s": 1000, "m": 60_000, "h": 3_600_000, "d": 86_400_000, "w": 604_800_000}

_DURATION_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(s|m|h|d|w)?$")

# Generous upper bound for a parsed duration (100 years) — guards against an
# absurd/malformed --since value overflowing, where JS and Python diverge
# (Math.round(Infinity) === Infinity silently, but Python's round(inf) raises
# OverflowError). Checked on the raw pre-rounding value so a value that
# already overflowed to inf is rejected before round() is ever called on it.
MAX_DURATION_MS = 100 * 365 * UNITS["d"]


def now_ms() -> int:
    """Current epoch time in milliseconds (matches JS ``Date.now()``)."""
    return int(time.time() * 1000)


def parse_duration(value) -> int:
    """Parse a human duration like "30s", "5m", "2h", "1d", "1w" into ms.
    A bare int/float means seconds. Raises ``ValueError`` on anything
    unrecognized or absurdly large (> ~100 years)."""
    if isinstance(value, bool):
        raise ValueError(f"invalid duration: {value!r}")
    if isinstance(value, (int, float)):
        if value < 0:
            raise ValueError(f"invalid duration: {value!r}")
        ms = value * 1000
        if ms > MAX_DURATION_MS:
            raise ValueError(f"invalid duration: {value!r} (too large, max ~100 years)")
        return round(ms)
    m = _DURATION_RE.match(str(value).strip().lower())
    if not m:
        raise ValueError(f'invalid duration: "{value}" (use e.g. 30s, 5m, 2h, 1d, 1w)')
    num = float(m.group(1))
    unit = m.group(2) or "s"
    ms = num * UNITS[unit]
    if ms > MAX_DURATION_MS:
        raise ValueError(f'invalid duration: "{value}" (too large, max ~100 years)')
    return round(ms)


def format_duration(ms) -> str:
    """Format a millisecond span into a compact, two-unit-max human string.
    Any genuinely positive duration renders as at least "1s" — a sub-second
    value rounds up rather than disappearing as a misleading "0s"."""
    if not isinstance(ms, (int, float)) or not math.isfinite(ms) or ms <= 0:
        return "0s"
    order = [("w", UNITS["w"]), ("d", UNITS["d"]), ("h", UNITS["h"]),
              ("m", UNITS["m"]), ("s", UNITS["s"])]
    parts = []
    rem = round(ms)
    for label, size in order:
        if rem >= size:
            n = rem // size
            rem -= n * size
            parts.append(f"{n}{label}")
            if len(parts) == 2:
                break
        elif parts:
            break
    return " ".join(parts) if parts else "1s"


def is_settled(run: dict) -> bool:
    """A run is "settled" once GitHub has recorded a conclusion — excludes
    still-in-progress runs (``conclusion is None``) from rate/trend math so
    an in-flight run doesn't get counted as a failure or skew the
    denominator."""
    return run.get("conclusion") is not None


def is_wasted(run: dict) -> bool:
    """A settled run counts as "wasted" compute if it didn't succeed and
    wasn't skipped (a skipped run never actually executed, so it didn't burn
    compute). Everything else settled-but-not-success/skipped — failure,
    cancelled, timed_out, action_required, stale, startup_failure, or any
    future conclusion value GitHub adds — counts as wasted, so an
    unrecognized value fails toward "visible" rather than silently
    ignored."""
    c = run.get("conclusion")
    return is_settled(run) and c != "success" and c != "skipped"


def compute_stats(runs: list) -> dict:
    """Aggregate stats over a set of runs."""
    settled = in_progress = success = wasted = skipped = 0
    total_duration_ms = wasted_duration_ms = 0
    for r in runs:
        dur = r.get("durationMs")
        dur = dur if isinstance(dur, (int, float)) and dur > 0 else 0
        total_duration_ms += dur
        if not is_settled(r):
            in_progress += 1
            continue
        settled += 1
        c = r.get("conclusion")
        if c == "success":
            success += 1
        elif c == "skipped":
            skipped += 1
        else:
            wasted += 1
            wasted_duration_ms += dur
    rate_denom = settled - skipped
    return {
        "total": len(runs),
        "settled": settled,
        "inProgress": in_progress,
        "success": success,
        "wasted": wasted,
        "skipped": skipped,
        # Rounded to 4 decimal places — not for precision (nobody needs a
        # seven-nines rate; the human display already rounds to 1 decimal
        # percent, i.e. 3 decimal places of fraction). This keeps any nonzero
        # result at or above 1e-4, which matters because Python's float repr
        # switches to scientific notation below 1e-4 while JS's doesn't until
        # 1e-6 — 4 decimals is the tighter of the two thresholds, so
        # satisfying it satisfies both languages' --json output.
        "successRate": round(success / rate_denom, 4) if rate_denom > 0 else None,
        "wastedRate": round(wasted / rate_denom, 4) if rate_denom > 0 else None,
        "totalDurationMs": total_duration_ms,
        "wastedDurationMs": wasted_duration_ms,
    }


def bucket_runs(runs: list, now_ms: int, bucket_ms: int, count: int) -> list:
    """Bucket runs into fixed-size, contiguous time windows ending at
    ``now_ms``, for a trend view (most recent bucket last). Buckets with
    zero runs still appear (with null rates) so a gap in activity is
    visible, not silently skipped."""
    buckets = []
    for i in range(count - 1, -1, -1):
        end = now_ms - i * bucket_ms
        start = end - bucket_ms
        in_bucket = [r for r in runs if start <= r.get("startedAtMs", 0) < end]
        buckets.append({"start": start, "end": end, "stats": compute_stats(in_bucket)})
    return buckets


# GitHub API timestamps are always strict ISO 8601 UTC with a "Z" suffix,
# e.g. "2026-07-01T10:00:00Z" — unlike user-typed dates elsewhere in this
# product line, there's no ambiguity to accommodate, so both languages parse
# with the same narrow regex rather than trusting fromisoformat/Date.parse's
# built-in (and mutually divergent) leniency.
_GH_TIMESTAMP_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})Z$")


def _parse_github_timestamp_ms(value):
    """Parse a GitHub API timestamp to epoch ms, or None if missing/malformed."""
    if not value:
        return None
    m = _GH_TIMESTAMP_RE.match(value)
    if not m:
        return None
    y, mo, d, h, mi, s = (int(x) for x in m.groups())
    return int(datetime(y, mo, d, h, mi, s, tzinfo=timezone.utc).timestamp() * 1000)


def normalize_run(raw: dict) -> dict:
    """Normalize a raw GitHub Actions "workflow run" API object into the
    record shape this module works with. Pure — takes already-parsed JSON,
    no network. Falls back to ``created_at`` when ``run_started_at`` is
    absent (GitHub omits it for very old runs)."""
    # Explicit None-check, not `or` — a run_started_at that parses to epoch 0
    # is falsy but not missing, and `or` would wrongly fall through to
    # created_at for it (Node's `??` doesn't have this problem, so both must
    # use the equivalent-to-`??` check here to stay in sync).
    started_at_ms = _parse_github_timestamp_ms(raw.get("run_started_at"))
    if started_at_ms is None:
        started_at_ms = _parse_github_timestamp_ms(raw.get("created_at"))
    updated_at_ms = _parse_github_timestamp_ms(raw.get("updated_at"))
    if started_at_ms is not None and updated_at_ms is not None:
        duration_ms = max(0, updated_at_ms - started_at_ms)
    else:
        duration_ms = 0

    name_or_workflow_id = raw.get("name") or raw.get("workflow_id")
    return {
        "id": raw.get("id"),
        "name": str(name_or_workflow_id) if name_or_workflow_id is not None else "unknown",
        "event": raw.get("event") or "unknown",
        "branch": raw.get("head_branch") or "unknown",
        "conclusion": raw.get("conclusion"),
        "startedAtMs": started_at_ms if started_at_ms is not None else 0,
        "durationMs": duration_ms,
    }
