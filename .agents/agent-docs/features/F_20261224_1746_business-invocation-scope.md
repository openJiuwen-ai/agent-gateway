---
id: F_20261224_1746_business-invocation-scope
title: V2 业务调用作用域与流登记解耦
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/extensions_v2]
files: [agent_gateway/extensions_v2/_business_invocation.py, agent_gateway/extensions_v2/business_runtime.py, agent_gateway/extensions_v2/business_streams.py, tests/unit_tests/gateway/extensions_v2/test_business_runtime.py, tests/unit_tests/gateway/extensions_v2/test_business_streams.py]
designs: []
design_note: 单模块内部依赖方向调整，沿用既有业务事件、Ops 与流生命周期契约，无独立设计。
---

# V2 业务调用作用域与流登记解耦

## 依据与决策

`southbound/client.py::_execute_dispatch_native` 用 `wrap_stream` 包装流式结果。原先包装器要从
`business_runtime` 取当前调用、判断是否有效并写入流列表，而调度器退出时又从 `business_streams`
取清理函数。两个局部导入隐藏了循环依赖，独立包装流也会加载事件调度器。

本次将业务调用唯一的 `ContextVar`、`Invocation`、调用失效与流登记放到只依赖标准库的 `_business_invocation`。
`business_runtime` 保留 `Invocation` 和 `current_invocation` 的导入路径，仍负责校验和调度。
`business_streams` 不再依赖调度器，仍负责保留结果流及其传递依赖、逆序关闭其余流并清空列表。
失效必须早于异步清理，恢复外层调用必须晚于清理；继承旧上下文的子任务不能再向已结束的调用登记流。
不新增流注册表，也不改变 `_Activation.hold_result` 对包释放时机的控制。

这是对共享调用状态归属的新决定，不替代 [消息规范化事件](F_20261211_1715_gateway_message_normalize_event.md)
的输入校验与单次执行约束。核对了 [扩展运行时不变量 11–13](../../../agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md)、
[传输事件及 Ops](../../../agent_gateway/extensions_v2/docs/specs/S_12_gateway-transport-events-and-ops.md)
和 [静态南向单次派发](../specs/southbound/S_03_static-client.md)。本次未改变公开接口、事件形态或 spec。

## 验证与限制

2026-12-24，Windows、仓库 `.venv` Python 3.14.0，基线 `ea83c6f379d9` 与本记录同提交的候选。
通过 `PYTHONPATH` 加载 `pyproject.toml` 钉住的 agent-core `c08d6f8a53d4`、agent-protocol `3d70ab8a9c77`、
agent-runtime `a359e1eacacd`。以下 pytest 均用 `python -m pytest -q --no-cov -o log_cli=false`。

| 验证入口 | 结果与证据 |
| --- | --- |
| `tests/unit_tests/gateway/extensions_v2/test_business_{runtime,streams}.py` | 同一套用例加载基线实现 59 通过，仅独立消费流后不应加载调度器的新增断言失败；候选 60 通过。覆盖真实扩展加载、事件流与文件流、替换、提前关闭、清理取消恢复外层调用和延迟创建流。 |
| 独立进程与并发对照 | 包装前两版均未加载 `business_runtime`，包装后只有基线加载。禁用扩展，64 个 `gateway.southbound_dispatch` 调用各建一个丢弃流，在 `asyncio.Barrier(64)` 后各返回另一个流。两版均有 64 个独立调用，丢弃流在返回前关闭，结果流消费后再 `aclose` 不重复关闭，最终列表均为空。 |
| 下列 17 个关联单测文件 | 基线和候选首轮各 436 通过、10 失败、1 跳过，参数波动见下文。 |
| `tests/integration/gateway/test_{enterprise_static_network,gateway_message_trace}.py` | 67 通过，覆盖本地网络和消息追踪。 |
| `st_test/testcases_gateway/test_gateway_{stream,proxy_unary}.py` | 4 通过，使用候选网关进程与本地模拟上游。 |
| `scripts/check_no_jiuwenswarm_import.py --include-tests --baseline <基线快照>` | 7 处基线命中，新增 0 处。 |

关联单测位于 `tests/unit_tests/gateway/`，按文件名省略 `test_` 与 `.py`：

- `extensions_v2/` 下的 `business_models`、`gateway_message_normalize`、`resource_queries`、`gateway_extension_runtime_lifecycle`、`handler_ops_builder`、`gateway_file_transfer`、`gateway_request`、`gateway_transport_events`。
- 同级 `business_southbound_dispatch`、`static_southbound_client`、`protocol_runtime_import_contract`、`protocol_runtime_business_boundaries`、`message_normalize_boundary`、`im_message_normalize_boundary`、`ag_ui_normalize_boundary`、`inbound_business_method_route`、`web_http_business_identity`。

开发中用新增测试发现，生成器上下文管理器退出时写 `__traceback__` 会替换冻结的业务异常，
仅供类型检查的 `ManagedStream` 也使 `get_type_hints(Invocation)` 失败。最终沿用显式 token 与
`finally`、原 `list[Any]` 注解，两版均通过异常对象身份与注解解析测试。

两版均有 7 项 Windows 符号链接权限失败、2 项流式规范化追踪计数断言失败（实际 2、预期 1），
以及文件导入目标变化时 `BAD_REQUEST` 与预期 `TARGET_INACTIVE` 不符的间歇失败。首轮候选为 `reload`，
基线为 `disconnect`；单独复测时基线也出现 `reload` 失败、候选也出现 `disconnect` 失败，两版均有三种参数全通过的轮次。另有 1 项因缺少
wave 4 Gateway Ops 跳过。未修改这些路径。未运行全仓测试、其他 Python 版本或外部 AgentServer 联调。
调用上下文传播、扩展装配或流释放策略变化时需重验上述范围。

## 2026-12-24 补充：调用内的原生身份与准入钩子（!1227）

`business_runtime.py` 在 `invoke_business` 旁提供 `make_identity_verify` 和 `make_native_admission`。
四个入口本来就从这里导入调度函数，WebSocket 仍在握手时导入。按检视意见合并原独立模块和测试，
不把行为放进数据模型，也不把协议状态放进 `Invocation`。本节承接原候选 `F_20261223_0031_native-business-hooks`。

- HTTP、WebSocket、A2A 在解析主体前先核对 provider，再拒绝外部凭据引用。工厂透传拒绝结果，
  拒绝匿名主体，并将已解析主体转换为 `VerifiedEvidence`。缓存由各入口负责，WebSocket 握手被拒后仍可重新解析。
- 准入回退按值比较 intent 和 attributes。HTTP 与 A2A 传入快照，WebSocket 与 IM 传入原映射，
  保留各入口的错误文案。Web Proxy 和 SSH 的回退不检查输入，不复用该工厂。

Windows / Python 3.14，基于 `95fc959d7`，`pytest -q --no-cov -o log_cli=false` 覆盖 `extensions_v2/test_business_{runtime,models,streams}.py`、
四个入口、HTTP 会话绑定、协议业务边界、冷导入、Web Proxy 和 SSH：374 通过。3 项因缺少 wave 4 Gateway Ops 跳过，
与迁移前一致。另在四个入口拦截 `invoke_business`，直接调用传入的 3 个身份服务和 4 个准入回退，
核实重复验证复用主体、变更输入被拒及原地修改属性时的快照差异。未重跑全仓、集成或黑盒测试。
