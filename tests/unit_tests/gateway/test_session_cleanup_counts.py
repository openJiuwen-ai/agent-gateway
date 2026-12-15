# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import os
from pathlib import Path
from unittest.mock import Mock

from agent_gateway import cleanup


def test_session_cleanup_reports_failed_removal_and_keeps_scanning(tmp_path, monkeypatch):
    warning = Mock(wraps=cleanup.logger.warning)
    monkeypatch.setattr(cleanup.logger, "warning", warning)
    monkeypatch.setattr(cleanup, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(cleanup, "_get_cleanup_period_days", lambda: 1)
    monkeypatch.setattr(cleanup, "_get_cutoff_timestamp", lambda: 1000)
    busy = tmp_path / "busy"
    expired = tmp_path / "expired"
    recent = tmp_path / "recent"
    for folder in (busy, expired, recent):
        folder.mkdir()
        (folder / "history").write_text("conversation", encoding="utf-8")
    for folder in (busy, expired):
        os.utime(folder, (900, 900))
    original_rmdir = os.rmdir

    def deny_busy(path, *args, **kwargs):
        if Path(path) == busy:
            raise PermissionError("directory in use")
        return original_rmdir(path, *args, **kwargs)

    with monkeypatch.context() as failure:
        failure.setattr(os, "rmdir", deny_busy)
        assert cleanup.cleanup_old_sessions() == {"removed": 1, "errors": 1}
    warning.assert_called_once()
    message, *args = warning.call_args.args
    assert busy.name in message % tuple(args)
    assert warning.call_args.kwargs["exc_info"] is True
    assert busy.is_dir()
    assert not expired.exists()
    assert (recent / "history").read_text(encoding="utf-8") == "conversation"
