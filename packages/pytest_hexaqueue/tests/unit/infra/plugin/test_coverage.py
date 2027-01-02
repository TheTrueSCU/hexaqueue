"""Unit tests for pytest_hexaqueue coverage path helpers."""

import base64
import contextlib
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_hexaqueue.domain.outcome import SliceOutcomeReport
from pytest_hexaqueue.infra.plugin.coverage import (
    _extract_marker_relative_path,
    _merge_duplicate_coverage_file_id,
    _normalize_cov_sources,
    _normalize_coverage_sqlite_paths,
    _remap_coverage_path,
    _resolve_git_context,
    _stage_workspace_collateral,
    _unpack_slice_coverage,
)


def _create_cov_db(db_path: Path, files: list[tuple[int, str]]) -> None:
    with contextlib.closing(sqlite3.connect(str(db_path))) as con:
        con.execute("CREATE TABLE file (id INTEGER PRIMARY KEY, path TEXT)")
        con.execute(
            "CREATE TABLE arc (file_id INTEGER, context_id INTEGER, fromno INTEGER, tono INTEGER)"
        )
        con.execute(
            "CREATE TABLE line_bits (file_id INTEGER, context_id INTEGER, numbits BLOB)"
        )
        con.execute("CREATE TABLE tracer (file_id INTEGER, tracer TEXT)")
        for fid, fpath in files:
            con.execute("INSERT INTO file (id, path) VALUES (?, ?)", (fid, fpath))
            con.execute(
                "INSERT INTO arc (file_id, context_id, fromno, tono) VALUES (?, 1, 1, 2)",
                (fid,),
            )
            con.execute(
                "INSERT INTO line_bits (file_id, context_id, numbits) VALUES (?, 1, X'01')",
                (fid,),
            )
            con.execute("INSERT INTO tracer (file_id, tracer) VALUES (?, 'py')", (fid,))
        con.commit()


def test_normalize_cov_sources_smoke(tmp_path: Path) -> None:
    """Verify _normalize_cov_sources normalizes relative and workspace-internal absolute paths."""
    rel = _normalize_cov_sources(["src/pkg"], root=tmp_path)
    assert rel == ["src/pkg"]

    abs_pkg = tmp_path / "src" / "pkg"
    abs_result = _normalize_cov_sources([str(tmp_path), str(abs_pkg)], root=tmp_path)
    assert abs_result == [".", "src/pkg"]


def test_extract_marker_relative_path() -> None:
    """Verify standard Hexaqueue remote and container marker paths are extracted."""
    runs = _extract_marker_relative_path("/tmp/hexaqueue/runs/abc123/src/mod.py")
    ws = _extract_marker_relative_path("/opt/workspace/src/mod.py")
    none_val = _extract_marker_relative_path("/unrelated/path/mod.py")
    assert runs == "src/mod.py"
    assert ws == "src/mod.py"
    assert none_val is None


def test_remap_coverage_path_variants(tmp_path: Path) -> None:
    """Verify local, remote_root, marker, suffix-match, and fallback remapping."""
    target = tmp_path / "pkg" / "mod.py"
    target.parent.mkdir(parents=True)
    target.write_text("# mod")

    already_local = _remap_coverage_path(str(target), tmp_path)
    via_remote = _remap_coverage_path(
        "/remote/ws/pkg/mod.py", tmp_path, remote_root="/remote/ws"
    )
    via_marker = _remap_coverage_path("/tmp/hexaqueue/runs/job1/pkg/mod.py", tmp_path)
    via_suffix = _remap_coverage_path("/other/dir/pkg/mod.py", tmp_path)
    unchanged = _remap_coverage_path("/nowhere/missing.py", tmp_path)

    assert already_local == str(target)
    assert via_remote == str(target)
    assert via_marker == str(target)
    assert via_suffix == str(target)
    assert unchanged == "/nowhere/missing.py"


def test_merge_duplicate_and_normalize_sqlite_paths(tmp_path: Path) -> None:
    """Verify SQLite coverage DB path normalization merges duplicate file IDs."""
    db_path = tmp_path / ".coverage.test"
    local_mod = str(tmp_path / "pkg" / "mod.py")
    _create_cov_db(
        db_path,
        [
            (1, local_mod),
            (2, "/tmp/hexaqueue/runs/r1/pkg/mod.py"),
            (3, "/tmp/hexaqueue/runs/r1/pkg/other.py"),
        ],
    )

    _normalize_coverage_sqlite_paths(db_path, local_root=tmp_path)
    with contextlib.closing(sqlite3.connect(str(db_path))) as con:
        paths = sorted(str(row[0]) for row in con.execute("SELECT path FROM file"))
        tracer_count = con.execute("SELECT COUNT(*) FROM tracer").fetchone()[0]

    assert paths == [local_mod, str(tmp_path / "pkg" / "other.py")]
    assert tracer_count == 2


def test_normalize_coverage_sqlite_paths_handles_missing_and_corrupt(
    tmp_path: Path,
) -> None:
    """Verify missing or corrupt SQLite files are silently ignored."""
    missing = tmp_path / "does_not_exist"
    _normalize_coverage_sqlite_paths(missing, local_root=tmp_path)

    corrupt = tmp_path / ".coverage.corrupt"
    corrupt.write_bytes(b"not sqlite")
    _normalize_coverage_sqlite_paths(corrupt, local_root=tmp_path)

    empty_db = tmp_path / ".coverage.empty"
    with contextlib.closing(sqlite3.connect(str(empty_db))) as con:
        con.execute("CREATE TABLE file (id INTEGER PRIMARY KEY, path TEXT)")
        con.commit()
    _normalize_coverage_sqlite_paths(empty_db, local_root=tmp_path)
    assert corrupt.exists()


def test_merge_duplicate_coverage_file_id_direct(tmp_path: Path) -> None:
    """Verify direct duplicate file row merge removes the source row."""
    db_path = tmp_path / ".coverage.merge"
    _create_cov_db(db_path, [(1, "a.py"), (2, "b.py")])
    with contextlib.closing(sqlite3.connect(str(db_path))) as con:
        _merge_duplicate_coverage_file_id(con, 2, 1)
        con.commit()
        ids = [row[0] for row in con.execute("SELECT id FROM file")]
    assert ids == [1]


def test_unpack_slice_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify remote coverage SQLite payloads are materialized and normalized."""
    monkeypatch.chdir(tmp_path)
    src_db = tmp_path / "src.cov"
    _create_cov_db(src_db, [(1, "/tmp/hexaqueue/runs/s1/mod.py")])
    b64 = base64.b64encode(src_db.read_bytes()).decode("ascii")
    rep = SliceOutcomeReport(
        slice_id="s1",
        slice_index=0,
        provider="REMOTE",
        coverage_data={"sqlite_b64": b64, "workspace_root": "/tmp/hexaqueue/runs/s1"},
    )
    _unpack_slice_coverage([rep])
    out_path = tmp_path / ".coverage.hq.s1"
    assert out_path.is_file()


def test_resolve_git_context_env_and_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify git context prefers env vars and falls back to git subprocesses."""
    monkeypatch.setenv("GITHUB_SHA", "deadbeef")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    env_ctx = _resolve_git_context()
    assert env_ctx == ("deadbeef", "refs/heads/main")

    monkeypatch.delenv("GITHUB_SHA", raising=False)
    monkeypatch.delenv("GITHUB_REF", raising=False)
    fake_proc = SimpleNamespace(returncode=0, stdout="abc123\n")
    monkeypatch.setattr(
        "pytest_hexaqueue.infra.plugin.coverage.subprocess.run",
        lambda *_a, **_kw: fake_proc,
    )
    sub_ctx = _resolve_git_context()
    assert sub_ctx == ("abc123", "abc123")


@pytest.mark.asyncio
async def test_stage_workspace_collateral_success_and_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify workspace collateral staging returns hash on success and None on failure."""
    client = MagicMock()
    client.upload_collateral_bundle = AsyncMock(return_value="sha256:cas")
    archiver = MagicMock()
    archiver.archive_workspace.return_value = (b"tarbytes", "sha256:abc")
    monkeypatch.setattr(
        "pytest_hexaqueue.adapters.archiver.create_workspace_archiver",
        lambda _cwd: archiver,
    )
    monkeypatch.setenv("GITHUB_REPOSITORY", "TheTrueSCU/hexaqueue")

    uploaded = await _stage_workspace_collateral(client)
    assert uploaded == "sha256:cas"
    client.upload_collateral_bundle.assert_awaited_once_with(
        b"tarbytes", "sha256:abc", filename="hexaqueue.tar.gz"
    )

    client.upload_collateral_bundle = AsyncMock(side_effect=RuntimeError("boom"))
    failed = await _stage_workspace_collateral(client)
    assert failed is None
