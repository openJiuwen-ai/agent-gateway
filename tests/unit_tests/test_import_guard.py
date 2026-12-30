# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import codecs
import json
import sys

import pytest

from scripts import check_no_jiuwenswarm_import as guard


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (codecs.BOM_UTF8 + b"import pathlib\n", []),
        (codecs.BOM_UTF8 + b"# comment\nimport jiuwenswarm.tools\n", [(2, "jiuwenswarm.tools")]),
        (b"# coding: latin-1\n# \xe9\nfrom jiuwenswarm.core import x\n", [(3, "jiuwenswarm.core")]),
        (codecs.BOM_UTF8 + b"# comment\nif :\n", [(2, "<syntax-error>")]),
    ],
)
def test_collect_respects_python_source_encoding(tmp_path, source, expected):
    package = tmp_path / "agent_gateway"
    package.mkdir()
    (package / "sample.py").write_bytes(source)

    assert guard.collect(tmp_path, include_tests=False) == [
        {"file": "agent_gateway/sample.py", "line": line, "module": module}
        for line, module in expected
    ]


def test_old_parse_error_does_not_hide_a_new_import(tmp_path, monkeypatch, capsys):
    (tmp_path / "agent_gateway").mkdir()
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "sample.py").write_bytes(codecs.BOM_UTF8 + b"__import__('jiuwenswarm')\n")
    baseline = tmp_path / "baseline.json"
    guard.write_baseline(baseline, [{"file": "tests/sample.py", "module": "<syntax-error>"}])
    args = ["guard", "--root", str(tmp_path), "--json", "--baseline", str(baseline)]
    monkeypatch.setattr(sys, "argv", args)
    assert guard.main() == 0
    assert json.loads(capsys.readouterr().out)["entries"] == []

    monkeypatch.setattr(sys, "argv", [*args, "--include-tests"])
    assert guard.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert report["added"] == [{"file": "tests/sample.py", "line": 1, "module": "jiuwenswarm"}]
    assert report["fixed"] == ["tests/sample.py|<syntax-error>"]
