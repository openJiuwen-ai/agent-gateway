# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Gateway Web HTTP mapped-route table (settings + workspace modules).

Each row is the contract: HTTP verb+path → WebChannel ``register_method`` name.
Handlers stay transport-agnostic; this module imports only a pure-data constant
from ``agent_gateway.common`` and no FastAPI / runtime Gateway modules, so it
can be unit-tested and used as the OpenAPI/catalog source of truth.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from agent_gateway.common.enterprise_methods import ENTERPRISE_TEAM_CONTROL_METHODS
from agent_gateway.common.request_method import ASSET_PUBLISH_PATHS


@dataclass(frozen=True)
class WebHttpMappedRoute:
    """One HTTP surface over an existing WebChannel method."""

    http_method: str
    path: str
    rpc_method: str
    tag: str
    summary: str
    path_to_param: Mapping[str, str] = field(default_factory=dict)
    query_keys: tuple[str, ...] = ()
    accept_body: bool = False
    bind_session_param: bool = False
    created: bool = False
    extra_params: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.path.startswith("/"):
            raise ValueError(f"path must start with /: {self.path}")
        method = self.http_method.upper()
        object.__setattr__(self, "http_method", method)
        if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            raise ValueError(f"unsupported HTTP method: {method}")
        if not str(self.rpc_method).strip():
            raise ValueError("rpc_method is required")


# Tenant ids accepted on query (and merged from X-Group-Id / X-Bot-Id / X-User-Id).
_TENANT_QUERY = ("group_id", "bot_id", "user_id", "service_id", "agent_id")
_SKILL_SESSION_QUERY = ("session_id",)
# Agent skills.evolution.* requires params.name (A1 / 企业浏览器契约).
_SKILL_NAME_QUERY = _SKILL_SESSION_QUERY + ("name",)
# Agent skills.skillnet.install_status requires params.install_id.
_SKILLNET_INSTALL_STATUS_QUERY = _SKILL_SESSION_QUERY + ("install_id",)
_CRON_QUERY = _TENANT_QUERY + ("project_id", "session_id", "count")

# ---------------------------------------------------------------------------
# settings — config / models / locale (enterprise read-mostly; writes via Manager)
# ---------------------------------------------------------------------------
_CONFIG_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute(
        "GET", "/config", "config.get",
        "config", "读配置（企业只读；写权威在 Claw Manager）",
    ),
)

_A2A_INGRESS_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute("GET", "/a2a/ingress", "a2a.ingress.get", "a2a", "读取 A2A 入站服务状态"),
    WebHttpMappedRoute(
        "GET", "/a2a/ingress/history", "a2a.ingress.history", "a2a", "读取 A2A 入站请求处理历史",
        query_keys=("limit",),
    ),
    WebHttpMappedRoute(
        "PATCH", "/a2a/ingress", "a2a.ingress.update", "a2a", "保存 A2A 入站配置",
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "POST", "/a2a/ingress:enable", "a2a.ingress.enable", "a2a", "启用 A2A 入站服务",
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "POST", "/a2a/ingress:disable", "a2a.ingress.disable", "a2a", "停用 A2A 入站服务",
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "POST", "/a2a/ingress:reload", "a2a.ingress.reload", "a2a", "重载 A2A 入站服务",
        accept_body=True,
    ),
)

_MODELS_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute(
        "GET", "/models", "models.list",
        "models", "模型列表（企业聊天下拉只读）",
    ),
)

_LOCALE_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute(
        "GET", "/locale", "locale.get_conf",
        "locale", "读 preferred_language",
    ),
    WebHttpMappedRoute(
        "PUT", "/locale", "locale.set_conf",
        "locale", "写 preferred_language（body.preferred_language=zh|en）",
        accept_body=True,
    ),
)

_CRON_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute(
        "GET", "/cron/jobs", "cron.job.list",
        "cron", "列定时任务",
        query_keys=_CRON_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/cron/jobs", "cron.job.create",
        "cron", "创建定时任务（body 字段与 RPC params 一致）",
        query_keys=_TENANT_QUERY,
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/cron/jobs/meta", "cron.job.meta",
        "cron", "Cron 元数据（modes/timeout 等）",
    ),
    WebHttpMappedRoute(
        "GET", "/cron/jobs/{id}", "cron.job.get",
        "cron", "获取单个任务",
        path_to_param={"id": "id"},
        query_keys=_CRON_QUERY,
    ),
    WebHttpMappedRoute(
        "PATCH", "/cron/jobs/{id}", "cron.job.update",
        "cron", "更新任务（body.patch 对象，与 RPC params 一致）",
        path_to_param={"id": "id"},
        query_keys=_TENANT_QUERY,
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "DELETE", "/cron/jobs/{id}", "cron.job.delete",
        "cron", "删除任务",
        path_to_param={"id": "id"},
        query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/cron/jobs/{id}/actions/toggle", "cron.job.toggle",
        "cron", "启停任务（body.enabled）",
        path_to_param={"id": "id"},
        query_keys=_TENANT_QUERY,
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "POST", "/cron/jobs/{id}/actions/preview", "cron.job.preview",
        "cron", "预览下次运行（可选 body/query count）",
        path_to_param={"id": "id"},
        query_keys=_CRON_QUERY,
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "POST", "/cron/jobs/{id}/actions/run-now", "cron.job.run_now",
        "cron", "立即执行一次",
        path_to_param={"id": "id"},
        query_keys=_TENANT_QUERY,
        accept_body=True,
    ),
)

_NOTIFICATION_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute(
        "GET", "/notifications", "notification.list",
        "notification", "读当前用户通知（since 补账 / unread_only / unread_count）",
        query_keys=_TENANT_QUERY + ("since", "unread_only", "limit", "before_id"),
    ),
    WebHttpMappedRoute(
        "POST", "/notifications/read", "notification.read",
        "notification", "标记通知已读（body.ids 列表或 body.all）",
        query_keys=_TENANT_QUERY,
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "POST", "/notifications/delete", "notification.delete",
        "notification", "删除通知（body.ids 列表或 body.all 一键清空）",
        query_keys=_TENANT_QUERY,
        accept_body=True,
    ),
)

_IM_HOSTING_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute(
        "GET", "/im/hosting/status", "im.hosting.status",
        "im-hosting", "数字分身通道与轮询状态",
    ),
    WebHttpMappedRoute(
        "GET", "/im/hosting/discover", "im.hosting.discover",
        "im-hosting", "发现近期会话",
        query_keys=("channel_id", "query_count"),
    ),
    WebHttpMappedRoute(
        "GET", "/im/hosting/targets", "im.hosting.targets.list",
        "im-hosting", "托管会话列表",
        query_keys=("channel_id",),
    ),
    WebHttpMappedRoute(
        "POST", "/im/hosting/targets", "im.hosting.targets.add",
        "im-hosting", "手选加入托管",
        accept_body=True,
        created=True,
    ),
    WebHttpMappedRoute(
        "PATCH", "/im/hosting/targets/{id}", "im.hosting.targets.patch",
        "im-hosting", "改托管开关或覆盖字段",
        path_to_param={"id": "id"},
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "DELETE", "/im/hosting/targets/{id}", "im.hosting.targets.delete",
        "im-hosting", "移除托管会话",
        path_to_param={"id": "id"},
    ),
    WebHttpMappedRoute(
        "GET", "/im/hosting/policy", "im.hosting.policy.get",
        "im-hosting", "读全局托管策略",
    ),
    WebHttpMappedRoute(
        "PATCH", "/im/hosting/policy", "im.hosting.policy.patch",
        "im-hosting", "改全局托管策略",
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "POST", "/im/hosting/actions/poll-now", "im.hosting.poll_now",
        "im-hosting", "立即拉一轮",
    ),
    WebHttpMappedRoute(
        "GET", "/im/hosting/targets/{id}/history", "im.hosting.history",
        "im-hosting", "托管代回 history",
        path_to_param={"id": "id"},
    ),
    WebHttpMappedRoute(
        "POST", "/im/hosting/login/start", "im.hosting.login.start",
        "im-hosting", "发起渠道关联（应用配置+设备码授权）",
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "GET", "/im/hosting/login/status", "im.hosting.login.status",
        "im-hosting", "查询渠道关联会话状态",
        query_keys=("channel_id",),
    ),
)

# ---------------------------------------------------------------------------
# settings — a4p.* (enterprise HTTP User Authorizer; WS methods already exist)
# ---------------------------------------------------------------------------
_A4P_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute(
        "GET", "/a4p/config", "a4p.config.get",
        "a4p", "读取 A4P 配置",
        query_keys=("session_id",),
    ),
    WebHttpMappedRoute(
        "PUT", "/a4p/config", "a4p.config.update",
        "a4p", "更新 A4P 配置",
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "GET", "/a4p/authorization/pending", "a4p.authorization.pending",
        "a4p", "查询待授权请求",
        query_keys=("session_id",),
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/a4p/authorization/actions/complete", "a4p.authorization.complete",
        "a4p", "完成 A4P 授权",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/a4p/authorization/actions/reject", "a4p.authorization.reject",
        "a4p", "拒绝 A4P 授权",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/a4p/authorization/actions/reprepare", "a4p.authorization.reprepare",
        "a4p", "调整 A4P 授权范围",
        accept_body=True,
        bind_session_param=True,
    ),
)

SETTINGS_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    *_CONFIG_ROUTES,
    *_A2A_INGRESS_ROUTES,
    *_MODELS_ROUTES,
    *_LOCALE_ROUTES,
    *_CRON_ROUTES,
    *_NOTIFICATION_ROUTES,
    *_IM_HOSTING_ROUTES,
    *_A4P_ROUTES,
)

# ---------------------------------------------------------------------------
# workspace — permissions.* (browser settings / avatar; not Claw Manager REST)
# ---------------------------------------------------------------------------
_PERMISSIONS_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute(
        "GET", "/permissions/owner-scopes", "permissions.owner_scopes.get",
        "permissions", "数字分身 owner_scopes",
    ),
    WebHttpMappedRoute(
        "PUT", "/permissions/owner-scopes", "permissions.owner_scopes.set",
        "permissions", "写入 owner_scopes",
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "GET", "/permissions/tools", "permissions.tools.get",
        "permissions", "工具级 allow/ask/deny",
    ),
    WebHttpMappedRoute(
        "PUT", "/permissions/tools", "permissions.tools.set",
        "permissions", "整表替换 permissions.tools",
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "POST", "/permissions/tools/actions/update", "permissions.tools.update",
        "permissions", "更新单条工具级别（body.tool + level；适合含特殊字符的工具名）",
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "PATCH", "/permissions/tools/{tool}", "permissions.tools.update",
        "permissions", "更新单条工具级别",
        path_to_param={"tool": "tool"},
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "DELETE", "/permissions/tools/{tool}", "permissions.tools.delete",
        "permissions", "删除单条工具级别",
        path_to_param={"tool": "tool"},
    ),
    WebHttpMappedRoute(
        "GET", "/permissions/rules", "permissions.rules.get",
        "permissions", "列出参数级规则",
    ),
    WebHttpMappedRoute(
        "POST", "/permissions/rules", "permissions.rules.create",
        "permissions", "创建规则（body.rule）",
        accept_body=True,
        created=True,
    ),
    WebHttpMappedRoute(
        "PATCH", "/permissions/rules/{id}", "permissions.rules.update",
        "permissions", "更新规则（body.patch）",
        path_to_param={"id": "id"},
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "DELETE", "/permissions/rules/{id}", "permissions.rules.delete",
        "permissions", "删除规则",
        path_to_param={"id": "id"},
    ),
    WebHttpMappedRoute(
        "GET", "/permissions/approval-overrides", "permissions.approval_overrides.get",
        "permissions", "列出「总是允许」覆盖项",
    ),
    WebHttpMappedRoute(
        "DELETE", "/permissions/approval-overrides/{id}",
        "permissions.approval_overrides.delete",
        "permissions", "删除一条覆盖项",
        path_to_param={"id": "id"},
    ),
)

# ---------------------------------------------------------------------------
# workspace — skills.* (static prefixes before /skills/{name})
# ---------------------------------------------------------------------------
_SKILLS_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute(
        "GET", "/skills", "skills.list",
        "skills", "技能列表（个人/本机目录）",
        query_keys=("with_installed", "refresh_marketplaces") + _SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/installed", "skills.installed",
        "skills", "已安装技能",
        query_keys=_SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/enterprise", "skills.enterprise.list",
        "skills", "企业租户已装技能（Gateway 本地表）",
        query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/enterprise/actions/install", "skills.enterprise.install",
        "skills", "企业租户安装",
        query_keys=_TENANT_QUERY,
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/enterprise/actions/uninstall", "skills.enterprise.uninstall",
        "skills", "企业租户卸载",
        query_keys=_TENANT_QUERY,
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/marketplace", "skills.marketplace.list",
        "skills", "技能市场列表",
        query_keys=_SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/marketplace", "skills.marketplace.add",
        "skills", "添加市场源",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/marketplace/actions/remove", "skills.marketplace.remove",
        "skills", "移除市场源",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/marketplace/actions/toggle", "skills.marketplace.toggle",
        "skills", "启停市场源",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/clawhub/token", "skills.clawhub.get_token",
        "skills", "ClawHub token",
        query_keys=_SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "PUT", "/skills/clawhub/token", "skills.clawhub.set_token",
        "skills", "保存 ClawHub token",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/clawhub/search", "skills.clawhub.search",
        "skills", "搜索 ClawHub（query.q）",
        query_keys=("q", "limit") + _SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/clawhub/actions/search", "skills.clawhub.search",
        "skills", "搜索 ClawHub",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/clawhub/actions/download", "skills.clawhub.download",
        "skills", "从 ClawHub 安装",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/teamskillshub", "skills.teamskillshub.info",
        "skills", "TeamSkills Hub 信息",
        query_keys=_SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/teamskillshub/actions/init", "skills.teamskillshub.init",
        "skills", "TeamSkills Hub 初始化",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/teamskillshub/actions/validate", "skills.teamskillshub.validate",
        "skills", "校验待发布技能",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/teamskillshub/actions/pack", "skills.teamskillshub.pack",
        "skills", "打包技能",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/teamskillshub/actions/search", "skills.teamskillshub.search",
        "skills", "搜索 TeamSkills Hub",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/teamskillshub/actions/install", "skills.teamskillshub.install",
        "skills", "从 TeamSkills Hub 安装",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/teamskillshub/actions/publish", "skills.teamskillshub.publish",
        "skills", "发布到 TeamSkills Hub",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/teamskillshub/actions/delete", "skills.teamskillshub.delete",
        "skills", "删除 TeamSkills Hub 版本",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/sources", "skills.source.providers",
        "skills", "列出已配置技能源",
        query_keys=_TENANT_QUERY + _SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/sources/search", "skills.source.search",
        "skills", "搜索技能源",
        query_keys=("source_id", "q", "page", "page_size") + _TENANT_QUERY + _SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/sources/actions/search", "skills.source.search",
        "skills", "搜索技能源（含扩展筛选）",
        query_keys=_TENANT_QUERY,
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/sources/actions/install", "skills.source.install",
        "skills", "从技能源安装精确版本",
        query_keys=_TENANT_QUERY,
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/updates", "skills.updates.check",
        "skills", "检查已安装技能更新",
        query_keys=("source_id",) + _TENANT_QUERY + _SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/actions/update", "skills.update",
        "skills", "更新已安装技能",
        query_keys=_TENANT_QUERY,
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/enterprise/sources", "skills.enterprise.source.providers",
        "skills", "列出企业技能源",
        query_keys=_TENANT_QUERY + _SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/enterprise/sources/search", "skills.enterprise.source.search",
        "skills", "搜索企业技能源",
        query_keys=("source_id", "q", "page", "page_size") + _TENANT_QUERY + _SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/enterprise/sources/actions/search", "skills.enterprise.source.search",
        "skills", "搜索企业技能源（含扩展筛选）",
        query_keys=_TENANT_QUERY,
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/retrieval/status", "skills.retrieval.status",
        "skills", "技能检索索引状态",
        query_keys=_SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/retrieval/tree", "skills.retrieval.tree",
        "skills", "技能检索树",
        query_keys=_SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/retrieval/actions/index-build", "skills.retrieval.index_build",
        "skills", "构建检索索引",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/retrieval/actions/index-cancel", "skills.retrieval.index_cancel",
        "skills", "取消索引构建",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/retrieval/actions/search", "skills.retrieval.search",
        "skills", "检索技能",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/evolution/status", "skills.evolution.status",
        "skills", "技能进化状态（query: session_id, name）",
        query_keys=_SKILL_NAME_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/evolution", "skills.evolution.get",
        "skills", "当前进化配置（query: session_id, name）",
        query_keys=_SKILL_NAME_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "PUT", "/skills/evolution", "skills.evolution.save",
        "skills", "保存进化配置",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/evolution/archives", "skills.evolution.archives",
        "skills", "进化归档（query: session_id, name）",
        query_keys=_SKILL_NAME_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/evolution/actions/rollback", "skills.evolution.rollback",
        "skills", "进化回滚",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/evolution/actions/rebuild", "skills.evolution.rebuild",
        "skills", "重建进化产物",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/skillnet/actions/search", "skills.skillnet.search",
        "skills", "SkillNet 搜索",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/skillnet/actions/install", "skills.skillnet.install",
        "skills", "SkillNet 安装",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/skillnet/install-status", "skills.skillnet.install_status",
        "skills", "SkillNet 安装状态（query: session_id, install_id）",
        query_keys=_SKILLNET_INSTALL_STATUS_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/skillnet/actions/evaluate", "skills.skillnet.evaluate",
        "skills", "SkillNet 评估",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/online-search/actions/search", "skills.online_search.search",
        "skills", "在线搜索技能",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/actions/install", "skills.install",
        "skills", "安装技能（body.spec）",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/actions/uninstall", "skills.uninstall",
        "skills", "卸载技能（body.name）",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/actions/toggle", "skills.toggle",
        "skills", "启用/停用技能",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/actions/import-local", "skills.import_local",
        "skills", "从本地路径导入",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/actions/import-upload", "skills.import_upload",
        "skills", "上传 .zip 技能包并安装",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/actions/upload-stage", "skills.upload.stage",
        "skills", "企业版：暂存上传包并返回签名描述符",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/skills/actions/upload-finalize", "skills.upload.finalize",
        "skills", "企业版：按审批结果安装暂存包",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/{name}/files", "skills.files.list",
        "skills", "技能文件列表（工作副本）",
        path_to_param={"name": "name"},
        query_keys=_SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/{name}/files/content", "skills.files.get",
        "skills", "技能文件预览（工作副本）",
        path_to_param={"name": "name"},
        query_keys=("path",) + _SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/{name}/versions", "skills.versions.list",
        "skills", "技能本地版本列表",
        path_to_param={"name": "name"},
        query_keys=_SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/skills/{name}", "skills.get",
        "skills", "技能详情",
        path_to_param={"name": "name"},
        query_keys=("origin",) + _SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
)

# ---------------------------------------------------------------------------
# workspace — harness.* (packages on local workspace; Manager does not push these)
# ---------------------------------------------------------------------------
_HARNESS_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute(
        "GET", "/harness/packages", "harness.packages",
        "harness", "列出 harness 包",
        query_keys=_SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/harness/packages/actions/scan", "harness.packages.scan",
        "harness", "扫描并刷新包列表",
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/harness/packages/actions/import", "harness.import",
        "harness", "导入 zip（JSON file_content=base64；multipart 见专用入口）",
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "POST", "/harness/packages/{package_id}/actions/activate", "harness.activate",
        "harness", "激活包",
        path_to_param={"package_id": "package_id"},
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/harness/packages/{package_id}/actions/deactivate", "harness.deactivate",
        "harness", "停用包",
        path_to_param={"package_id": "package_id"},
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/harness/packages/{package_id}/export", "harness.export",
        "harness", "导出包（返回 download_url / token，文件走既有 HTTP 下载）",
        path_to_param={"package_id": "package_id"},
        query_keys=_SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "DELETE", "/harness/packages/{package_id}", "harness.delete",
        "harness", "删除包",
        path_to_param={"package_id": "package_id"},
        query_keys=_SKILL_SESSION_QUERY,
        bind_session_param=True,
    ),
)

_PROJECT_QUERY = ("filter", "work_mode", "include_hidden", "limit", "cron_id")

# 会话归档/恢复/归档列表（企业版 HTTP 默认传输；WebSocket 仍走 register_method）
_SESSION_LIFECYCLE_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute(
        "POST", "/sessions/{session_id}/actions/selection", "session.selection.set",
        "sessions", "持久化会话模型选择（body.model_selection）",
        path_to_param={"session_id": "session_id"},
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "GET", "/sessions/{session_id}/prompt-suggestions", "prompt_suggestion.get",
        "sessions", "读当前会话输入框推荐词",
        path_to_param={"session_id": "session_id"},
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/sessions/{session_id}/prompt-suggestions/events", "prompt_suggestion.event",
        "sessions", "上报推荐词展示/采纳/忽略",
        path_to_param={"session_id": "session_id"},
        accept_body=True,
        bind_session_param=True,
    ),
    # 企业 HTTP：缺这些行时 ChatPanel / 设置页会在客户端直接 METHOD_NOT_FOUND。
    WebHttpMappedRoute(
        "GET", "/sessions/{session_id}/topic-starters", "topic_starters.get",
        "sessions", "读当前会话话题推荐卡片",
        path_to_param={"session_id": "session_id"},
        bind_session_param=True,
        query_keys=("visit_id", "slate_id", "context_scope", "work_mode"),
    ),
    WebHttpMappedRoute(
        "POST", "/sessions/{session_id}/topic-starters/events", "topic_starters.event",
        "sessions", "上报话题推荐展示/点击/忽略等事件",
        path_to_param={"session_id": "session_id"},
        accept_body=True,
        bind_session_param=True,
    ),
    # SwarmFlow 运行控制（详情面板任务进度的暂停/恢复/停止）：企业 HTTP 传输的
    # 北向入口，缺行时前端请求 404，控制到不了 AgentServer。南向 rest_map 已有
    # 同 method 三行（gateway→AgentServer 组装），北向必须成对提供。
    WebHttpMappedRoute(
        "POST", "/sessions/{session_id}/swarmflow/actions/pause", "swarmflow.pause",
        "sessions", "暂停 swarmflow 运行（body.run_id）",
        path_to_param={"session_id": "session_id"},
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/sessions/{session_id}/swarmflow/actions/resume", "swarmflow.resume",
        "sessions", "恢复暂停的 swarmflow 运行（body.run_id）",
        path_to_param={"session_id": "session_id"},
        accept_body=True,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "POST", "/sessions/{session_id}/swarmflow/actions/stop", "swarmflow.stop",
        "sessions", "停止 swarmflow 运行（body.run_id）",
        path_to_param={"session_id": "session_id"},
        accept_body=True,
        bind_session_param=True,
    ),
    # 不挂 status / select_model：那是个人版「话题专用模型」设置（含 api_key 回显），
    # 企业版模型走 Manager 模板 template_id；个人版仍走 WebSocket 同名 RPC。
    WebHttpMappedRoute(
        "POST", "/sessions/actions/archive", "session.archive",
        "sessions", "归档会话（body.session_ids）",
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "POST", "/sessions/actions/unarchive", "session.unarchive",
        "sessions", "取消归档（body.session_ids）",
        accept_body=True,
    ),
    WebHttpMappedRoute(
        # 勿用 /sessions/archived：会与 core 的 /sessions/{session_id} 抢路由。
        "GET", "/archived-sessions", "session.archived.list",
        "sessions", "归档会话列表",
        query_keys=("work_mode", "project_id", "keyword", "limit", "offset"),
    ),
    WebHttpMappedRoute(
        "POST", "/projects/{project_id}/sessions/actions/archive",
        "project.sessions.archive",
        "projects", "项目下批量归档会话",
        path_to_param={"project_id": "project_id"},
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "POST", "/projects/{project_id}/sessions/actions/delete-archived",
        "project.sessions.delete_archived",
        "projects", "项目下批量删除已归档会话",
        path_to_param={"project_id": "project_id"},
        accept_body=True,
    ),
)

_PROJECT_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute(
        "GET", "/projects", "project.list",
        "projects", "列出项目（含默认项目与统计）",
        query_keys=_PROJECT_QUERY,
    ),
    WebHttpMappedRoute(
        "GET", "/projects/pinned-sessions", "project.pinned_sessions",
        "projects", "全部置顶会话",
    ),
    WebHttpMappedRoute(
        "GET", "/projects/{project_id}", "project.info",
        "projects", "项目详情（统计口径同 project.list）",
        path_to_param={"project_id": "project_id"},
    ),
    WebHttpMappedRoute(
        "GET", "/projects/{project_id}/sessions", "project.get_sessions",
        "projects", "项目下非置顶普通会话列表",
        path_to_param={"project_id": "project_id"},
        query_keys=("limit",),
    ),
    WebHttpMappedRoute(
        "GET", "/projects/{project_id}/cron-sessions", "project.get_cron_sessions",
        "projects", "项目下定时任务触发会话列表",
        path_to_param={"project_id": "project_id"},
        query_keys=("cron_id",),
    ),
    WebHttpMappedRoute(
        "POST", "/projects", "project.create",
        "projects", "创建项目（name/project_dir/work_mode 均可选）",
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "POST", "/projects/actions/restore", "project.restore",
        "projects", "恢复已软删除的项目（body.project_id）",
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "PATCH", "/projects/{project_id}", "project.rename",
        "projects", "重命名项目（body.name）",
        path_to_param={"project_id": "project_id"},
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "POST", "/projects/{project_id}/actions/pin", "project.pin",
        "projects", "置顶/取消置顶项目（body.pinned）",
        path_to_param={"project_id": "project_id"},
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "DELETE", "/projects/{project_id}", "project.remove",
        "projects", "移除项目（软删除）",
        path_to_param={"project_id": "project_id"},
    ),
)

WORKSPACE_FILE_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute(
        "POST", "/sessions/{session_id}/media", "media.persist", "files",
        "保存会话图片", accept_body=True, bind_session_param=True,
        path_to_param={"session_id": "session_id"},
    ),
    WebHttpMappedRoute(
        "DELETE", "/sessions/{session_id}/media", "media.discard", "files",
        "删除未发送附件", accept_body=True, bind_session_param=True,
        path_to_param={"session_id": "session_id"},
    ),
    WebHttpMappedRoute(
        "GET", "/sessions/{session_id}/assets", "session.assets.list", "files",
        "列会话素材", bind_session_param=True,
        path_to_param={"session_id": "session_id"},
    ),
    WebHttpMappedRoute(
        "POST", "/sessions/{session_id}/assets", "session.assets.register", "files",
        "登记会话素材", accept_body=True, bind_session_param=True,
        path_to_param={"session_id": "session_id"},
    ),
    WebHttpMappedRoute(
        "PATCH", "/sessions/{session_id}/assets/{asset_id}", "session.assets.rename", "files",
        "重命名会话素材", accept_body=True, bind_session_param=True,
        path_to_param={"session_id": "session_id", "asset_id": "asset_id"},
    ),
    WebHttpMappedRoute(
        "POST", "/sessions/{session_id}/documents", "document.persist", "files",
        "保存会话文档", accept_body=True, bind_session_param=True,
        path_to_param={"session_id": "session_id"},
    ),
    WebHttpMappedRoute(
        "GET", "/documents/formats", "document.formats", "files", "读取禁止上传的格式",
    ),
    WebHttpMappedRoute(
        "POST", "/sessions/{session_id}/files/import", "file.import_url", "files",
        "导入对象存储附件", accept_body=True, bind_session_param=True,
        path_to_param={"session_id": "session_id"},
    ),
    WebHttpMappedRoute(
        "GET", "/workspace/tree", "workspace.tree", "workspace",
        "列工作区目录（相对租户根；含 zone / deletable）",
        query_keys=("relative_path",) + _TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "GET", "/workspace/usage", "workspace.usage", "workspace",
        "查询本人工作区用量与配额状态",
        query_keys=("session_id", "force_refresh") + _TENANT_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "DELETE", "/workspace/entries", "workspace.entries.delete", "workspace",
        "删除可清理文件或目录（body.relative_paths）",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "GET", "/workspace/preview", "workspace.preview", "workspace",
        "预览文件正文（二进制 content=null；目录 400）",
        query_keys=("relative_path", "max_bytes") + _TENANT_QUERY,
    ),
    # workspace.download 成功返回文件流，不能走 mapped 一元 JSON；
    # 见 agent_gateway.channel_manager.web.http_routes.workspace 的专用挂载。
)

# Connector marketplace (enterprise HTTP northbound; aligns with pod_rest_map).
_MCP_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute(
        "POST", "/mcp/actions/list", "mcp.list",
        "mcp", "连接器广场 / 我的列表",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/mcp/actions/sources-providers", "mcp.sources.providers",
        "mcp", "连接器远端源列表",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/mcp/actions/show", "mcp.show",
        "mcp", "连接器详情",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/mcp/actions/install", "mcp.install",
        "mcp", "安装 Hub 连接器",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/mcp/actions/uninstall", "mcp.uninstall",
        "mcp", "卸载 Hub 连接器",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/mcp/actions/connect", "mcp.connect",
        "mcp", "连接 MCP",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/mcp/actions/wait-auth", "mcp.wait_auth",
        "mcp", "等待 MCP 授权完成",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/mcp/actions/cancel-connect", "mcp.cancel_connect",
        "mcp", "取消 MCP 连接",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/mcp/actions/disconnect", "mcp.disconnect",
        "mcp", "断开 MCP",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/mcp/actions/register-custom", "mcp.register_custom",
        "mcp", "注册自定义 MCP",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/mcp/actions/delete-custom", "mcp.delete_custom",
        "mcp", "删除自定义 MCP",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/mcp/actions/import-local", "mcp.import_local",
        "mcp", "导入本地 MCP 包",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/mcp/actions/save-credentials", "mcp.save_credentials",
        "mcp", "保存 MCP 凭证",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
)

# 统一资产导入导出（专家/专家团/技能等）：包体经 /file-api/assets/upload-temp
# 上传、/file-api/download 短效链接下载；此处只挂控制面 RPC。
# HTTP 北向仅企业版挂载（mapped_routes_for_edition + _ENTERPRISE_HTTP_ONLY_ASSET_METHODS）；
# 与 ENTERPRISE_TEAM_CONTROL_METHODS 分离（资产传输方法不进 team 控制面集合）。
# assets.stage_local 有意不挂：HTTP 北向不暴露本机路径暂存。
_ENTERPRISE_HTTP_ONLY_ASSET_METHODS = frozenset({
    "assets.export",
    "assets.import",
})
_ASSET_TRANSFER_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute(
        "POST", "/assets/export", "assets.export",
        "assets", "导出资产包（返回短效 download_url）",
        accept_body=True,
    ),
    WebHttpMappedRoute(
        "POST", "/assets/import", "assets.import",
        "assets", "从受控暂存导入资产包",
        accept_body=True,
    ),
)

WORKSPACE_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    *_PERMISSIONS_ROUTES,
    *_SESSION_LIFECYCLE_ROUTES,
    *_PROJECT_ROUTES,
    *_SKILLS_ROUTES,
    *_MCP_ROUTES,
    *_HARNESS_ROUTES,
    *WORKSPACE_FILE_ROUTES,
    *_ASSET_TRANSFER_ROUTES,
)

_TEAM_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute(
        "GET", "/teams/templates", "team.templates.list",
        "team", "列出团队模板",
        query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "GET", "/teams/bindings", "team.bindings.list",
        "team", "列出团队绑定",
        query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/teams/bindings", "team.binding.create",
        "team", "创建团队绑定",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/teams/bindings/actions/generate", "team.binding.generate",
        "team", "生成团队绑定",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/teams/actions/bind-session", "team.session.bind",
        "team", "将会话绑定到团队",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "GET", "/teams/lookup", "team.get",
        "team", "按 team_id / session_id / team_name 查询团队",
        query_keys=("team_id", "session_id", "team_name") + _TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/teams/actions/stop", "team.stop",
        "team", "停止团队",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "GET", "/teams/memberships", "team.members.list",
        "team", "列出团队成员",
        query_keys=("team_id", "session_id", "team_name") + _TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/teams/memberships/actions/join", "team.member.join",
        "team", "加入团队",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "POST", "/teams/memberships/actions/leave", "team.member.leave",
        "team", "离开团队",
        accept_body=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "GET", "/teams/quota", "team.quota.get",
        "team", "查询本人团队配额",
        query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "GET", "/sessions/{session_id}/team/history", "team.history.get",
        "team", "读取团队面板历史",
        path_to_param={"session_id": "session_id"},
        query_keys=("cursor", "limit", "max_bytes", "member_name") + _TENANT_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/sessions/{session_id}/team/snapshot", "team.snapshot",
        "team", "读取团队快照",
        path_to_param={"session_id": "session_id"},
        query_keys=("team_name",) + _TENANT_QUERY,
        bind_session_param=True,
    ),
    WebHttpMappedRoute(
        "GET", "/teams", "team.list",
        "team", "列出本人团队",
        query_keys=("include_deleted", "session_id") + _TENANT_QUERY,
        bind_session_param=False,
    ),
    WebHttpMappedRoute(
        "POST", "/teams", "team.create",
        "team", "创建团队",
        accept_body=True, created=True, query_keys=_TENANT_QUERY,
    ),
    WebHttpMappedRoute(
        "DELETE", "/teams/{team_name}", "team.delete",
        "team", "删除团队",
        accept_body=True,
        path_to_param={"team_name": "team_name"},
        query_keys=_TENANT_QUERY,
    ),
)

_ASSET_PUBLISH_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    WebHttpMappedRoute("GET", "/marketplace/auth-mode", "marketplace.auth_mode", "marketplace", "发布鉴权模式"),
    *(
        WebHttpMappedRoute(
            "POST", ASSET_PUBLISH_PATHS[method], method, "marketplace", summary, accept_body=True,
        )
        for method, summary in (
            ("assets.publish.describe", "读取发布信息"),
            ("assets.publish.prepare", "准备发布包"),
            ("assets.publish.commit", "提交发布"),
            ("assets.publish.status", "查询发布状态"),
            ("assets.publish.records", "查询发布记录"),
            ("assets.publish.local_status", "查询本地发布状态"),
        )
    ),
)


# All table-driven routes. Core chat/session routes stay hand-written in web_http_routes.py.
MAPPED_ROUTES: tuple[WebHttpMappedRoute, ...] = (
    *SETTINGS_ROUTES,
    *WORKSPACE_ROUTES,
    *_TEAM_ROUTES,
    *_ASSET_PUBLISH_ROUTES,
)


def mapped_routes_for_edition(*, enterprise: bool) -> tuple[WebHttpMappedRoute, ...]:
    routes = MAPPED_ROUTES
    if not enterprise:
        hidden = ENTERPRISE_TEAM_CONTROL_METHODS | _ENTERPRISE_HTTP_ONLY_ASSET_METHODS
        return tuple(
            route
            for route in routes
            if route.rpc_method not in hidden
        )
    from agent_gateway.enterprise.capabilities.experts.http_routes import northbound_routes

    ingress_route_keys = {
        (route.http_method, route.path) for route in _A2A_INGRESS_ROUTES
    }
    return tuple(
        route
        for route in (*MAPPED_ROUTES, *northbound_routes())
        if (route.http_method, route.path) not in ingress_route_keys
    )

# Core routes implemented in web_http_routes.py (hand-written because of SSE / history collect).
CORE_ROUTE_CATALOG: tuple[tuple[str, str, str, str], ...] = (
    ("GET", "/health", "", "探活（非 RPC method）"),
    ("GET", "/connection/status", "connection.status", "Agent 连接状态"),
    ("GET", "/sessions", "session.list", "列会话"),
    ("POST", "/sessions", "session.create", "建会话"),
    ("GET", "/sessions/{session_id}", "session.get_metadata", "会话元数据"),
    ("PATCH", "/sessions/{session_id}", "session.rename|session.pin", "重命名 / 置顶"),
    ("DELETE", "/sessions/{session_id}", "session.delete", "删除会话"),
    ("POST", "/sessions/{session_id}/actions/switch", "session.switch", "切换会话"),
    ("GET", "/sessions/{session_id}/history", "history.get", "JSON；Accept:text/event-stream 时 SSE"),
    ("POST", "/chat/completions", "chat.send", "发消息 SSE（主路径）"),
    ("POST", "/chat/resume", "chat.resume", "恢复中断对话"),
    ("POST", "/chat/{session_id}/actions/interrupt", "chat.interrupt", "中断生成"),
    ("POST", "/chat/{session_id}/actions/user_answer", "chat.user_answer", "回答 Agent 追问"),
    ("POST", "/chat/{session_id}/actions/swarmflow-reply", "chat.swarmflow_reply", "SwarmFlow 人工轮回复"),
)


def validate_mapped_routes(routes: Sequence[WebHttpMappedRoute] | None = None) -> None:
    """Fail fast on duplicate HTTP surfaces (path param names ignored)."""
    seen: set[tuple[str, str]] = set()
    for route in routes if routes is not None else MAPPED_ROUTES:
        key = (route.http_method, _normalize_path_key(route.path))
        if key in seen:
            raise ValueError(f"duplicate Web HTTP route {route.http_method} {route.path}")
        seen.add(key)


def _normalize_path_key(path: str) -> str:
    parts: list[str] = []
    for part in path.split("/"):
        if part.startswith("{") and part.endswith("}"):
            parts.append("{}")
        else:
            parts.append(part)
    return "/".join(parts)


def _catalog_row_from_route(route: WebHttpMappedRoute, *, group: str) -> dict[str, Any]:
    return {
        "http_method": route.http_method,
        "path": f"/api/v1{route.path}",
        "rpc_method": route.rpc_method,
        "group": group,
        "tag": route.tag,
        "summary": route.summary,
        "bind_session_param": route.bind_session_param,
    }


def catalog_entries(
    *,
    include_core: bool = True,
    include_settings: bool = True,
    include_workspace: bool = True,
    routes: Sequence[WebHttpMappedRoute] | None = None,
) -> list[dict[str, Any]]:
    """Machine-readable map for GET /api/v1/catalog and docs generation."""
    route_keys = (
        None
        if routes is None
        else {(route.http_method, route.path) for route in routes}
    )

    def enabled(route: WebHttpMappedRoute) -> bool:
        return route_keys is None or (route.http_method, route.path) in route_keys

    rows: list[dict[str, Any]] = []
    if include_core:
        for http_method, path, rpc_method, note in CORE_ROUTE_CATALOG:
            rows.append({
                "http_method": http_method,
                "path": f"/api/v1{path}",
                "rpc_method": rpc_method or None,
                "group": "core",
                "note": note,
            })
    if include_settings:
        for route in SETTINGS_ROUTES:
            if enabled(route):
                rows.append(_catalog_row_from_route(route, group="settings"))
    if include_workspace:
        for route in WORKSPACE_ROUTES:
            if enabled(route):
                rows.append(_catalog_row_from_route(route, group="workspace"))
    rows.append({
        "http_method": "POST",
        "path": "/api/v1/harness/packages/actions/import-file",
        "rpc_method": "harness.import",
        "group": "workspace",
        "tag": "harness",
        "summary": "multipart 字段 file → harness.import",
        "bind_session_param": False,
    })
    return rows


validate_mapped_routes()
