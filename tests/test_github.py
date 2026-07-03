import http.server
import json
import threading
from urllib.parse import urlparse, parse_qs

import pytest

from citrend import github


class _Handler(http.server.BaseHTTPRequestHandler):
    received_path = None
    response_by_page = None

    def do_GET(self):
        type(self).received_path = self.path
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        page = int(qs.get("page", ["1"])[0])
        runs = type(self).response_by_page(page) if type(self).response_by_page else []
        body = json.dumps({"workflow_runs": runs}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass  # keep test output quiet


@pytest.fixture
def mock_server(monkeypatch):
    _Handler.received_path = None
    _Handler.response_by_page = None
    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("CITREND_GITHUB_API_BASE", f"http://127.0.0.1:{server.server_address[1]}")
    try:
        yield _Handler
    finally:
        server.shutdown()
        thread.join(timeout=2)


def test_fetch_workflow_runs_percent_encodes_owner_repo(mock_server):
    mock_server.response_by_page = lambda page: []
    github.fetch_workflow_runs("octocat", "Hello-World#qux", limit=5)
    assert mock_server.received_path is not None
    # The literal "#" must be percent-encoded (%23) in the path actually
    # sent — urllib would otherwise treat everything after it as a URL
    # fragment and silently drop it client-side, hitting the wrong endpoint.
    assert "Hello-World%23qux" in mock_server.received_path
    assert "/actions/runs" in mock_server.received_path


def test_fetch_workflow_runs_paginates_and_truncates_to_limit(mock_server):
    def by_page(page):
        return [{"id": page * 1000 + i} for i in range(100)] if page <= 2 else []
    mock_server.response_by_page = by_page

    result = github.fetch_workflow_runs("a", "b", limit=150)
    assert len(result) == 150


def test_fetch_workflow_runs_tolerates_non_dict_top_level_response(mock_server, monkeypatch):
    # If a proxy/CDN in front of GitHub ever returns a bare JSON array or
    # scalar instead of an object, this must degrade to "no runs" rather
    # than crash with AttributeError on `.get`.
    class ArrayHandler(_Handler):
        def do_GET(self):
            body = b"[]"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

    server = http.server.HTTPServer(("127.0.0.1", 0), ArrayHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("CITREND_GITHUB_API_BASE", f"http://127.0.0.1:{server.server_address[1]}")
    try:
        result = github.fetch_workflow_runs("a", "b", limit=5)
        assert result == []
    finally:
        server.shutdown()
        thread.join(timeout=2)


def test_request_raises_clean_runtimeerror_on_malformed_200_body(mock_server, monkeypatch):
    class BadJsonHandler(_Handler):
        def do_GET(self):
            body = b"<html>not json</html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body)

    server = http.server.HTTPServer(("127.0.0.1", 0), BadJsonHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("CITREND_GITHUB_API_BASE", f"http://127.0.0.1:{server.server_address[1]}")
    try:
        with pytest.raises(RuntimeError, match="unparseable response"):
            github.fetch_workflow_runs("a", "b", limit=5)
    finally:
        server.shutdown()
        thread.join(timeout=2)
