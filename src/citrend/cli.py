"""citrend command-line interface."""

import json
import math
import os
import re
import sys
from datetime import datetime, timezone

from . import core, github, store

VERSION = "0.1.0"

_POSITIVE_INT_RE = re.compile(r"^\d+$")


def _parse_positive_int(raw):
    """Strict positive-integer parse — deliberately not bare `int()` with a
    try/except around arbitrary garbage, so `--limit`/`--weeks` gets the
    exact same accept/reject verdict as the Node build regardless of which
    one runs it."""
    if raw is None or not _POSITIVE_INT_RE.match(raw):
        return None
    n = int(raw)
    return n if n > 0 else None

# ---- tiny color helpers (no dep) ----
_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _c(code, s):
    return f"\x1b[{code}m{s}\x1b[0m" if _COLOR else s


def red(s): return _c("31", s)
def green(s): return _c("32", s)
def yellow(s): return _c("33", s)
def dim(s): return _c("2", s)
def bold(s): return _c("1", s)


HELP = f"""{bold('citrend')} — track your CI pipeline's success rate and wasted compute over time. Local, no server.

{bold('Pull history')}
  citrend sync --repo <owner/name> [--workflow <file-or-id>] [--branch <b>] [--token <t>] [--limit N]

{bold('Report')}
  citrend report --repo <owner/name> [--since <dur>] [--weeks N] [--json]

{bold('Options')}
  --token <t>       GitHub token (else $GITHUB_TOKEN / $GH_TOKEN, else unauthenticated: 60 req/hr)
  --limit N         sync: max runs to pull per run (default 200)
  --since <dur>     report: only include runs started within this window, e.g. 30d
  --weeks N         report: how many weekly trend buckets to show (default 8)
  --dir <path>      override state location (default ~/.citrend)

{bold('Exit')}  0 ok   2 usage or network error
"""


def fail(msg):
    sys.stderr.write(red(f"citrend: {msg}\n"))
    sys.exit(2)


def _normalize_json_numbers(obj):
    """Recursively render whole-number floats as int before JSON-encoding,
    so Python's json module doesn't emit a trailing ``.0`` where Node's
    JSON.stringify wouldn't (e.g. successRate 1.0 vs 1 on a 100% success
    repo) — the two builds must produce byte-identical --json output."""
    if isinstance(obj, float):
        return int(obj) if obj.is_integer() else obj
    if isinstance(obj, dict):
        return {k: _normalize_json_numbers(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_normalize_json_numbers(v) for v in obj]
    return obj


def flag(args, name):
    """Value after --name, or None. Won't return a token that itself looks
    like a flag."""
    if name in args:
        i = args.index(name)
        if i + 1 < len(args):
            v = args[i + 1]
            if not v.startswith("--"):
                return v
    return None


def has(args, name):
    return name in args


def parse_repo(spec):
    """Requires exactly one slash — "owner/repo/extra" is rejected rather
    than silently keeping everything after the first slash as the repo name,
    so a fat-fingered extra segment (or a pasted URL fragment like
    "owner/repo/actions") fails loudly instead of quietly running against
    a different repo than the Node build would resolve to."""
    if not spec:
        return None
    parts = spec.split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None
    return parts[0], parts[1]


def resolve_token(args):
    return flag(args, "--token") or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or None


def cmd_sync(args):
    parsed = parse_repo(flag(args, "--repo"))
    if not parsed:
        fail("needs --repo <owner/name>")
    owner, repo = parsed

    limit = 200
    if has(args, "--limit"):
        limit = _parse_positive_int(flag(args, "--limit"))
        if limit is None:
            fail("--limit must be a positive integer")

    workflow = flag(args, "--workflow")
    branch = flag(args, "--branch")
    dir_ = flag(args, "--dir")
    token = resolve_token(args)

    sys.stdout.write(dim(f"fetching runs for {owner}/{repo}" + (f" (workflow: {workflow})" if workflow else "") + "...\n"))
    try:
        raw = github.fetch_workflow_runs(owner, repo, token=token, workflow=workflow, branch=branch, limit=limit)
    except RuntimeError as e:
        fail(str(e))
        return

    normalized = [core.normalize_run(r) for r in raw]
    added = store.append_new_runs(owner, repo, normalized, dir_)
    sys.stdout.write(green(f"✓ pulled {len(normalized)} run(s), {added} new — saved to {store.runs_path(owner, repo, dir_)}\n"))


def _round_half_up(x):
    """Round-half-away-from-zero, matching JS's Math.round — Python's
    builtin round() uses banker's rounding, which disagrees on exact .5
    boundaries."""
    return math.floor(x + 0.5)


def _fmt_pct(rate):
    """Render a 0..1 rate as a percentage with at most one decimal place —
    e.g. "87.4%" or "100%", never "100.0%". Mirrors JS's
    `Math.round(rate*1000)/10` + template-literal coercion: dividing an
    integer numerator by 10 in JS never prints a trailing ".0" for a whole
    result, but Python's `/` always returns a float, which f-strings *do*
    print with a trailing ".0" — so the whole/fractional cases are handled
    separately here to match."""
    if rate is None:
        return "n/a"
    numerator = _round_half_up(rate * 1000)
    if numerator % 10 == 0:
        return f"{numerator // 10}%"
    return f"{numerator / 10}%"


def _print_report(owner, repo, stats, buckets):
    sys.stdout.write(f"{bold(f'{owner}/{repo}')} — {stats['total']} run(s) ({stats['inProgress']} in progress)\n\n")
    rate = stats["successRate"]
    rate_color = dim if rate is None else (green if rate >= 0.9 else (yellow if rate >= 0.7 else red))
    sys.stdout.write(f"  success rate:    {rate_color(_fmt_pct(rate))}  ({stats['success']}/{stats['settled'] - stats['skipped']} settled, {stats['skipped']} skipped)\n")
    sys.stdout.write(f"  wasted runs:     {stats['wasted']} ({_fmt_pct(stats['wastedRate'])})\n")
    sys.stdout.write(f"  total compute:   {core.format_duration(stats['totalDurationMs'])}\n")
    sys.stdout.write(f"  wasted compute:  {red(core.format_duration(stats['wastedDurationMs']))}\n")

    if buckets:
        sys.stdout.write(f"\n  {bold('weekly trend')} (oldest → newest):\n")
        for b in buckets:
            label = datetime.fromtimestamp(b["start"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
            bstats = b["stats"]
            if bstats["settled"] == 0:
                bar = dim("no runs")
            else:
                bar = f"{_fmt_pct(bstats['successRate'])} success, {bstats['wasted']} wasted ({core.format_duration(bstats['wastedDurationMs'])})"
            sys.stdout.write(f"    {label}  {bar}\n")


def cmd_report(args):
    parsed = parse_repo(flag(args, "--repo"))
    if not parsed:
        fail("needs --repo <owner/name>")
    owner, repo = parsed
    dir_ = flag(args, "--dir")
    as_json = has(args, "--json")

    since_ms = None
    since_raw = flag(args, "--since")
    if since_raw is not None:
        try:
            since_ms = core.now_ms() - core.parse_duration(since_raw)
        except ValueError as e:
            fail(str(e))

    weeks = 8
    if has(args, "--weeks"):
        weeks = _parse_positive_int(flag(args, "--weeks"))
        if weeks is None:
            fail("--weeks must be a positive integer")

    runs = store.load_runs(owner, repo, dir_)
    if not runs:
        if as_json:
            sys.stdout.write(json.dumps({"owner": owner, "repo": repo, "total": 0}, indent=2, ensure_ascii=False) + "\n")
        else:
            sys.stdout.write(dim(f"no runs recorded yet for {owner}/{repo}. Pull some with: citrend sync --repo {owner}/{repo}\n"))
        return

    if since_ms is not None:
        runs = [r for r in runs if r.get("startedAtMs", 0) >= since_ms]

    stats = core.compute_stats(runs)
    buckets = core.bucket_runs(runs, core.now_ms(), core.UNITS["w"], weeks)

    if as_json:
        out = {
            "owner": owner,
            "repo": repo,
            "stats": stats,
            "weeklyTrend": [{"start": b["start"], "end": b["end"], "stats": b["stats"]} for b in buckets],
        }
        sys.stdout.write(json.dumps(_normalize_json_numbers(out), indent=2, ensure_ascii=False) + "\n")
    else:
        _print_report(owner, repo, stats, buckets)


def main():
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        sys.stdout.write(HELP)
        return 0
    if argv[0] in ("-v", "--version"):
        sys.stdout.write(VERSION + "\n")
        return 0

    command, rest = argv[0], argv[1:]
    try:
        if command == "sync":
            cmd_sync(rest)
        elif command == "report":
            cmd_report(rest)
        else:
            fail(f"unknown command: {command} (try --help)")
    except SystemExit:
        raise
    except Exception as e:
        fail(str(e))
    return 0


if __name__ == "__main__":
    sys.exit(main())
