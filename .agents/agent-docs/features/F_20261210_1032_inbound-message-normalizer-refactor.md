---
id: F_20261210_1032_inbound-message-normalizer-refactor
title: MessagePreprocessor 入站消息归一化职责解耦与字段保留收敛
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - application
files:
  - agent_gateway/application/inbound.py
  - agent_gateway/app_gateway.py
  - tests/unit_tests/gateway/test_inbound_request_method.py
  - tests/unit_tests/gateway/test_credential_pipeline_contract.py
  - tests/unit_tests/gateway/test_application_assembly_contract.py
  - tests/unit_tests/gateway/test_credential_network_contract.py
  - tests/integration/gateway/test_gateway_message_trace.py
designs: []
design_note: 日常明确重构，收敛既有入站消息归一化职责与字段保留逻辑，不改变对外协议或新增独立设计。
---

# MessagePreprocessor 入站消息归一化职责解耦与字段保留收敛实施与决策归档

## 关联依据

- 设计：无独立设计；本次为 `agent_gateway/application/inbound.py` 内部职责收敛与等价重构。
- spec：当前无 `application/inbound` 独立 spec，依据现有代码、`docs/zh/reference/gateway-web-api.md` 归一化约定与单元契约测试。
- 日期：2026-12-10。
- 当前实现：`_normalize_gateway_message` 是唯一的消息归一化入口，保留完整 `Message` 字段与 trace。最初的回调拆分与替代原因见下文修订。

## 决策归属与关系

本次为在 `6278020cd`（凭据访问端口隔离）基础上的内部收敛续写，不推翻既有 `CredentialAccess` 端口契约，也保持旧直调入口 `_normalize_gateway_message` 的向后兼容。

## 上下文与跨边界影响

- Web、TUI、ACP 三条转发链路均通过 `MessagePreprocessor`（`forward` 或 `for_channel`）将入站 `Message` 归一化后交给 `ChannelManager.deliver_to_message_handler`。
- 重构前存在两处耦合与遗漏：
  1. `_normalize_gateway_message` 同时承担纯协议改写与隐式本地登录模型凭据挂载（通过 `apply_model_auth` 布尔开关分叉），而 `MessagePreprocessor._prepare` 在绑定 `credential_access` 后绕过 `self.normalize` 硬编码调用 `_normalize_gateway_message(msg, apply_model_auth=False)`。
  2. `_normalize_gateway_message` 手工逐字段构造新 `Message` 时未拷贝 `agent_ref` 等 `Message` 其余字段，导致 Web / TUI 入站已构造的 `agent_ref` 在经过归一化后丢失。

## 实际实现与开发决策

- 提炼纯函数 `normalize_gateway_message(msg)`：仅负责默认 `req_method`、`content -> query`、`CHAT_RESUME -> CHAT_CANCEL(intent="resume")`、`is_stream` 推导、客户端伪造 `_model_auth` 清理以及 `telemetry` trace 继承，不触碰任何凭据服务；对 `Message` 实例使用 `dataclasses.replace` 保留 `agent_ref`、`app_id`、`user_id` 等全部字段，对测试鸭子对象保留构造回退。
- 保留 `_normalize_gateway_message(msg, *, apply_model_auth=True)` 作为兼容包装：内部委托 `normalize_gateway_message`，并在 `apply_model_auth=True` 时调用 `_normalize_model_auth`，兼容既有直调测试与未绑定 `CredentialAccess` 的旧回调路径。
- 统一 `MessagePreprocessor` 的 `normalize` 槽位：
  1. 为 `MessagePreprocessor` 的三个回调字段提供标准默认值，`with_credential_access(access)` 使用 `replace(self, normalize=normalize_gateway_message, credential_access=access)` 将 `normalize` 显式切换为纯协议归一化函数。
  2. `_prepare` 在 `credential_access` 模式下统一调用 `self.normalize(msg)` 并走 `credential_access.request_model_auth` 注入服务端凭据，消除绕过字段的硬编码分支与重复的伪造凭据清理代码（收敛为 `_strip_client_model_auth`）。

## 与设计的偏差

无；没有独立设计可偏离。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-10；入站归一化、凭据管道与装配契约单元测试 | 基于 `origin/develop` (`06f5e37ba`)；Windows；Python 3.14.0 | `.venv/Scripts/python.exe -m pytest --no-cov -q tests/unit_tests/gateway/test_inbound_request_method.py tests/unit_tests/gateway/test_credential_pipeline_contract.py tests/unit_tests/gateway/test_application_assembly_contract.py tests/unit_tests/gateway/test_app_gateway_acp.py tests/unit_tests/gateway/test_acp_forward_unknown_methods.py tests/unit_tests/gateway/test_e2a_proxy.py tests/unit_tests/gateway/test_web_mode_forwarding.py tests/unit_tests/gateway/test_credential_network_contract.py` | 151 passed | 不含黑盒 ST |

### 可见行为、副作用与证据有效范围

- 新增 `test_pure_normalize_gateway_message_preserves_fields_and_strips_client_auth` 与 `test_with_credential_access_switches_normalize_to_pure_normalizer`，验证纯归一化函数不修改调用方原 `msg.params`、剥离客户端伪造 `_model_auth`、保留 `app_id` / `agent_ref` / `user_id`，以及 `with_credential_access` 切换 `normalize` 回调的行为。
- `test_credential_pipeline_contract.py` 与 `test_credential_network_contract.py` 验证 Web / TUI / ACP 三通道及真实本地 WS/HTTP 到 Stub AgentServer 的 `_model_auth` 剥离审计日志、凭据注入、`chat.resume` 改写和 `session.create` work_mode 注入均保持一致。

## 验证结论

- 已证明范围：纯协议归一化与凭据获取职责已解耦，`MessagePreprocessor.normalize` 行为在旧回调模式与 `CredentialAccess` 模式下均一致可控，`Message` 字段不再因手工重建遗漏，相关网关单元测试通过。
- 未覆盖或未通过的承诺：未执行完整集成测试全集与黑盒 ST。
- 可支持的交付判断：满足本次重构范围与兼容性要求。

### 覆盖与资料同步

- 已盘点：`agent_gateway/application/inbound.py`、`agent_gateway/app_gateway.py`、`agent_gateway/application/{single,web,tui_acp}.py` 及全部引用 `_normalize_gateway_message` / `MessagePreprocessor` 的测试。
- 已理解：旧回调路径与 `CredentialAccess` 路径的切换约束、客户端 `_model_auth` 剥离审计要求及 `Message` dataclass 字段契约。
- 已检视：导入隔离（`test_application_import_does_not_initialize_entrypoint`）与 `origin/develop` 最新 `_deliver` 结构的兼容性。
- 已验证：上述入站归一化、凭据管道与装配契约单元测试。

## 已知遗留

无。

## 2026-12-10 修订：统一两种凭据装配方式

在 `b011f82a3` 上复现：通过 `with_credential_access(access)` 装配会选择纯协议回调，但直接构造 `MessagePreprocessor(credential_access=access)` 仍先调用本地凭据包装，再查显式端口。原有测试只覆盖了前一种装配。

- 将回调选择集中到实例初始化。未绑定端口时保留原有 `refresh_credentials` 和可注入的 `normalize`；绑定端口时只用纯协议函数和显式凭据源。保留 `_normalize_gateway_message` 的直调语义，不将所有调用者强制迁到异步凭据接口。
- 显式路径仍清理原消息，避免其他持有者看到伪造凭据；归一化函数返回的 `params` 已是清理后的字典，不再重复检查和清理。协议规则和原消息其余字段不变。
- 验证：Windows、Python 3.14.0，运行上表列出的同一组 8 个 pytest 文件。修复前新增的 Web/TUI/ACP 直接构造场景均因调用本地凭据逻辑而失败；修复后 **152 passed**，包含构造器与后绑定对照，以及旧直调开关两种取值。此次未运行全量测试或黑盒 ST。

### 旧路径的本地凭据注入

`_normalize_model_auth` 只被 `_normalize_gateway_message` 调用，不做协议改写。将其延迟导入、登录会话提取和异常处理并入这个调用方，保留 `auth.passthrough.normalize_model_auth` 作为本地凭据注入入口；显式端口不经过它。未把异常捕获移到公共鉴权函数，避免改变其直接调用语义。

同一环境和 8 个测试文件重跑：**153 passed**。覆盖兼容开关、按登录会话而非对话会话查找凭据，以及本地查询异常时 `forward()` 仍投递且不携带客户端 `_model_auth`。未运行全量测试或黑盒 ST。

## 2026-12-10 修订：处理 PR !687 的四条检视意见

- 转发时，其他代码可能仍持有原消息。旧实现先清原参数，再对副本做相同清理。现由 `_normalize_gateway_message` 选择清理对象：转发时从原参数移除客户端凭据后再复制；仅做协议转换的直调（`apply_model_auth=False`）先复制再清理。协议改写与服务端凭据始终只写副本。
- 删除 `MessagePreprocessor.normalize`、覆盖该字段的 `__post_init__` 和本 PR 引入的同名公开包装入口。构造器和 `with_credential_access` 绑定的端口行为一致，不触发本地查询；未绑定时保留原有刷新和本地凭据逻辑。独立的 `auth.passthrough.normalize_model_auth` 仍保留自身的输入防护。
- 验证范围：PR `7e41c11ce` 合入 `develop` 的 `0dd120a6a` 后加本次工作区改动，Windows / Python 3.14.0。上表 8 个单测文件全部通过（157 项），覆盖单次审计、凭据查询失败继续投递、原消息与副本隔离和投递顺序。
- 追加 `tests/integration/gateway/test_gateway_message_trace.py` 后合计 **192 passed, 2 failed**。失败为三方 trace 的 sampled / unsampled 标志位，未加本轮改动的合并基线同样返回 `01` / `00` 而非预期的 `03` / `02`。本地 OpenTelemetry API / SDK 为 1.41.1，仓库要求 `>=1.45.2,<1.46`；包镜像无法解析，未能在所需版本上复验。未运行全量测试或黑盒 ST。
