# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Single-turn OPA 2.0 text messages over the existing signed v3 transport."""
import base64
import json
import re
import time
from datetime import datetime, timezone
from uuid import UUID, uuid4

from agent_gateway.extensions.sdk.peer import PeerEnvelope, PeerMessage

FRAME_PREFIX = b"OPA3-FRAME\n"
MESSAGE_PREFIX = b"OPA3-MESSAGE\n"
MAX_TEXT = 8192


def require(condition):
    if not condition:
        raise ValueError("Invalid basic OPA data")


def timestamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def epoch(value):
    parsed = datetime.fromisoformat(value)
    require(parsed.tzinfo is not None)
    return parsed.timestamp()


def fields(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs) and all(k.isascii() for k in result))
    return result


def integer(raw):
    value = int(raw)
    require(abs(value) <= 9007199254740991)
    return value


def reject_number(raw):
    raise ValueError("Only safe integers are supported")


def parse(data):
    return json.loads(data.decode("utf-8"), object_pairs_hook=fields, parse_int=integer,
                      parse_float=reject_number, parse_constant=reject_number)


def canonical(value):
    # JCS subset: only fixed ASCII field names, safe integers and Unicode strings.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def encode(raw):
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def signature(header):
    require(set(header) == {"alg", "kid", "value"} and header["alg"] == "EdDSA")
    value = header.pop("value")
    require(re.fullmatch(r"[A-Za-z0-9_-]{85}[AQgw]", value))
    return base64.urlsafe_b64decode(value + "==")


def party(header):
    require(set(header) == {"agent", "bindingVersion"} and type(header["bindingVersion"]) is int)
    return header["agent"], header["bindingVersion"]


def address(actor):
    return f"{actor.name}/jiuwen@{actor.domain}"


def owner(actor):
    return actor.subject.split("/")[0] + "@" + actor.domain


def text_part(text):
    require(isinstance(text, str) and text.strip() and len(text.encode("utf-8")) <= MAX_TEXT)
    return [{"type": "text", "text": text}]


def make_message(local, target, text, key, original=None):
    now = time.time()
    msg = dict(opa="2.0", id="msg_" + uuid4().hex, seq=1, to=address(target),
               cardName="basic", parts=text_part(text), created_at=timestamp(now),
               valid_until=timestamp(now + 300), sig=dict(alg="EdDSA", kid=local.kid))
    msg["from"] = dict(agent=address(local), owner=owner(local))
    if original is None:
        msg.update(kind="request", origin="owner", task="tsk_" + uuid4().hex,
                   conversation_id="cnv_" + uuid4().hex, task_deadline=msg["valid_until"],
                   label=dict(level="internal", forward="none"))
    else:
        msg.update(kind="reply", reply_to=original["id"], task=original["task"],
                   conversation_id=original["conversation_id"])
    msg["sig"]["value"] = encode(key.sign(MESSAGE_PREFIX + canonical(msg)))
    return msg


def verify_message(msg, sender, recipient, key, request):
    required = {"opa", "kind", "id", "task", "conversation_id", "seq", "from", "to", "cardName",
                "created_at", "valid_until", "parts", "sig"}
    require(set(msg) == required | ({"label", "origin", "task_deadline"} if request else {"reply_to"}))
    require(msg["opa"] == "2.0" and msg["kind"] == ("request" if request else "reply"))
    require(type(msg["seq"]) is int and msg["seq"] == 1 and msg["cardName"] == "basic")
    require(msg["from"] == dict(agent=address(sender), owner=owner(sender)) and msg["to"] == address(recipient))
    require(msg["parts"] == text_part(msg["parts"][0]["text"]))
    for field, prefix in (("id", "msg_"), ("task", "tsk_"), ("conversation_id", "cnv_")):
        require(re.fullmatch(prefix + "[a-zA-Z0-9]{1,64}", msg[field]))
    now, created, expires = time.time(), epoch(msg["created_at"]), epoch(msg["valid_until"])
    require(created <= now + 5 and now < expires <= created + 300)
    if request:
        require(msg["origin"] == "owner" and msg["label"] == dict(level="internal", forward="none"))
        require(msg["task_deadline"] == msg["valid_until"])
    else:
        require(re.fullmatch("msg_[a-zA-Z0-9]{1,64}", msg["reply_to"]))
    header = dict(msg["sig"])
    sig = signature(header)
    require(header["kid"] == sender.kid)
    key.verify(sig, MESSAGE_PREFIX + canonical(dict(msg, sig=header)))


class TextCodec:
    replay_window = 121

    def __init__(self, keys):
        self.keys = keys

    @staticmethod
    def envelope(frame, sig):
        return PeerEnvelope(party(frame["from"]), party(frame["to"]), frame["sig"]["kid"],
                            frame["frameId"], FRAME_PREFIX + canonical(frame), sig, frame)

    def prepare(self, actor, remote, message):
        frame = dict(v=3, frameId=str(uuid4()), issuedAt=timestamp(time.time()),
                     to=dict(agent=remote.name, bindingVersion=remote.version),
                     sig=dict(alg="EdDSA", kid=actor.kid), payload=message.body)
        frame["from"] = dict(agent=actor.name, bindingVersion=actor.version)
        return self.envelope(frame, b"")

    def seal(self, envelope, sig):
        return canonical(dict(envelope.body, sig=dict(envelope.body["sig"], value=encode(sig))))

    def inspect(self, data):
        frame = parse(data)
        require(set(frame) == {"v", "frameId", "issuedAt", "from", "to", "payload", "sig"})
        require(frame["v"] == 3 and str(UUID(frame["frameId"])) == frame["frameId"])
        require(-5 <= time.time() - epoch(frame["issuedAt"]) <= 60)
        return self.envelope(frame, signature(frame["sig"]))

    def decode_verified(self, env, sender, local):
        rpc = env.body["payload"]
        require(rpc["jsonrpc"] == "2.0")
        if "id" in rpc:
            require(isinstance(rpc["id"], str) and 0 < len(rpc["id"]) <= 128)
        if set(rpc) == {"jsonrpc", "id", "result"}:
            return PeerMessage("response", rpc["id"], rpc)
        request = rpc["method"] == "opa.send"
        params = rpc["params"]
        if request:
            require(set(rpc) == {"jsonrpc", "id", "method", "params"} and set(params) == {"message"})
        else:
            require(set(rpc) == {"jsonrpc", "method", "params"} and rpc["method"] == "opa.event")
            require(set(params) == {"message", "type", "peer_seq"} and params["type"] == "message"
                    and type(params["peer_seq"]) is int and params["peer_seq"] == 1)
        verify_message(params["message"], sender, local, self.keys[sender.subject], request)
        return PeerMessage("request" if request else "event", rpc.get("id"), rpc)
