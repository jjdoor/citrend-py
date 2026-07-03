import os

from citrend import store


def test_load_runs_missing_file_returns_empty(tmp_path):
    assert store.load_runs("acme", "widgets", str(tmp_path)) == []


def test_append_and_load_round_trip_preserves_order(tmp_path):
    store.append_new_runs("acme", "widgets", [{"id": 1}, {"id": 2}], str(tmp_path))
    assert [r["id"] for r in store.load_runs("acme", "widgets", str(tmp_path))] == [1, 2]


def test_append_new_runs_dedupes_by_id(tmp_path):
    store.append_new_runs("acme", "widgets", [{"id": 1}, {"id": 2}], str(tmp_path))
    added = store.append_new_runs("acme", "widgets", [{"id": 2}, {"id": 3}], str(tmp_path))
    assert added == 1
    assert [r["id"] for r in store.load_runs("acme", "widgets", str(tmp_path))] == [1, 2, 3]


def test_load_runs_skips_corrupt_and_non_object_lines(tmp_path):
    p = store.runs_path("acme", "widgets", str(tmp_path))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"id":1}\n\nnot json\nnull\n42\n{"id":2}\n', encoding="utf-8")
    assert [r["id"] for r in store.load_runs("acme", "widgets", str(tmp_path))] == [1, 2]


def test_repo_dir_namespaces_repos_and_sanitizes_traversal(tmp_path):
    assert store.repo_dir("acme", "widgets", str(tmp_path)) != store.repo_dir("acme", "gadgets", str(tmp_path))
    assert ".." not in str(store.repo_dir("a/../b", "c", str(tmp_path)))


def test_repo_dir_does_not_collide_for_distinct_names_that_sanitize_the_same(tmp_path):
    # "foo.bar" and "foo_bar" are both valid GitHub repo names and both
    # sanitize their dots/underscores to the same "foo_bar" — the hash suffix
    # must keep them apart so their run histories never get merged.
    assert store.repo_dir("acme", "foo.bar", str(tmp_path)) != store.repo_dir("acme", "foo_bar", str(tmp_path))


def test_load_runs_rejects_non_standard_json_constants_matching_node(tmp_path):
    # Python's json.loads accepts Infinity/-Infinity/NaN as a non-standard
    # extension that Node's JSON.parse rejects outright — without
    # parse_constant guarding against it, the two builds would disagree on
    # which lines in the *same* cache file are valid.
    p = store.runs_path("acme", "widgets", str(tmp_path))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"id":1}\n{"id":2,"durationMs":Infinity}\n{"id":3}\n', encoding="utf-8")
    assert [r["id"] for r in store.load_runs("acme", "widgets", str(tmp_path))] == [1, 3]


def test_base_dir_honors_env_override(monkeypatch):
    monkeypatch.setenv("CITREND_HOME", "/tmp/custom-citrend")
    assert str(store.base_dir()) == "/tmp/custom-citrend"
