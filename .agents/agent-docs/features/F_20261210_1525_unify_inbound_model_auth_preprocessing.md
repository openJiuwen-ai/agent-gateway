---
id: F_20261210_1525_unify_inbound_model_auth_preprocessing
title: 收敛入站消息 E2A_MODEL_AUTH_PARAM_KEY 剥离与预处理器成员结构
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [application]
files:
  - agent_gateway/application/inbound.py
  - agent_gateway/app_gateway.py
  - tests/unit_tests/gateway/test_credential_pipeline_contract.py
  - tests/unit_tests/gateway/test_inbound_request_method.py
  - tests/unit_tests/gateway/test_application_assembly_contract.py
  - tests/unit_tests/gateway/test_credential_network_contract.py
  - tests/integration/gateway/test_gateway_message_trace.py
designs: []
design_note: 局部重构入站归一化与 MessagePreprocessor 成员结构，保持外部协议与 CredentialAccess 注入契约不变。
---

# 收敛入站消息 `E2A_MODEL_AUTH_PARAM_KEY` 剥离与预处理器成员结构

## 关联依据

- 设计：无独立设计，属局部实现收敛与防御加固。
- spec：未改变南向协议或公开契约。
- 日期：2026-12-10。
- 实际实施范围：统一 `_normalize_gateway_message` 与 `MessagePreprocessor._prepare` 对客户端 `_model_auth`（`E2A_MODEL_AUTH_PARAM_KEY`）的剥离与审计告警逻辑，避免就地篡改入参 `msg.params`；移除 `MessagePreprocessor` 上的三个冗余函数回调成员（`refresh_credentials`、`normalize`、`inject_work_mode`），收敛为仅持有 `credential_access` 端口并简化生产入口 `app_gateway._run` 与各测试构造。

## 决策归属与关系

在 `F_20261208_1020_remove_message_forward_wrapper` 清理未使用的转发包装器之后，进一步收敛 `agent_gateway/application/inbound.py` 内部关于 `E2A_MODEL_AUTH_PARAM_KEY` 的双重路径与 `MessagePreprocessor` 的成员字段。单进程重构 `P3-A`（`docs/zh/development/gateway-single-baseline.md`）中 `MessagePreprocessor.with_credential_access()` 的注入接缝保持不变。

## 实际实现与开发决策

### 1. 收敛 `E2A_MODEL_AUTH_PARAM_KEY` 剥离职责并消除入参副作用

- 原实现中，`_normalize_gateway_message(msg, apply_model_auth=False)` 完全跳过客户端 `_model_auth` 清理，安全不变量依赖外层调用方（`_prepare`）提前在原 `msg.params` 上执行 `msg.params.pop(...)`；这既导致入参 `msg.params` 被就地修改（与同模块在 `dict(msg.params or {})` 副本上构造新 `Message` 的纯归一化语义不一致），也让任何直接调用 `_normalize_gateway_message(..., apply_model_auth=False)` 的路径留有客户端伪造 `_model_auth` 透传的隐患，同时日志告警文本在 `inbound.py` 与 `auth/passthrough.py` 两处重复。
- 现提取 `_strip_client_model_auth(params)`，在 `_normalize_gateway_message` 复制 `params = dict(msg.params or {})` 之后**无条件执行**并记录告警：
  - `apply_model_auth=False` 仅控制“是否走旧版全局凭据回填”，不再削弱“无条件剥离客户端 `_model_auth`”的安全底线；
  - `apply_model_auth=True` 时，由于副本中的 `_model_auth` 已被剥离并告警一次，后续 `passthrough.normalize_model_auth` 不会重复打印第二次告警；
  - `MessagePreprocessor._prepare` 删除对入参 `msg.params` 的原地 `pop`，直接调用 `_normalize_gateway_message(msg, apply_model_auth=False)` 后通过 `credential_access.request_model_auth` 回填服务端凭据。

### 2. `MessagePreprocessor` 成员变量收敛（移除冗余回调字段）

- 原 `MessagePreprocessor` 持有 4 个成员（`refresh_credentials`、`normalize`、`inject_work_mode`、`credential_access`）。前三个回调字段仅源自早期从 `app_gateway.py` 抽离单进程装配时的过渡参数化，在生产路径中从来只指向 `inbound.py` 同模块内的 `_refresh_expired_login_credential`、`_normalize_gateway_message` 与 `_inject_session_work_mode`；且在生产单进程装配（`single.py:run_single`）绑定 `credential_access` 后，`refresh_credentials` 与 `normalize` 更是被完全忽略。
- 结合 PR `!697` 检视意见，核实仓内与下游 `jiuwenswarm` 引用：下游 `jiuwenswarm` 完全不直接引用 `MessagePreprocessor`，仅仓内少量测试为传入哑占位或观测调用顺序而显式传参。
- 采用的方案：移除 `refresh_credentials`、`normalize`、`inject_work_mode` 三个成员变量，`MessagePreprocessor` 仅保留唯一的真正运行时依赖端口 `credential_access: CredentialAccess | None = None`：
  - `credential_access is not None`（生产主路径）时，调用 `_normalize_gateway_message(msg, apply_model_auth=False)` 并通过 `credential_access.request_model_auth` 解析凭据；
  - `credential_access is None`（未绑定回退路径）时，直接调用同模块的 `_refresh_expired_login_credential(msg)` 与 `_normalize_gateway_message(msg)`；
  - `_deliver` 对 `session.create` 直接调用同模块 `_inject_session_work_mode(normalized)`；
  - 相关单测与集成测试统一改为 `MessagePreprocessor()` / `MessagePreprocessor(credential_access=...)`，需要隔离副作用或断言阶段顺序的测试通过 `monkeypatch.setattr(inbound, ...)` 桩化模块级函数。

## 与设计的偏差

无。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-10，入站凭据与装配单测集 | 分支 `codex/unify-inbound-model-auth-20261210`（基于 `0f80abbe0`），Windows Python 3.14.0 | `.venv/Scripts/python.exe -m pytest --no-cov -q -o log_cli=false tests/unit_tests/gateway/test_credential_pipeline_contract.py tests/unit_tests/gateway/test_inbound_request_method.py tests/unit_tests/gateway/test_application_assembly_contract.py tests/unit_tests/gateway/test_credential_network_contract.py tests/unit_tests/gateway/test_local_credential_access.py tests/unit_tests/gateway/test_app_gateway_acp.py tests/unit_tests/gateway/test_acp_forward_unknown_methods.py tests/unit_tests/gateway/test_e2a_proxy.py tests/unit_tests/gateway/test_web_mode_forwarding.py` | 173 passed | 无 |
| 2026-12-10，消息链路 trace 集成测试 | 分支 `codex/unify-inbound-model-auth-20261210`（基于 `0f80abbe0`），Windows Python 3.14.0（`opentelemetry-api` 1.41.1） | `.venv/Scripts/python.exe -m pytest --no-cov -q -o log_cli=false tests/integration/gateway/test_gateway_message_trace.py -k "not test_three_provider_wire_acceptance_and_request_isolation"` | 34 passed | 排除的 `test_three_provider_wire_acceptance_and_request_isolation` 因本地环境 `opentelemetry-api==1.41.1` 与用例断言的 `1.45.2` trace flag（`0x02`）版本差异在本地不适用（CI 标准环境已通过）；首次运行首例因冷启动加载 `openjiuwen` 超过 5s 超时，复跑 34 项全部通过。 |

## 验证结论

- 已证明范围：`apply_model_auth=False` 下的客户端 `_model_auth` 剥离与单次告警、原始 `msg.params` 不被原地修改、`MessagePreprocessor` 移除冗余回调成员后在 `credential_access` 绑定与未绑定两条路径上的行为一致性，以及真实本地 Web WS/HTTP 到 StubAgentServer 的凭据透传契约均已通过测试验证。
- 未覆盖或未通过的承诺：集成测试文件中依赖 OpenTelemetry 1.45.2 random trace flag 的用例在当前本地 1.41.1 环境未执行，交由远端门禁环境覆盖。
- 可支持的交付判断：满足入站 `E2A_MODEL_AUTH_PARAM_KEY` 处理收敛与 `MessagePreprocessor` 成员精简的验收预期。

### 覆盖与资料同步

- 已盘点并核对 `agent_gateway/application/`、`agent_gateway/auth/`、`agent_gateway/app_gateway.py` 及仓内全部引用 `MessagePreprocessor` / `_normalize_gateway_message` 的单测与集成测试，同时核对了下游 `jiuwenswarm` 对兼容导入符号的使用。
- 公开协议与架构基线文档（`docs/zh/development/gateway-single-baseline.md`）所述契约未发生变化，无需改动用户文档。

## 已知遗留

无。
