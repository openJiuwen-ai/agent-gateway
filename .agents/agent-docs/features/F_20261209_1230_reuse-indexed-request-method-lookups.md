---
id: F_20261209_1230_reuse-indexed-request-method-lookups
title: 复用 ReqMethod 值索引优化请求方法查找
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [common, channel_manager/web]
files: [agent_gateway/common/request_method.py, agent_gateway/common/protocol_compat.py, agent_gateway/channel_manager/web/web_connect.py, tests/unit_tests/gateway/test_request_method_parsing.py, tests/unit_tests/gateway/test_web_req_method_routing.py]
designs: []
design_note: 本次仅把重复的请求方法线性扫描替换为 Python Enum 自带的值索引，不改变公开契约、错误语义或动态登记规则，无需独立设计。
---

# 复用 ReqMethod 值索引优化请求方法查找

## 关联依据

- 设计：无独立设计，本次是明确的局部性能重构。
- spec：无公开契约或不变量变化。
- 日期：2026-12-09。
- 实际实施范围：公共请求方法解析、动态方法补齐和 Web 入站方法解析统一改用 `ReqMethod(value)` 的值索引；保留个人版 team 控制面拒绝、动态登记上限、非法值返回 `None` 和未知方法默认透传语义。

## 决策归属与关系

本次是新的局部实现决策，不续写既有设计或 spec。当前仓内没有专门约束请求方法查找数据结构的 spec；实际契约来自 `request_method.py`、`protocol_compat.py`、Web 入站测试和转发可达性测试。

## 上下文与跨边界影响（按需）

Python `Enum` 在构造时使用类内 `_value2member_map_` 完成值到成员的索引查找。`ensure_protocol_member` 注册运行时成员时同步写入该映射，因此通过 `ReqMethod(value)` 既能命中协议包原有成员，也能命中网关或 Web 入站动态补齐的成员。

Web 入站仍在动态登记前执行 `is_dynamic_req_method_denied`，个人版 team 控制面不会因本次优化获得新的解析或转发路径。方法未知时的动态登记配额、名称生成、幂等返回和候选名冲突处理均未改变。

## 实际实现与开发决策

`parse_request_method` 与 `ensure_req_method` 不再遍历 `ReqMethod`；二者先通过 `ReqMethod(value)` 查找，未知值捕获 `TypeError` / `ValueError` 后维持原有 `None` 或动态登记路径。

`WebChannel._parse_req_method` 在 edition 拒绝检查后直接委托 `ensure_req_method`。该 helper 已包含“先查索引、未命中再登记”的完整语义，因此删除 Web 层重复的已知方法预扫描，使已知和未知方法都只走一次索引查找。

## 拒绝的方案

- 不新增手工维护的 `dict[str, ReqMethod]` 缓存：Enum 已维护同语义值索引，额外缓存会引入动态成员注册后的失效问题和第二份真源。
- 不在 Web 层保留线性预扫描：它会重复公共 helper 的查找，并让已知方法继续承担 O(n) 扫描成本。
- 不把方法集合改成每次重建的 `frozenset`：动态成员可继续注册，重建集合仍增加分配与同步成本，不能替代 Enum 的增量值索引。

## 与设计的偏差

无。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-09，目标行为回归 | 分支 `codex/perf-request-method-lookup-20261209`；Python 3.14.0；agent-runtime foundation `70548ece` 源码 | `python -m pytest --no-cov -q tests/unit_tests/gateway/test_request_method_parsing.py tests/unit_tests/gateway/test_web_req_method_routing.py tests/unit_tests/gateway/test_protocol_member_registration.py tests/unit_tests/gateway/test_forward_method_reachability.py` | 28 passed | 无 |
| 2026-12-09，common 单元测试 | 同上 | `python -m pytest --no-cov -q tests/unit_tests/common` | 112 passed, 5 skipped | 5 项为环境相关跳过，不涉及本改动 |
| 2026-12-09，gateway 单元测试（最终 import 提升前的同逻辑候选） | 同上 | `python -m pytest --no-cov -q tests/unit_tests/gateway --ignore=tests/unit_tests/gateway/test_ag_ui.py` | 4772 passed, 40 failed, 31 skipped | 完整 gateway 首次收集因环境缺少 `ag_ui` 中断；排除该文件后仍有 Windows 符号链接/编码、缺失 `ag_ui`、进程与生命周期时序等环境失败。代表性 `test_persistent_web_bindings.py::test_owner_bind_settings_unbind[feishu-app_id-app_secret]` 在干净基线同样因 GBK 解码失败；最终候选已在目标行为回归中重跑并通过 |
| 2026-12-09，语法与差异检查 | 同上 | `python -m py_compile`（5 个变更 Python 文件）；`git diff --check`；目标线性扫描符号搜索 | 编译、diff 与符号残留检查通过 | 仅保留 `ensure_protocol_member` 对通用 `Enum` 去重所需的扫描，不再有目标 `ReqMethod` 线性查找 |
| 2026-12-09，局部微基准 | 同上 | 对 `chat.send` 调用 200000 次；比较 `parse_request_method` 与等价线性枚举扫描，取 5 次重复最小值 | `ReqMethod` 共 540 项；索引路径 0.059s，线性路径 0.230s，约 3.90x 差异 | 仅证明查找路径的局部 CPU 成本，不代表端到端吞吐或延迟收益 |
| 2026-12-09，依赖边界守卫 | 同上 | 在候选与干净基线分别执行 `python scripts/check_no_jiuwenswarm_import.py` | 两侧均报告 `web_method_register/workspace.py` 相同的 6 处既存 import；本次变更文件未新增反向 import | 守卫脚本对既有基线问题返回非零，未把该基线问题归因于本次改动 |

## 验证结论

- 已证明范围：已知方法、动态登记方法、非法/空方法、个人版 edition 拒绝、企业版动态登记和转发可达性均保持原行为。
- 未覆盖或未通过的承诺：`test_ag_ui.py` 未在当前环境运行；排除后的 gateway 全量仍有 40 项环境/平台失败，未能在本机取得全绿结论。
- 可支持的交付判断：目标重构的定向行为、common 回归、编译、差异检查和引用清理均通过；gateway 全量失败已核对为不在本次请求方法查找路径。

## 覆盖与资料同步

已盘点三个生产修改点、五个相关测试文件和请求方法消费者；已理解 Web 入站 edition 闸门、动态配额与动态成员注册链路；已完成定向测试、common 单元测试和静态检查。未修改 spec 或用户文档，因为公开协议、配置和用户可见行为不变。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| `tests/unit_tests/gateway/test_ag_ui.py` 及 gateway 全量中的 40 项失败 | 缺少 `ag_ui` 可选依赖，以及 Windows 符号链接权限、默认 GBK 解码、进程/生命周期时序等既有环境差异 | 目标请求方法文件与相关行为回归全通过；代表性编码失败已在干净基线复现 | 在 CI 规定的 Linux/完整依赖环境运行完整 gateway 单元套件 |
