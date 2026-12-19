# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import os
from collections import Counter

import pytest

from agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect import DingTalkChannel
from agent_gateway.channel_manager.im_platforms.feishu.feishu_connect import FeishuChannel


@pytest.fixture(params=[DingTalkChannel, FeishuChannel])
def detect(request, tmp_path, monkeypatch):
    channel = object.__new__(request.param)
    if isinstance(channel, DingTalkChannel):
        return lambda text: channel._detect_workspace_files(text, str(tmp_path))
    monkeypatch.setattr("agent_gateway.common.paths.get_agent_workspace_dir", lambda: tmp_path)
    return channel._detect_workspace_files


def test_repeated_references_probe_each_candidate_once_per_reply(detect, tmp_path, monkeypatch):
    report = tmp_path / "report.pdf"
    draft = tmp_path / "draft.txt"
    report.touch()
    text = f'"draft.txt" and {report} and "report.pdf" and "draft.txt" and {report}'
    realpath = os.path.realpath
    probes = Counter()

    def count_probes(path, *args, **kwargs):
        probes[os.fspath(path)] += 1
        return realpath(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", count_probes)
    assert detect(text) == [str(report)]
    assert probes[str(report)] == probes[str(draft)] == 1

    report.unlink()
    draft.touch()
    assert detect(text) == [str(draft)]


def test_full_paths_precede_quoted_names_and_aliases_keep_first_position(detect, tmp_path):
    first = tmp_path / "one.txt"
    second = tmp_path / "two.pdf"
    last = tmp_path / "last.txt"
    for file in (first, second, last):
        file.touch()
    subdir = tmp_path / "subdir"
    subdir.mkdir()
    alias = subdir / ".." / first.name
    text = f'"last.txt" then {first} then {second} then {alias} and "two.pdf"'

    assert detect(text) == [str(first), str(second), str(last)]
