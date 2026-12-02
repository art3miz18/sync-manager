import pytest

from sync_manager.engine import compare
from sync_manager.policy import Problem, project_parts

A, B, C = (value * 64 for value in "abc")


def manifest(files=None, folders=(), blocked=()):
    return {
        "files": {path: {"sha": value, "size": 1} for path, value in (files or {}).items()},
        "folders": list(folders),
        "blocked": list(blocked),
    }


@pytest.mark.parametrize(("left", "right", "base", "mode", "result", "choices"), [
    (A, A, None, "both", "equal", []),
    (A, B, None, "both", "conflict", ["push", "pull"]),
    (A, B, A, "both", "pull", []),
    (A, B, B, "both", "push", []),
    (A, B, C, "both", "conflict", ["push", "pull"]),
    (A, B, A, "push", "conflict", ["push"]),
    (A, B, B, "pull", "conflict", ["pull"]),
    (None, B, None, "both", "pull", []),
    (A, None, None, "both", "push", []),
    (A, None, None, "pull", "skip", []),
    (None, B, B, "both", "conflict", ["pull"]),
    (None, B, B, "push", "skip", []),
    (A, None, A, "both", "conflict", ["push"]),
])
def test_comparison(left, right, base, mode, result, choices):
    path = "docs/intro.txt"
    rows = compare(manifest({path: left} if left else None), manifest({path: right} if right else None),
                   {path: base} if base else {}, ["docs"], mode)
    assert [(row["path"], row["status"], row["choices"]) for row in rows] == [(path, result, choices)]


def test_ancestor_case_type_and_excluded_collisions():
    left = manifest({"docs/intro": A, "folder/a": A, "large": A, "straße/data": A, "other": A})
    peer = manifest({"folder": B}, ["Docs", "STRASSE"], ["large"])
    rows = compare(left, peer, {}, ["docs", "folder", "large", "straße"], "both")
    assert len(rows) == 5
    assert {row["status"] for row in rows} == {"blocked"}


@pytest.mark.parametrize("path", [
    "../outside", "/absolute", "inside/../outside", "C:/Windows", "bad\\path", "a//b",
    "folder/LPT¹.txt", "foo.", ".GIT/config", "x/.ENV.local", "models/model.gguf", "folder/private.key",
])
def test_unsafe_path_rejected(path):
    with pytest.raises(Problem):
        project_parts(path)
