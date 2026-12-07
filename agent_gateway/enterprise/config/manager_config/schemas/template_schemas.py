from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import unquote, urlparse, urlsplit

from croniter import croniter
from pydantic import (
    AfterValidator,
    AliasChoices,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from .advanced_config_fields import DEFAULT_ADVANCED_CONFIG_SWITCHES
from .a2ui_fields import DEFAULT_A2UI_PROTOCOL_VERSION, DEFAULT_A2UI_SWITCHES
from .recommendation_fields import (
    DEFAULT_RECOMMENDATION_MODEL,
    DEFAULT_RECOMMENDATION_SWITCHES,
    RECOMMENDATION_MODEL_MAX_LENGTH,
)
from .safe_text import SafeTextMixin


# croniter：5 段标准；6 段末尾为秒；7 段为 分 时 日 月 周 秒 年
_CRON_FIELD_COUNTS = frozenset({5, 6, 7})


def is_valid_hook_schedule(value: str) -> bool:
    """用 croniter 校验 hook_config.schedule（含字段取值范围）。"""
    text = value.strip()
    if not text:
        return False
    if len(text.split()) not in _CRON_FIELD_COUNTS:
        return False
    return croniter.is_valid(text)


def normalize_hook_schedule(schedule: str | None, *, required: bool) -> str | None:
    """规范化 schedule；required 时不可为空，有值时须为合法 cron。"""
    text = (schedule or "").strip()
    if not text:
        if required:
            raise ValueError("hook_config.schedule is required when hook_type=schedule")
        return None
    if not is_valid_hook_schedule(text):
        raise ValueError(
            "hook_config.schedule must be a valid cron expression "
            "(5/6/7 fields via croniter, e.g. '0 */5 * * *' or '0 0 */5 * * *')"
        )
    return text


def _validate_http_url(value: str) -> str:
    """校验为合法 http(s) URL（须含主机）。"""
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("must be a valid http(s) URL")
    return value


def _optional_skill_source_url(value: Any) -> str | None:
    """空字符串视为未填；有值则按 http(s) URL 校验。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) > 2048:
        raise ValueError("package_url must be at most 2048 characters")
    return _validate_http_url(text)


SkillSourceUrl = Annotated[
    str,
    Field(min_length=1, max_length=2048),
    AfterValidator(_validate_http_url),
]
OptionalSkillSourceUrl = Annotated[
    str | None,
    BeforeValidator(_optional_skill_source_url),
]


def _validate_a2a_card_path(value: str) -> str:
    if not value.startswith("/") or value.startswith("//") or "\\" in value:
        raise ValueError("must be an absolute same-origin path")
    parsed = urlsplit(value)
    decoded = unquote(parsed.path)
    # G.CTL.03: if 内布尔条件不超过 3 个
    if parsed.scheme or parsed.netloc or parsed.query:
        raise ValueError("must not contain a scheme, host, query, or fragment")
    if parsed.fragment:
        raise ValueError("must not contain a scheme, host, query, or fragment")
    if decoded.startswith("//") or "\\" in decoded or ".." in decoded.split("/"):
        raise ValueError("must remain a same-origin path")
    return value


A2ASourceUrl = Annotated[
    str,
    Field(min_length=1, max_length=2048),
    AfterValidator(_validate_http_url),
]
A2ACardPath = Annotated[
    str,
    Field(min_length=1, max_length=512),
    AfterValidator(_validate_a2a_card_path),
]
TemplateId = Annotated[str, Field(min_length=1, max_length=100)]

_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_MAX_MODEL_HEADERS = 50
_MAX_HEADER_NAME_LEN = 256
_MAX_HEADER_VALUE_LEN = 8192


def normalize_model_template_data(value: Any) -> dict[str, Any] | None:
    """校验并规范化 ``data.headers``；无该键时原样返回。"""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("data must be an object")
    if "headers" not in value:
        return value

    headers = value.get("headers")
    data = dict(value)
    if headers is None:
        data.pop("headers", None)
        return data or None
    if not isinstance(headers, dict):
        raise ValueError("data.headers must be an object")
    if len(headers) > _MAX_MODEL_HEADERS:
        raise ValueError(f"data.headers supports at most {_MAX_MODEL_HEADERS} entries")

    normalized: dict[str, str] = {}
    seen_names: set[str] = set()
    for raw_name, raw_value in headers.items():
        name = str(raw_name).strip()
        if (
            not name
            or len(name) > _MAX_HEADER_NAME_LEN
            or _HEADER_NAME_RE.fullmatch(name) is None
        ):
            raise ValueError(f"invalid header name: {raw_name!r}")
        folded = name.lower()
        if folded in seen_names:
            raise ValueError(f"duplicate header name: {name}")
        seen_names.add(folded)
        if not isinstance(raw_value, str):
            raise ValueError(f"header {name} value must be a string")
        if (
            "\r" in raw_value
            or "\n" in raw_value
            or len(raw_value) > _MAX_HEADER_VALUE_LEN
        ):
            raise ValueError(f"invalid header value for {name}")
        normalized[name] = raw_value

    if normalized:
        data["headers"] = normalized
    else:
        data.pop("headers", None)
    return data or None


class HookConfig(BaseModel):
    """扩展模板 hook_config 结构（与设计文档一致）。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    handler: str = Field(..., min_length=1)
    params: dict[str, Any] | None = None
    schedule: str | None = None
    data: dict[str, Any] | None = None


class ModelTemplateUpdateRequest(SafeTextMixin):
    """PATCH：未传=不更新；显式 null 由非 Optional 类型在 Field 层拒绝（对齐 NOT NULL 列）。

    写法：``field: T = Field(default=None, ...)`` —— 可省略，但传入必须是 T，不能是 null。
    ``description`` 等可空列仍用 ``T | None``。
    """

    template_name: str = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    model_type: list[str] = Field(default=None)
    api_base: str = Field(default=None, min_length=1, max_length=512)
    api_key: str = Field(default=None, min_length=1, max_length=4096)
    model_id: str = Field(default=None, min_length=1, max_length=128)
    model_provider: str = Field(default=None, min_length=1, max_length=64)
    parameters: dict[str, Any] | None = None
    timeout: int = Field(default=None, ge=1)
    retry_count: int = Field(default=None, ge=0)
    verify_ssl: bool = Field(default=None)
    enabled: bool = Field(default=None)
    data: dict[str, Any] | None = None

    @field_validator("data")
    @classmethod
    def _normalize_data_headers(cls, value: Any) -> dict[str, Any] | None:
        return normalize_model_template_data(value)


class ModelTemplateCreateRequest(ModelTemplateUpdateRequest):
    """同步创建：含 ``template_id`` + 业务字段。"""

    template_id: str = Field(..., min_length=1, max_length=100)
    template_name: str = Field(..., min_length=1, max_length=128)
    api_base: str = Field(..., min_length=1, max_length=512)
    api_key: str = Field(..., min_length=1, max_length=4096)
    model_id: str = Field(..., min_length=1, max_length=128)
    model_provider: str = Field(..., min_length=1, max_length=64)


class EmbeddingTemplateUpdateRequest(SafeTextMixin):
    """对齐 embedding_template：NOT NULL 列用 ``T = Field(default=None)``。"""

    template_name: str = Field(
        default=None,
        min_length=1,
        max_length=128,
        validation_alias=AliasChoices("template_name", "name"),
    )
    description: str | None = Field(default=None, max_length=512)
    api_base: str = Field(default=None, min_length=1, max_length=512)
    api_key: str = Field(default=None, min_length=1, max_length=4096)
    model_id: str = Field(default=None, min_length=1, max_length=128)
    model_provider: str = Field(default=None, min_length=1, max_length=64)
    parameters: dict[str, Any] | None = None
    client_config: dict[str, Any] | None = None
    enabled: bool = Field(default=None)
    data: dict[str, Any] | None = None


class EmbeddingTemplateCreateRequest(EmbeddingTemplateUpdateRequest):
    template_id: str = Field(..., min_length=1, max_length=100)
    template_name: str = Field(..., min_length=1, max_length=128)
    api_base: str = Field(..., min_length=1, max_length=512)
    api_key: str = Field(..., min_length=1, max_length=4096)
    model_id: str = Field(..., min_length=1, max_length=128)
    model_provider: str = Field(..., min_length=1, max_length=64)


class ExtensionConfigTemplateUpdateRequest(SafeTextMixin):
    """对齐 extension_config_template：NOT NULL 列用 ``T = Field(default=None)``。"""

    template_name: str = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    component: str = Field(default=None, min_length=1, max_length=32)
    hook_type: str = Field(default=None, min_length=1, max_length=32)
    hook_config: HookConfig = Field(default=None)
    custom_config: dict[str, Any] | None = None
    enabled: bool = Field(default=None)
    data: dict[str, Any] | None = None


class ExtensionConfigTemplateCreateRequest(ExtensionConfigTemplateUpdateRequest):
    template_id: str = Field(..., min_length=1, max_length=100)
    template_name: str = Field(..., min_length=1, max_length=128)
    component: str = Field(..., min_length=1, max_length=32)
    hook_type: str = Field(..., min_length=1, max_length=32)
    hook_config: HookConfig


class SkillPrebuiltTemplateUpdateRequest(SafeTextMixin):
    """对齐 skill_prebuilt_template：NOT NULL 列用 ``T = Field(default=None)``。"""

    template_name: str = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    skill_id: str = Field(default=None, min_length=1, max_length=512)
    package_url: OptionalSkillSourceUrl = None
    source_id: str | None = Field(default=None, max_length=64)
    version_id: str | None = Field(default=None, max_length=128)
    enabled: bool = Field(default=None)
    data: dict[str, Any] | None = None


class SkillPrebuiltTemplateCreateRequest(SkillPrebuiltTemplateUpdateRequest):
    template_id: str = Field(..., min_length=1, max_length=100)
    template_name: str = Field(..., min_length=1, max_length=128)
    skill_id: str = Field(..., min_length=1, max_length=512)


# 入参可写别名；存盘归一到 SDK 注册名（见 _CANONICAL_MCP_TRANSPORT）。
# 企业模板仅允许远程 MCP；本地 stdio 不在用户可配入口开放。
_VALID_MCP_TRANSPORTS = frozenset({
    "sse",
    "http",
    "streamable-http",
    "streamable_http",
})

# http / streamable_http → streamable-http（openjiuwen StreamableHttpClient）
_MCP_TRANSPORT_ALIASES: dict[str, str] = {
    "http": "streamable-http",
    "streamable_http": "streamable-http",
}


def validate_mcp_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """校验 MCP 模板 ``mcp_entry``；丢弃条目级 ``enabled``（开关只认模板行）。

    ``http`` / ``streamable_http`` 作为 Streamable HTTP 别名接受，存盘时写成
    ``streamable-http``，避免 Gateway 保存成功、AgentServer 注册报
    ``Unsupported MCP client type: http``。
    """
    if not isinstance(entry, dict):
        raise ValueError("mcp_entry must be a JSON object")
    normalized = dict(entry)
    normalized.pop("enabled", None)
    name = str(normalized.get("name", "")).strip()
    if not name:
        raise ValueError("mcp_entry.name is required")
    transport = str(normalized.get("transport", "")).strip().lower()
    if transport not in _VALID_MCP_TRANSPORTS:
        raise ValueError(
            "mcp_entry.transport must be one of: "
            + ", ".join(sorted(_VALID_MCP_TRANSPORTS))
        )
    transport = _MCP_TRANSPORT_ALIASES.get(transport, transport)
    url = str(normalized.get("url", "")).strip()
    if not url:
        raise ValueError("mcp_entry.url is required for remote MCP transport")
    normalized["name"] = name
    normalized["transport"] = transport
    return normalized


class McpTemplateUpdateRequest(SafeTextMixin):
    """对齐 mcp_template：NOT NULL 列用 ``T = Field(default=None)``。"""

    template_name: str = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    mcp_entry: dict[str, Any] = Field(default=None)
    enabled: bool = Field(default=None)
    data: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _validate_entry(self) -> McpTemplateUpdateRequest:
        if self.mcp_entry is not None:
            validate_mcp_entry(self.mcp_entry)
        return self


class McpTemplateCreateRequest(McpTemplateUpdateRequest):
    template_id: str = Field(..., min_length=1, max_length=100)
    template_name: str = Field(..., min_length=1, max_length=128)
    mcp_entry: dict[str, Any]


class PermissionsTemplateUpdateRequest(SafeTextMixin):
    """对齐 permissions_template：NOT NULL 列用 ``T = Field(default=None)``。"""

    template_name: str = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool = Field(default=None)
    body: dict[str, Any] = Field(default=None)
    data: dict[str, Any] | None = None


class PermissionsTemplateCreateRequest(PermissionsTemplateUpdateRequest):
    template_id: str = Field(..., min_length=1, max_length=100)
    template_name: str = Field(..., min_length=1, max_length=128)
    body: dict[str, Any] = Field(
        ...,
        description=(
            "完整 permissions 段，结构与 config.yaml::permissions 一致"
        ),
    )


class ExecutionGuardTemplateUpdateRequest(SafeTextMixin):
    """对齐 execution_guard_template：NOT NULL 列用 ``T = Field(default=None)``。"""

    template_name: str = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool = Field(default=None)
    body: dict[str, Any] = Field(default=None)
    data: dict[str, Any] | None = None


class ExecutionGuardTemplateCreateRequest(ExecutionGuardTemplateUpdateRequest):
    template_id: str = Field(..., min_length=1, max_length=100)
    template_name: str = Field(..., min_length=1, max_length=128)
    body: dict[str, Any] = Field(
        ...,
        description="完整 execution_guard 段，含模型异常检测与循环断路器",
    )


class AdvancedConfigTemplateUpdateRequest(SafeTextMixin):
    """对齐 advanced_config_template：NOT NULL 列用 ``T = Field(default=None)``。"""

    template_name: str = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool = Field(default=None)
    progressive_tool_enabled: bool = Field(default=None)
    progressive_tool_optimize: bool = Field(default=None)
    a4p_enabled: bool = Field(default=None)
    enable_kv_cache_affinity: bool = Field(default=None)
    data: dict[str, Any] | None = None


class AdvancedConfigTemplateCreateRequest(AdvancedConfigTemplateUpdateRequest):
    template_id: str = Field(..., min_length=1, max_length=100)
    template_name: str = Field(..., min_length=1, max_length=128)
    progressive_tool_enabled: bool = Field(
        default=DEFAULT_ADVANCED_CONFIG_SWITCHES["progressive_tool_enabled"]
    )
    progressive_tool_optimize: bool = Field(
        default=DEFAULT_ADVANCED_CONFIG_SWITCHES["progressive_tool_optimize"]
    )
    a4p_enabled: bool = Field(default=DEFAULT_ADVANCED_CONFIG_SWITCHES["a4p_enabled"])
    enable_kv_cache_affinity: bool = Field(
        default=DEFAULT_ADVANCED_CONFIG_SWITCHES["enable_kv_cache_affinity"]
    )


class RecommendationTemplateUpdateRequest(SafeTextMixin):
    """对齐 recommendation_template。``enabled`` 是配方是否启用。"""

    template_name: str = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool = Field(default=None)
    topic_enabled: bool = Field(default=None)
    prompt_enabled: bool = Field(default=None)
    model: str = Field(default=None, max_length=RECOMMENDATION_MODEL_MAX_LENGTH)
    data: dict[str, Any] | None = None


class RecommendationTemplateCreateRequest(RecommendationTemplateUpdateRequest):
    template_id: str = Field(..., min_length=1, max_length=100)
    template_name: str = Field(..., min_length=1, max_length=128)
    topic_enabled: bool = Field(default=DEFAULT_RECOMMENDATION_SWITCHES["topic_enabled"])
    prompt_enabled: bool = Field(default=DEFAULT_RECOMMENDATION_SWITCHES["prompt_enabled"])
    model: str = Field(default=DEFAULT_RECOMMENDATION_MODEL, max_length=RECOMMENDATION_MODEL_MAX_LENGTH)


class A2UITemplateUpdateRequest(SafeTextMixin):
    """对齐 a2ui_template。``enabled`` 是配方是否启用，``a2ui_enabled`` 才是界面开关。"""

    template_name: str = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool = Field(default=None)
    a2ui_enabled: bool = Field(default=None)
    protocol_version: str = Field(default=None, min_length=1, max_length=16)
    stream_validation_enabled: bool = Field(default=None)
    dev_smoke_tools_enabled: bool = Field(default=None)
    data: dict[str, Any] | None = None


class A2UITemplateCreateRequest(A2UITemplateUpdateRequest):
    template_id: str = Field(..., min_length=1, max_length=100)
    template_name: str = Field(..., min_length=1, max_length=128)
    a2ui_enabled: bool = Field(default=DEFAULT_A2UI_SWITCHES["a2ui_enabled"])
    protocol_version: str = Field(default=DEFAULT_A2UI_PROTOCOL_VERSION, max_length=16)
    stream_validation_enabled: bool = Field(
        default=DEFAULT_A2UI_SWITCHES["stream_validation_enabled"]
    )
    dev_smoke_tools_enabled: bool = Field(
        default=DEFAULT_A2UI_SWITCHES["dev_smoke_tools_enabled"]
    )


class ReactTemplateUpdateRequest(SafeTextMixin):
    """对齐 react_template：body 为传输格式，落库时整段写入 data JSON 列。"""

    template_name: str = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool = Field(default=None)
    body: dict[str, Any] = Field(default=None)


class ReactTemplateCreateRequest(ReactTemplateUpdateRequest):
    template_id: str = Field(..., min_length=1, max_length=100)
    template_name: str = Field(..., min_length=1, max_length=128)
    body: dict[str, Any] = Field(
        ...,
        description=(
            "完整 react 段，结构与 config.yaml::react 一致（不含模型三键）"
        ),
    )


class AgentTemplateUpdateRequest(SafeTextMixin):
    """对齐 agent_template：NOT NULL 列用 ``T = Field(default=None)``。"""

    template_name: str = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    template_ref: dict[str, list[str]] | None = None
    enabled: bool = Field(default=None)
    data: dict[str, Any] | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_template_ref_field(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("template_ref") is not None:
            from ..infrastructure.utils import normalize_template_ref

            data = dict(data)
            data["template_ref"] = normalize_template_ref(data["template_ref"])
        return data


class AgentTemplateCreateRequest(AgentTemplateUpdateRequest):
    template_id: str = Field(..., min_length=1, max_length=100)
    template_name: str = Field(..., min_length=1, max_length=128)
    template_ref: dict[str, list[str]] = Field(default_factory=dict)


class A2ACredentialOperation(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    operation: Literal["keep", "replace", "clear"]
    value: str | None = Field(default=None, max_length=4096)

    @model_validator(mode="after")
    def _validate_operation(self) -> A2ACredentialOperation:
        if self.operation == "replace":
            if not self.value:
                raise ValueError("credential.value is required for replace")
            if self.value.startswith("ENC:v1:"):
                raise ValueError("encrypted credential envelopes are not supported")
        elif self.value is not None:
            raise ValueError("credential.value is only valid for replace")
        return self


class A2AOutboundTemplateUpdateRequest(SafeTextMixin):
    """对齐 a2a_outbound_template：NOT NULL 列用 ``T = Field(default=None)``。

    ``credential`` 非落库列（映射 credential_ref），null 表示不改凭证，保持可空。
    """

    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    template_name: str = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    source_url: A2ASourceUrl = Field(default=None)
    card_path: A2ACardPath = Field(default=None)
    agent_card: dict[str, Any] = Field(default=None)
    card_fingerprint: str = Field(default=None, min_length=1, max_length=128)
    card_revision: int = Field(default=None, ge=1)
    selected_interface: dict[str, Any] = Field(default=None)
    connect_timeout_seconds: float = Field(default=None, gt=0)
    sync_wait_seconds: float = Field(default=None, gt=0)
    enabled: bool = Field(default=None)
    credential: A2ACredentialOperation | None = None
    data: dict[str, Any] | None = None
    updated_at: datetime = Field(default=None)

    @model_validator(mode="after")
    def _validate_card_and_interface(self) -> A2AOutboundTemplateUpdateRequest:
        if self.agent_card is not None and not str(self.agent_card.get("name") or "").strip():
            raise ValueError("agent_card.name is required")
        if self.selected_interface is not None:
            protocol_binding = str(
                self.selected_interface.get("protocol_binding") or ""
            ).strip()
            protocol_version = str(
                self.selected_interface.get("protocol_version") or ""
            ).strip()
            if not protocol_binding:
                raise ValueError("selected_interface.protocol_binding is required")
            if not protocol_version:
                raise ValueError("selected_interface.protocol_version is required")
            interface_url = str(self.selected_interface.get("url") or "").strip()
            if not interface_url:
                raise ValueError("selected_interface.url is required")
            _validate_http_url(interface_url)
        return self


class A2AOutboundTemplateCreateRequest(A2AOutboundTemplateUpdateRequest):
    template_id: TemplateId
    template_name: str = Field(..., min_length=1, max_length=128)
    source_url: A2ASourceUrl
    card_path: A2ACardPath
    agent_card: dict[str, Any]
    card_fingerprint: str = Field(..., min_length=1, max_length=128)
    card_revision: int = Field(..., ge=1)
    selected_interface: dict[str, Any]
    connect_timeout_seconds: float = Field(..., gt=0)
    sync_wait_seconds: float = Field(..., gt=0)
    enabled: bool
    credential: A2ACredentialOperation
    updated_at: datetime

    @model_validator(mode="after")
    def _require_bootstrap_credential(self) -> A2AOutboundTemplateCreateRequest:
        if self.credential.operation == "keep":
            raise ValueError("credential keep is not valid for A2A Agent upsert")
        return self


class A2AAccessPolicyTemplateUpdateRequest(SafeTextMixin):
    """对齐 a2a_access_policy_template：NOT NULL 列用 ``T = Field(default=None)``。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    policy_name: str = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    mode: Literal["allowlist", "denylist"] = Field(default=None)
    member_template_ids: list[TemplateId] = Field(default=None)
    enabled: bool = Field(default=None)
    revision: int = Field(default=None, ge=1)
    data: dict[str, Any] | None = None
    updated_at: datetime = Field(default=None)

    @field_validator("member_template_ids")
    @classmethod
    def _deduplicate_members(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else list(dict.fromkeys(value))


class A2AAccessPolicyTemplateCreateRequest(A2AAccessPolicyTemplateUpdateRequest):
    policy_id: TemplateId
    policy_name: str = Field(..., min_length=1, max_length=128)
    mode: Literal["allowlist", "denylist"]
    member_template_ids: list[TemplateId] = Field(default_factory=list)
    enabled: bool
    revision: int = Field(..., ge=1)
    updated_at: datetime


class ExpertPackageItem(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    kind: Literal["agent_template", "agent_group"]
    asset_id: str = Field(..., min_length=1, max_length=128)
    version: str = Field(default="", max_length=64)


class ExpertPackageTemplateUpdateRequest(SafeTextMixin):
    """对齐 expert_package_template。packages 可以整表替换。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    template_name: str = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    packages: list[ExpertPackageItem] | None = Field(default=None, min_length=1)
    # Swarmflow 企业策略（企业最小接入设计方案 §4.2）：JSON 对象，键为
    # allowed / default_enabled / max_workflows / agents_per_run / max_agents_total / swarmflow_budget。
    swarmflow: dict[str, Any] | None = Field(default=None)
    enabled: bool = Field(default=None)


class ExpertPackageTemplateCreateRequest(ExpertPackageTemplateUpdateRequest):
    template_id: str = Field(..., min_length=1, max_length=100)
    template_name: str = Field(..., min_length=1, max_length=128)
    packages: list[ExpertPackageItem] = Field(..., min_length=1)


SOURCE_CONFIG_KINDS = frozenset({"skill", "connector", "plugin"})


def validate_source_kind(kind: str) -> str:
    value = str(kind or "").strip().lower()
    if value not in SOURCE_CONFIG_KINDS:
        raise ValueError(
            "kind must be one of: " + ", ".join(sorted(SOURCE_CONFIG_KINDS))
        )
    return value


def validate_source_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """Normalize one SPI source entry (skill/connector/plugin)."""
    if not isinstance(entry, dict):
        raise ValueError("source_entry must be a JSON object")
    normalized = dict(entry)
    source_id = str(normalized.get("source_id") or "").strip()
    provider_type = str(normalized.get("provider_type") or "").strip()
    if not source_id:
        raise ValueError("source_entry.source_id is required")
    if not provider_type:
        raise ValueError("source_entry.provider_type is required")
    normalized["source_id"] = source_id
    normalized["provider_type"] = provider_type
    if "enabled" in normalized:
        normalized["enabled"] = bool(normalized.get("enabled"))
    if "priority" in normalized and normalized["priority"] is not None:
        try:
            normalized["priority"] = int(normalized["priority"])
        except (TypeError, ValueError) as exc:
            raise ValueError("source_entry.priority must be an integer") from exc
    if "capabilities" in normalized and normalized["capabilities"] is not None:
        caps = normalized["capabilities"]
        if not isinstance(caps, (list, tuple, set, frozenset)):
            raise ValueError("source_entry.capabilities must be an array")
        normalized["capabilities"] = [
            str(item).strip() for item in caps if str(item).strip()
        ]
    if "options" in normalized and normalized["options"] is not None:
        if not isinstance(normalized["options"], dict):
            raise ValueError("source_entry.options must be an object")
    if "download_policy" in normalized and normalized["download_policy"] is not None:
        if not isinstance(normalized["download_policy"], dict):
            raise ValueError("source_entry.download_policy must be an object")
    if "verify_ssl" in normalized and normalized["verify_ssl"] is not None:
        normalized["verify_ssl"] = bool(normalized["verify_ssl"])
    if "allow_insecure_http" in normalized and normalized["allow_insecure_http"] is not None:
        if not isinstance(normalized["allow_insecure_http"], bool):
            raise ValueError("source_entry.allow_insecure_http must be a boolean")
    for key in ("endpoint_ref", "auth_ref"):
        if key in normalized and normalized[key] is not None:
            normalized[key] = str(normalized[key]).strip() or None
    return normalized


class SourceConfigTemplateUpdateRequest(SafeTextMixin):
    """对齐 source_config_template：NOT NULL 列用 ``T = Field(default=None)``。"""

    template_name: str = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    kind: str = Field(default=None, min_length=1, max_length=32)
    source_entry: dict[str, Any] = Field(default=None)
    enabled: bool = Field(default=None)
    data: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _validate_entry(self) -> SourceConfigTemplateUpdateRequest:
        if self.kind is not None:
            self.kind = validate_source_kind(self.kind)
        if self.source_entry is not None:
            self.source_entry = validate_source_entry(self.source_entry)
        return self


class SourceConfigTemplateCreateRequest(SourceConfigTemplateUpdateRequest):
    template_id: str = Field(..., min_length=1, max_length=100)
    template_name: str = Field(..., min_length=1, max_length=128)
    kind: str = Field(..., min_length=1, max_length=32)
    source_entry: dict[str, Any]
