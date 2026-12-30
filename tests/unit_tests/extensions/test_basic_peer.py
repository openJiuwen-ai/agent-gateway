# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import time
from unittest.mock import Mock

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_gateway.extensions.manager import ExtensionManager
from agent_gateway.extensions.registry import ExtensionRegistry
from agent_gateway.extensions.sdk.peer import PeerBindingError, PeerMessage
from agent_gateway.peer.basic.trust import party
from agent_gateway.peer.basic.wire import TextCodec, canonical, make_message, parse, verify_message
from agent_gateway.peer.bindings import builtins
from agent_gateway.peer.identity import TrustPolicy


def participants():
    key, other = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    a = party({"agent": "alice/east@lab.test"}, "a", key.public_key())
    b = party({"agent": "bob/west@lab.test"}, "b", other.public_key())
    return key, a, b


def test_signed_text_and_replay_window():
    key, a, b = participants()
    codec = TextCodec({a.subject: key.public_key()})
    msg = make_message(a, b, "hello \u4e16\u754c", key)
    rpc = dict(id="1", jsonrpc="2.0", method="opa.send", params=dict(message=msg))
    message = PeerMessage("request", "1", rpc)
    env = codec.prepare(a, b, message)
    raw = codec.seal(env, key.sign(env.signed))
    decoded = codec.inspect(raw)
    key.public_key().verify(decoded.signature, decoded.signed)
    assert codec.decode_verified(decoded, a, b) == message
    seen = Mock(seen={}, limit=5)
    remote = Mock(party=a)
    TrustPolicy.remember(seen, remote, decoded.frame_id, codec.replay_window)
    with pytest.raises(PermissionError):
        TrustPolicy.remember(seen, remote, decoded.frame_id, codec.replay_window)
    bad = parse(raw)
    bad["payload"]["params"]["message"]["parts"][0]["text"] = "forged"
    forged = codec.inspect(canonical(bad))
    with pytest.raises(InvalidSignature):
        key.public_key().verify(forged.signature, forged.signed)
    with pytest.raises(InvalidSignature):
        codec.decode_verified(forged, a, b)
    bad["issuedAt"] = "2000-01-01T00:00:00Z"
    with pytest.raises(ValueError):
        codec.inspect(canonical(bad))


def test_text_scope_and_identity(monkeypatch):
    key, a, b = participants()
    msg = make_message(a, b, "hello", key)
    for changes in ({"seq": True}, {"to": "other/jiuwen@lab.test"}, {"kind": "close"},
                    {"cardName": "other"}, {"parts": [{"type": "attachment"}]}, {"ext": {}}):
        with pytest.raises((ValueError, KeyError)):
            verify_message(dict(msg, **changes), a, b, key.public_key(), True)
    with pytest.raises(ValueError):
        make_message(a, b, "x" * 8193, key)
    future = time.time() + 301
    monkeypatch.setattr(time, "time", lambda: future)
    with pytest.raises(ValueError):
        verify_message(msg, a, b, key.public_key(), True)


@pytest.mark.parametrize("raw", [b'{"a":1,"a":2}', b'{"x":1.0}', b'{"x":NaN}', b'{"x":9007199254740992}'])
def test_reject_ambiguous_input(raw):
    with pytest.raises(ValueError):
        parse(raw)
