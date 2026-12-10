---
id: F_20261210_1525_unify_inbound_model_auth_preprocessing
title: 收敛入站消息 E2A_MODEL_AUTH_PARAM_KEY 剥离与预处理器默认装配
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [application]
files:
  - agent_gateway/application/inbound.py
  - agent_gateway/app_gateway.py
  - tests/unit_tests/gateway/test_credential_pipeline_contract.py
designs: []
design_note: 局部重构入站归一化与 MessagePreprocessor 默认成员装配，保持外部协议与注入契约不变。
---

# 收敛入站消息 `E2A_MODEL_AUTH_PARAM_KEY` 剥离与预处理器默认装配

## 关联依据

- 设计：无独立设计，属局部实现收敛与防御加固。
- spec：未改变南向协议或公开契约。
- 日期：2026-12-10。
- 实际实施范围：统一 `_normalize_gateway_message` 与 `MessagePreprocessor._prepare` 对客户端 `_model_auth`（`E2A_MODEL_AUTH_PARAM_KEY`）的剥离与审计告警逻辑，避免就地篡改入参 `msg.params`；为 `MessagePreprocessor` 的历史兼容回调提供默认实现并简化生产入口 `app_gateway._run` 的构造。

## 决策归属与关系

在 `F_20261208_1020_remove_message_forward_wrapper` 清理未使用的转发包装器之后，进一步收敛 `agent_gateway/application/inbound.py` 内部关于 `E2A_MODEL_AUTH_PARAM_KEY` 的双重路径与 `MessagePreprocessor` 成员默认值。单进程重构 `P3-A`（`docs/zh/development/gateway-single-baseline.md`）中 `MessagePreprocessor.with_credential_access()` 的注入接缝及旧位置参数构造保持完全兼容。

## 实际实现与开发决策

### 1. 收敛 `E2A_MODEL_AUTH_PARAM_KEY` 剥离职责并消除入参副作用

- 原实现中，`_normalize_gateway_message(msg, apply_model_auth=False)` 完全跳过客户端 `_model_auth` 清理，安全不变量依赖外层调用方（`_prepare`）提前在原 `msg.params` 上执行 `msg.params.pop(...)`；这既导致入参 `msg.params` 被就地修改（与同模块在 `dict(msg.params or {})` 副本上构造新 `Message` 的纯归一化语义不一致），也让任何直接调用 `_normalize_gateway_message(..., apply_model_auth=False)` 的路径留有客户端伪造 `_model_auth` 透传的隐患，同时日志告警文本在 `inbound.py` 与 `auth/passthrough.py` 两处重复。
- 现提取 `_strip_client_model_auth(params)`，在 `_normalize_gateway_message` 复制 `params = dict(msg.params or {})` 之后**无条件执行**并记录告警：
  - `apply_model_auth=False` 仅控制“是否走旧版全局凭据回填”，不再削弱“无条件剥离客户端 `_model_auth`”的安全底线；
  - `apply_model_auth=True` 时，由于副本中的 `_model_auth` 已被剥离并告警一次，后续 `passthrough.normalize_model_auth` 不会重复打印第二次告警；
  - `MessagePreprocessor._prepare` 删除对入参 `msg.params` 的原地 `pop`，直接调用 `_normalize_gateway_message(msg, apply_model_auth=False)` 后通过 `credential_access.request_model_auth` 回填服务端凭据。

### 2. `MessagePreprocessor` 成员变量设计与默认化

- 原 `MessagePreprocessor` 持有 4 个成员（`refresh_credentials`、`normalize`、`inject_work_mode`、`credential_access`），前三者无默认值，但在生产单进程装配（`single.py:run_single`）绑定 `credential_access` 后，`refresh_credentials` 与 `normalize` 实际被死置忽略，导致 `app_gateway.py` 仍需显式传入永远不会在生产主路径执行的旧回调。
- 拒绝的方案：直接删除 `refresh_credentials` 与 `normalize` 两个字段，或让 `credential_access` 非空时仍调用自定义 `self.normalize`。
  - 不删除字段的原因：`test_application_assembly_contract.py`、`test_inbound_request_method.py`、`test_gateway_message_trace.py` 等既有契约测试通过 3 个位置参数构造未绑定 `credential_access` 的 `MessagePreprocessor` 来验证流水线阶段顺序与路由行为，保留兼容签名可避免无必要的测试面破坏。
  - 不在 `credential_access` 非空时调用 `self.normalize` 的原因：`P3-A` 契约与 `test_credential_pipeline_contract.py` 明确要求一旦绑定 `credential_access`，必须接管归一化与凭据查询，禁止落回旧回调（防止旧 `normalize` 默认夹带全局 `AuthService` 查找）。
- 采用的方案：保留 4 字段顺序与 `frozen=True`，为 `refresh_credentials`、`normalize`、`inject_work_mode` 赋予模块级标准默认实现。生产入口简化为 `MessagePreprocessor()`，随后由 `run_single` 通过 `with_credential_access(services.credential_access)` 绑定显式端口；测试亦可直接 `MessagePreprocessor(credential_access=access)` 构造，不再被迫传入占位的哑 lambda。

## 与设计的偏差

无。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-10，入站凭据与装配单测集 | 工作区变更（基于 `b2980664f`），Windows Python 3.14.0 | `.venv/Scripts/python.exe -m pytest --no-cov -q tests/unit_tests/gateway/test_credential_pipeline_contract.py tests/unit_tests/gateway/test_inbound_request_method.py tests/unit_tests/gateway/test_application_assembly_contract.py tests/unit_tests/gateway/test_local_credential_access.py tests/unit_tests/gateway/test_credential_network_contract.py tests/unit_tests/gateway/test_app_gateway_acp.py tests/unit_tests/gateway/test_acp_forward_unknown_methods.py tests/unit_tests/gateway/test_e2a_proxy.py tests/unit_tests/gateway/test_web_mode_forwarding.py` | 173 passed | 无 |
| 2026-12-10，消息链路 trace 集成测试 | 工作区变更（基于 `b2980664f`），Windows Python 3.14.0（`opentelemetry-api` 1.41.1） | `.venv/Scripts/python.exe -m pytest --no-cov -q -o log_cli=false tests/integration/gateway/test_gateway_message_trace.py` | 35 passed, 2 failed | 2 项 `test_three_provider_wire_acceptance_and_request_isolation` 因本地环境 `opentelemetry-api==1.41.1` 与用例断言的 `1.45.2` trace flag（`0x02`）版本差异失败，与本次入站预处理改动无关；35 项经过 `MessagePreprocessor` 的消息流转与 trace 用例全部通过。 |

## 验证结论

- 已证明范围：`apply_model_auth=False` 下的客户端 `_model_auth` 剥离与单次告警、原始 `msg.params` 不被原地修改、`MessagePreprocessor` 默认构造与 `credential_access` 绑定路径，以及真实本地 Web WS/HTTP 到 StubAgentServer 的凭据透传契约均已通过测试验证。
- 未覆盖或未通过的承诺：集成测试文件中 2 项依赖 OpenTelemetry 1.45.2 random trace flag 的用例在当前本地 1.41.1 环境未通过。
- 可支持的交付判断：满足入站 `E2A_MODEL_AUTH_PARAM_KEY` 处理收敛与 `MessagePreprocessor` 成员结构清理的验收预期，未破坏既有兼容入口。

### 覆盖与资料同步

- 已盘点并核对 `agent_gateway/application/`、`agent_gateway/auth/`、`agent_gateway/app_gateway.py` 及仓内全部引用 `MessagePreprocessor` / `_normalize_gateway_message` 的单测与集成测试，同时核对了下游 `jiuwenswarm` 对兼容导入符号的使用。
- 公开协议与架构基线文档（`docs/zh/development/gateway-single-baseline.md`）所述契约未发生变化，无需改动用户文档。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| `MessagePreprocessor` 仍保留 `refresh_credentials` / `normalize` 两个历史回调字段 | 兼容既有契约单测与母仓调用方，避免跨仓/大面积测试签名破坏 | 赋予默认值后生产装配已不再感知这两个历史字段，但在 `credential_access is not None` 时它们仍属于不生效的兼容成员 | 待下游 `jiuwenswarm` 与旧回调测试全部迁移至 `CredentialAccess` 端口后，可将 `MessagePreprocessor` 进一步收敛为仅接收 `credential_access` 与 `inject_work_mode` |
