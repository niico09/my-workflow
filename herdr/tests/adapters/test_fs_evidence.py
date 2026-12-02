"""FilesystemEvidence: copies (never moves) into one run's evidence folder."""

from __future__ import annotations

from pathlib import Path

import pytest

from herdr_kit.adapters.fs_evidence import FilesystemEvidence


def test_files_and_trees_are_copied_and_indexed(tmp_path: Path) -> None:
    source = tmp_path / "wt" / ".e2e" / "out"
    (source / "results" / "t1").mkdir(parents=True)
    (source / "results" / "t1" / "shot.png").write_bytes(b"png")
    test_file = tmp_path / "wt" / "tests" / "fav.e2e.ts"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("test()", encoding="utf-8")
    evidence = FilesystemEvidence(tmp_path / "run" / "evidence")

    assert evidence.copy_tree(str(source), "e2e/output") == "e2e/output"
    assert evidence.copy_file(str(test_file), "e2e/fav.e2e.ts") == "e2e/fav.e2e.ts"
    evidence.write_text("e2e/brief.md", "# brief")

    assert evidence.files() == ("e2e/brief.md", "e2e/fav.e2e.ts", "e2e/output/results/t1/shot.png")
    assert (source / "results" / "t1" / "shot.png").exists()  # copied, not moved
    assert test_file.exists()


def test_missing_sources_copy_nothing(tmp_path: Path) -> None:
    evidence = FilesystemEvidence(tmp_path / "evidence")

    assert evidence.copy_tree(str(tmp_path / "nope"), "x") is None
    assert evidence.copy_file(str(tmp_path / "nope.txt"), "y") is None
    assert evidence.files() == ()


def test_a_second_tree_copy_replaces_the_first(tmp_path: Path) -> None:
    source = tmp_path / "logs"
    source.mkdir()
    (source / "old.log").write_text("1", encoding="utf-8")
    evidence = FilesystemEvidence(tmp_path / "evidence")
    evidence.copy_tree(str(source), "stack/logs")
    (source / "old.log").unlink()
    (source / "new.log").write_text("2", encoding="utf-8")

    evidence.copy_tree(str(source), "stack/logs")

    assert evidence.files() == ("stack/logs/new.log",)


@pytest.mark.parametrize("name", ["../escape.txt", "/etc/passwd", ""])
def test_names_stay_inside_the_folder(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="relative paths"):
        FilesystemEvidence(tmp_path).path(name)


def test_rewrite_texts_rewrites_text_files_and_leaves_binaries_and_links(tmp_path: Path) -> None:
    evidence = FilesystemEvidence(tmp_path / "evidence")
    evidence.write_text("e2e/run.log", "token=SECRET-1\n")
    evidence.write_text("stack/logs/api.out", "SECRET-1 again")
    Path(evidence.path("e2e/output/shot.png")).write_bytes(b"\x89PNG SECRET-1")
    Path(evidence.path("e2e/output/video.webm")).write_bytes(b"SECRET-1")
    Path(evidence.path("e2e/output/blob.bin")).write_bytes(b"\x00SECRET-1")
    outside = tmp_path / "outside.txt"
    outside.write_text("SECRET-1", encoding="utf-8")
    Path(evidence.path("e2e/output/link.txt")).symlink_to(outside)

    evidence.rewrite_texts(lambda text: text.replace("SECRET-1", "***"))

    root = tmp_path / "evidence"
    assert (root / "e2e" / "run.log").read_text(encoding="utf-8") == "token=***\n"
    assert (root / "stack" / "logs" / "api.out").read_text(encoding="utf-8") == "*** again"
    assert (root / "e2e" / "output" / "shot.png").read_bytes() == b"\x89PNG SECRET-1"
    assert (root / "e2e" / "output" / "video.webm").read_bytes() == b"SECRET-1"
    assert (root / "e2e" / "output" / "blob.bin").read_bytes() == b"\x00SECRET-1"
    assert outside.read_text(encoding="utf-8") == "SECRET-1"


def test_rewrite_texts_keeps_undecodable_bytes(tmp_path: Path) -> None:
    evidence = FilesystemEvidence(tmp_path / "evidence")
    Path(evidence.path("app.log")).write_bytes(b"\xff\xfe latin SECRET-1 \xe9")

    evidence.rewrite_texts(lambda text: text.replace("SECRET-1", "***"))

    assert (tmp_path / "evidence" / "app.log").read_bytes() == b"\xff\xfe latin *** \xe9"


def test_clear_removes_what_a_previous_verification_kept(tmp_path: Path) -> None:
    root = tmp_path / "run" / "evidence"
    evidence = FilesystemEvidence(root)
    evidence.write_text("e2e/repair/agent.md", "old repair")
    outside = tmp_path / "run" / "report.md"
    outside.write_text("report", encoding="utf-8")

    evidence.clear()

    assert evidence.files() == ()
    assert outside.read_text(encoding="utf-8") == "report"


def test_clear_without_a_folder_is_a_no_op(tmp_path: Path) -> None:
    evidence = FilesystemEvidence(tmp_path / "missing")

    evidence.clear()

    assert evidence.files() == ()


def test_clear_never_follows_a_symlinked_root(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    root = tmp_path / "run" / "evidence"
    root.parent.mkdir()
    root.symlink_to(target)

    with pytest.raises(ValueError, match="symlink"):
        FilesystemEvidence(root).clear()

    assert (target / "keep.txt").exists()
