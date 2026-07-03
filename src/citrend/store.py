"""citrend persistence.

Unlike a hand-authored file, this is a *cache* of data GitHub already stores
authoritatively — so it lives under the user's home directory (like
deadcron's ``~/.deadcron``), not committed to the repo it's tracking. Default
base: ``~/.citrend``, override with ``$CITREND_HOME``.

One JSON-Lines file per repo, namespaced ``<owner>__<repo>/runs.jsonl``, so
tracking several repos doesn't mix their history.
"""

import hashlib
import json
import os
import re
from pathlib import Path

_UNSAFE_SEGMENT_RE = re.compile(r"[^a-zA-Z0-9_-]")


def base_dir() -> Path:
    return Path(os.environ.get("CITREND_HOME") or (Path.home() / ".citrend"))


def _sanitize_segment(s) -> str:
    """Dots are excluded (not just slashes) because otherwise sanitizing
    "a/../b" to "a_.._b" would still contain a ".." traversal segment; the
    on-disk cache dir name doesn't need to preserve a repo's real dots.

    A short SHA-256 hash of the *original* (unsanitized) string is appended
    so two distinct valid names that happen to sanitize to the same
    characters — e.g. GitHub repos "foo.bar" and "foo_bar" both collapsing
    to "foo_bar" — don't collide and silently merge their run histories.
    Both languages hash the same UTF-8 bytes the same way, so this also
    guarantees Node and Python resolve to the identical cache directory for
    the same owner/repo."""
    raw = str(s)
    clean = _UNSAFE_SEGMENT_RE.sub("_", raw)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    return f"{clean}-{digest}"


def _reject_non_standard_constants(name):
    raise ValueError(f"non-standard JSON constant: {name}")


def repo_dir(owner, repo, base=None) -> Path:
    return Path(base or base_dir()) / f"{_sanitize_segment(owner)}__{_sanitize_segment(repo)}"


def runs_path(owner, repo, base=None) -> Path:
    return repo_dir(owner, repo, base) / "runs.jsonl"


def load_runs(owner, repo, base=None) -> list:
    """Load all run records for a repo. Corrupt/blank lines — including
    lines that are syntactically valid JSON but not an object — are skipped
    rather than failing the whole load."""
    p = runs_path(owner, repo, base)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").split("\n"):
        t = line.strip()
        if not t:
            continue
        try:
            # parse_constant rejects Infinity/-Infinity/NaN, which Python's
            # json module otherwise accepts as a non-standard extension that
            # Node's JSON.parse does not — without this, the two builds could
            # disagree on which lines in the *same* cache file are valid.
            parsed = json.loads(t, parse_constant=_reject_non_standard_constants)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            out.append(parsed)
    return out


def append_new_runs(owner, repo, new_runs, base=None) -> int:
    """Append only the runs whose id isn't already recorded — ``sync`` can be
    run repeatedly (e.g. on a schedule) without duplicating history. Returns
    how many were actually new and got appended."""
    existing_ids = {r.get("id") for r in load_runs(owner, repo, base)}
    to_add = [r for r in new_runs if r.get("id") not in existing_ids]
    if not to_add:
        return 0
    d = repo_dir(owner, repo, base)
    d.mkdir(parents=True, exist_ok=True)
    with open(runs_path(owner, repo, base), "a", encoding="utf-8") as f:
        for r in to_add:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(to_add)
