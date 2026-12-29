# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The execution SDK's logging is configured before the SDK writes its first line in the Gateway process."""

import os
import pathlib
import subprocess
import sys

import agent_gateway
import pytest


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_gateway.common.paths.get_user_workspace_dir", lambda: tmp_path / "data")
    return tmp_path


def test_configuring_first_keeps_the_sdk_default_log_files_out_of_the_working_directory(workspace):
    """Left unconfigured, the SDK logs into a logs directory next to the working directory of the process.

    The Gateway writes no line through the SDK, so it configures the SDK for the console only: no directory gets a file.
    """
    import openjiuwen  # noqa: PLC0415 - only the subprocess needs the SDK

    work = workspace / "work"
    work.mkdir()
    code = (
        "from agent_gateway.common.openjiuwen_logging import ensure_openjiuwen_core_logging\n"
        "ensure_openjiuwen_core_logging()\n"
        "import openjiuwen.core.common.clients.connector_pool\n"
    )
    packages = [str(pathlib.Path(package.__file__).resolve().parents[1]) for package in (agent_gateway, openjiuwen)]
    env = {
        **os.environ,
        "JIUWENSWARM_DATA_DIR": str(workspace / "data"),
        "JIUWENSWARM_RUNTIME_WORKSPACE_READY": "1",
        "PYTHONPATH": os.pathsep.join(packages),
        "PYTHONUTF8": "1",
    }

    result = subprocess.run([sys.executable, "-c", code], cwd=work, env=env, capture_output=True, text=True, timeout=120)

    assert result.returncode == 0, result.stderr
    assert [path for path in work.rglob("*") if path.is_file()] == []
    assert not (workspace / "data" / "logs" / "gateway" / "jiuwen.log").exists()
