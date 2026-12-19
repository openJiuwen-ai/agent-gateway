# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import os
from collections import Counter

import pytest

from agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect import (
    DingTalkChannel,
)
from agent_gateway.channel_manager.im_platforms.workspace_files import (
    resolve_workspace_files,
)
from agent_gateway.channel_manager.im_platforms.feishu.feishu_connect import (
    FeishuChannel,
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


def test_feishu_detection_resolves_each_candidate_once(tmp_path, monkeypatch):
    report = tmp_path / "report.pdf"
    report.touch()
    text = f'"{report}" and {report} and "report.pdf"'
    realpath = os.path.realpath
    probes = Counter()

    def count_probes(path, *args, **kwargs):
        probes[os.fspath(path)] += 1
        return realpath(path, *args, **kwargs)

    channel = object.__new__(FeishuChannel)
    monkeypatch.setattr("agent_gateway.common.paths.get_agent_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(os.path, "realpath", count_probes)
    assert channel._detect_workspace_files(text) == [str(report)]
    assert probes[str(report)] == 1


def test_dingtalk_detection_resolves_each_candidate_once(tmp_path, monkeypatch):
    report = tmp_path / "report.pdf"
    report.touch()
    text = f'"{report}" and {report} and "report.pdf"'
    realpath = os.path.realpath
    probes = Counter()

    def count_probes(path, *args, **kwargs):
        probes[os.fspath(path)] += 1
        return realpath(path, *args, **kwargs)

    channel = object.__new__(DingTalkChannel)
    monkeypatch.setattr(os.path, "realpath", count_probes)
    assert channel._detect_workspace_files(text, str(tmp_path)) == [str(report)]
    assert probes[str(report)] == 1
