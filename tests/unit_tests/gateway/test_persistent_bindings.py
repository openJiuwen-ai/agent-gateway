"""Contracts that must work in the independent gateway process."""
import hashlib
import os

import pytest
from e2a.message import ReqMethod


def test_bound_dingtalk_apps_keep_separate_robot_and_employee():
    from agent_gateway.channel_manager.im_platforms.dingtalk.configuration import dingtalk_channel_settings

    apps = [{"client_id": app, "client_secret": "secret", "persistent_agent_id": mate}
            for app, mate in [("one", "employee1"), ("two", "employee2")]]
    result = dingtalk_channel_settings({"apps": apps}, api_base="https://api", oapi_base="https://oapi")
    assert [(r["client_id"], r["agent_id"]) for r in result] == [("one", "employee1"), ("two", "employee2")]


@pytest.mark.parametrize("method", ["jiuwenmate.feishu.inbound", "jiuwenmate.dingtalk.inbound",
                                    "jiuwenmate.delivery.ack", "jiuwenmate.thinking_notice.ack",
                                    "jiuwenmate.group.response"])
def test_gateway_wire_method_decodes(method):
    import agent_gateway  # noqa: F401 -- registers supported transport methods
    assert ReqMethod(method).value == method


_OUTPUT_KEY = "local/mate_1/sessions/session_1/output/report.txt"
_FILE_REF = "sha256:" + hashlib.sha256(b"ok").hexdigest()


@pytest.fixture
def session_output(tmp_path, monkeypatch):
    from agent_gateway.channel_manager import persistent_output

    profile = tmp_path / "profile"
    monkeypatch.setattr(persistent_output, "get_profile_data_dir", lambda: profile)
    workspace = profile / "jiuwenmate" / "workspaces"
    (workspace / _OUTPUT_KEY).parent.parent.mkdir(parents=True)
    return persistent_output.resolve_output_file, workspace


def test_only_matching_original_session_file_can_be_delivered(session_output):
    resolve, workspace = session_output
    dest = workspace / _OUTPUT_KEY
    dest.parent.mkdir()
    dest.write_bytes(b"ok")
    assert resolve(_OUTPUT_KEY, _FILE_REF, 2) == dest
    assert resolve(_OUTPUT_KEY, _FILE_REF, 3) is None
    dest.write_bytes(b"no")
    assert resolve(_OUTPUT_KEY, _FILE_REF, 2) is None


def test_parent_segment_is_rejected_even_when_file_matches(session_output):
    resolve, workspace = session_output
    other = workspace / "local/mate_1/output/report.txt"
    other.parent.mkdir()
    other.write_bytes(b"ok")
    key = _OUTPUT_KEY.replace("session_1", "..")
    assert (workspace / key).samefile(other)
    assert resolve(key, _FILE_REF, 2) is None


def test_redirected_output_directory_is_rejected(session_output, tmp_path):
    resolve, workspace = session_output
    dest = workspace / _OUTPUT_KEY
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / dest.name
    target.write_bytes(b"ok")
    try:
        dest.parent.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if os.name != "nt" or getattr(exc, "winerror", None) != 1314:
            raise
        # A real directory junction exercises the Windows reparse-point check.
        import _winapi

        _winapi.CreateJunction(str(outside), str(dest.parent))
    assert dest.samefile(target)
    assert resolve(_OUTPUT_KEY, _FILE_REF, 2) is None
