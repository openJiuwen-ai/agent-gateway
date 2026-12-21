# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import os
from collections import Counter

import pytest

from agent_gateway.channel_manager.im_platforms.workspace_files import (
    resolve_workspace_files,
)


def test_repeated_references_probe_each_candidate_once_per_reply(tmp_path, monkeypatch):
    report = tmp_path / "report.pdf"
    draft = tmp_path / "draft.txt"
    report.touch()
    draft.touch()
    realpath = os.path.realpath
    probes = Counter()

    def count_probes(path, *args, **kwargs):
        probes[os.fspath(path)] += 1
        return realpath(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", count_probes)
    files = resolve_workspace_files(
        str(tmp_path),
        paths=(str(report), str(report)),
        filenames=("report.pdf", "draft.txt", "draft.txt"),
    )
    assert files == [str(report), str(draft)]
    assert probes[str(report)] == probes[str(draft)] == 1

    report.unlink()
    assert resolve_workspace_files(
        str(tmp_path),
        paths=(str(report),),
        filenames=("draft.txt",),
    ) == [str(draft)]


def test_full_paths_precede_quoted_names_and_aliases_keep_first_position(tmp_path):
    first = tmp_path / "one.txt"
    second = tmp_path / "two.pdf"
    last = tmp_path / "last.txt"
    for file in (first, second, last):
        file.touch()
    subdir = tmp_path / "subdir"
    subdir.mkdir()
    alias = subdir / ".." / first.name
    files = resolve_workspace_files(
        str(tmp_path),
        paths=(str(first), str(second), str(alias)),
        filenames=("last.txt", "two.pdf"),
    )
    assert files == [str(first), str(second), str(last)]


def test_rejects_files_outside_workspace_even_with_similar_prefix(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    outside = tmp_path / "work-other.txt"
    outside.touch()
    assert resolve_workspace_files(str(root), paths=(str(outside),), filenames=()) == []


@pytest.mark.parametrize("name", ["../outside.txt", "sub/name.txt", r"sub\name.txt"])
def test_invalid_filenames_are_rejected_before_resolution(tmp_path, monkeypatch, name):
    monkeypatch.setattr(os.path, "realpath", lambda path: pytest.fail(f"unexpected probe: {path}"))
    assert resolve_workspace_files(str(tmp_path), paths=(), filenames=(name,)) == []


@pytest.mark.skipif(os.name != "nt", reason="POSIX permits colons in filenames")
def test_windows_drive_relative_filename_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(os.path, "realpath", lambda path: pytest.fail(f"unexpected probe: {path}"))
    assert resolve_workspace_files(str(tmp_path), paths=(), filenames=("C:name.txt",)) == []


def test_resolved_target_outside_workspace_does_not_hide_valid_candidate(tmp_path, monkeypatch):
    root = tmp_path / "work"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    inside = root / "inside.txt"
    outside.touch()
    inside.touch()
    realpath = os.path.realpath

    def resolve(path, *args, **kwargs):
        if path == str(root / "link.txt"):
            return str(outside)
        return realpath(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", resolve)
    assert resolve_workspace_files(str(root), paths=(), filenames=("link.txt", inside.name)) == [str(inside)]


def test_rejects_symlink_to_file_outside_workspace(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.touch()
    link = root / "link.txt"
    try:
        link.symlink_to(outside)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip("Windows requires permission to create symlinks")
    assert resolve_workspace_files(str(root), paths=(str(link),), filenames=(link.name,)) == []
