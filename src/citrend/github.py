"""citrend's only network-touching module — talks to the GitHub REST API to
pull Actions workflow run history. Kept separate from core.py (which is
pure) the same way deadcron separates alert.py (side effects) from core.py
(pure scheduling math).
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request

_DEFAULT_API_BASE = "https://api.github.com"


def api_base():
    """Overridable so GitHub Enterprise Server users can point at their own
    API host, and so tests can point at a local mock server instead of the
    real network."""
    return os.environ.get("CITREND_GITHUB_API_BASE") or _DEFAULT_API_BASE


def _reject_non_standard_constants(name):
    raise ValueError(f"non-standard JSON constant: {name}")


def _parse_json_body(body, status):
    try:
        return json.loads(body, parse_constant=_reject_non_standard_constants) if body else {}
    except ValueError:
        raise RuntimeError(f"GitHub API returned unparseable response (status {status})") from None


def _request(path, token=None):
    headers = {
        "User-Agent": "citrend-cli",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(api_base() + path, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            status = resp.status
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        status = e.code
        body = e.read().decode("utf-8", errors="replace")
    except urllib.error.URLError as e:
        if isinstance(e.reason, TimeoutError) or "timed out" in str(e.reason).lower():
            raise RuntimeError("GitHub API request timed out") from None
        raise RuntimeError(f"network error talking to GitHub API: {e.reason}") from None

    # JSON parsing is unified across the success and error paths (unlike an
    # earlier version of this function) so a malformed 200-OK body — a proxy
    # or CDN edge glitch, not just a GitHub error response — gets the same
    # clean RuntimeError instead of an uncaught json.JSONDecodeError.
    parsed = _parse_json_body(body, status)
    message = parsed.get("message", "") if isinstance(parsed, dict) else ""

    if status == 403 and "rate limit" in message.lower():
        raise RuntimeError(
            "GitHub API rate limit exceeded. Pass --token <github token> "
            "(or set $GITHUB_TOKEN) for a much higher limit."
        )
    if status == 404:
        raise RuntimeError(
            "repository or workflow not found (404) — check --repo owner/name "
            "and that it is spelled correctly and accessible with your token"
        )
    if status < 200 or status >= 300:
        raise RuntimeError(f"GitHub API error {status}: {message or body[:200]}")
    return parsed


def fetch_workflow_runs(owner, repo, token=None, workflow=None, branch=None, limit=200):
    """Fetch recent Actions workflow runs for a repo, newest first,
    paginating until ``limit`` runs are collected or GitHub runs out of
    pages. Returns a list of raw GitHub ``workflow_runs[]`` elements."""
    # Percent-encode every user-supplied path segment — an unescaped "#" in
    # owner/repo would otherwise be interpreted as a URL fragment and get
    # silently dropped from the request path (hitting the wrong endpoint,
    # e.g. repo metadata instead of workflow runs, without ever erroring).
    owner_enc = urllib.parse.quote(str(owner), safe="")
    repo_enc = urllib.parse.quote(str(repo), safe="")
    if workflow:
        base = f"/repos/{owner_enc}/{repo_enc}/actions/workflows/{urllib.parse.quote(str(workflow), safe='')}/runs"
    else:
        base = f"/repos/{owner_enc}/{repo_enc}/actions/runs"

    per_page = 100
    runs = []
    page = 1
    while True:
        params = {"per_page": str(per_page), "page": str(page)}
        if branch:
            params["branch"] = branch
        data = _request(f"{base}?{urllib.parse.urlencode(params)}", token)
        batch = data.get("workflow_runs") if isinstance(data, dict) else None
        batch = batch if isinstance(batch, list) else []
        runs.extend(batch)
        if len(batch) < per_page or len(runs) >= limit:
            break
        page += 1
    return runs[:limit]
