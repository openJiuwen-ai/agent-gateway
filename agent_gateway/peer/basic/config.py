# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Choose OPA before starting either transport. Unrelated peers are independent."""
from agent_gateway.extensions.sdk.peer import PeerBindingError


def select_opa(config, bindings):
    peer = config.get("peer", {})
    if not isinstance(peer, dict) or peer.get("mode", "auto") not in ("auto", "basic", "plugin", "disabled"):
        raise PeerBindingError("Invalid peer.mode")
    mode = peer.get("mode", "auto")
    gateway = config.get("gateway") or {}
    requested = any(isinstance(b, dict) and b.get("owner") == "opa" for b in bindings.values())
    for key in ("opa", "opa_local_integration"):
        opts = gateway.get(key, {})
        if not isinstance(opts, dict) or type(opts.get("enabled", False)) is not bool:
            raise PeerBindingError(f"Invalid gateway.{key}")
        requested |= opts.get("enabled", False)
    if requested:
        if mode in ("basic", "disabled"):
            raise PeerBindingError("Disable OPA application and bindings before changing peer.mode")
        return "plugin", None
    if mode == "plugin":
        raise PeerBindingError("peer.mode=plugin requires an enabled OPA application")
    if mode == "disabled":
        return "disabled", None
    basic = (config.get("extensions") or {}).get("basic_peer", {})
    if not isinstance(basic, dict) or type(basic.get("enabled", True)) is not bool:
        raise PeerBindingError("Invalid extensions.basic_peer")
    if not basic or not basic.get("enabled", True):
        if mode == "basic":
            raise PeerBindingError("peer.mode=basic requires extensions.basic_peer settings")
        return "disabled", None
    return "basic", basic
