---
id: F_20261225_1045_managed-router-channel-boundary
title: 应用层桥接渠道能力并解除托管路由反向依赖
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [application, channel_manager, southbound/orchestration/managed, extensions/adx]
files:
  - agent_gateway/application/channel_mount.py
  - agent_gateway/extensions/adx/router_client.py
  - agent_gateway/southbound/orchestration/managed/router.py
  - tests/unit_tests/gateway/test_channel_runtime_binding.py
  - tests/unit_tests/gateway/test_channel_sync.py
  - tests/unit_tests/extensions/test_adx_control_files.py
designs: [D-20261225-1045-managed-router-channel-boundary]
---

# 应用层桥接渠道能力并解除托管路由反向依赖

## 关联依据

- 设计：[解除托管路由对北向渠道实现的依赖](../designs/active/D-20261225-1045-managed-router-channel-boundary/design.md)。
- spec：[ADX 托管客户端规约](../specs/southbound/S_02_adx-managed-client.md)。
- 日期：2026-12-25。
- 实际实施范围：`ManagedRouter` 不再导入北向渠道实现；应用装配层绑定握手认证、连接事件订阅和快照函数；ADX 仅通过窄钩子挂载 Web 容器文件能力。

## 决策归属与关系

本项落实已批准设计，并局部替代 `D-20261210-1341-agentos-auth-revocation` 中“由 `ManagedRouter.set_channel_manager` 装配 Web/TUI 握手认证”的机制。账户吊销、IAM 认证语义和 Web/TUI 认证入口继续有效；新设计只改变能力由谁装配。

## 上下文与跨边界影响

已证实基线中 `ManagedRouter` 直接导入 `ChannelManager`、`ChannelType` 和 Web 渠道快照函数，而 `channel_sync` 又调用南向客户端，形成跨层双向关系。应用层 `channel_mount.py` 中的 `bind_channel_runtime` 是唯一同时了解目标能力、渠道管理器和现有快照规则的装配位置。

连接事件仍由 `ManagedRouter` 消费，因为它需要更新用户连接数和托管实例生命周期；它现在只接收订阅函数。渠道快照内容仍由 `channel_manager.web.channel_sync` 决定，南向只接收注入的选择/合并函数。

## 实际实现与开发决策

- `ManagedRouter.bind_channel_runtime()` 直接接收 `select_snapshot` 与 `merge_snapshot` 两个函数，不新增策略类型或南向模块。初次同步和全局扇出改为调用注入函数；未绑定时初次同步跳过、显式同步返回 `False`。
- 应用层 `bind_channel_runtime()` 并入既有 `application/channel_mount.py`，不新增应用层模块：存在新绑定时先给 Web/TUI 安装认证，再提交订阅函数和快照函数；否则若存在旧 `set_channel_manager()` 则原样调用。新能力优先，避免同时实现两种能力的客户端重复订阅。
- `ChannelMountPlan` 在 `CLIENT_SUBSCRIBED` 前置条件调用统一绑定入口，保持 Web/TUI 注册先于订阅的原始顺序。
- `ManagedRouter` 移除 `ChannelManager` 和 Web 快照函数的直接导入及旧 setter。按 !1311 检视意见，连接预热沿用 `ChannelType.WEB.value` 和 `ChannelType.CLI.value`，不重复定义事件值。
- ADX 不再覆盖旧 setter，提供的 `attach_web_channel()` 只保留容器文件客户端挂载。它是应用层可检测的窄能力，不参与事件订阅或快照函数绑定。

## 与设计的偏差

设计 I-03 写为删除 ADX override，实际删除旧 `set_channel_manager()` 后新增了 `attach_web_channel(channel)` 钩子。原因是旧 ADX setter 除通用绑定外还负责设置 `channel.container_file_client`；该既有行为不能丢失。新钩子不接收渠道管理器、不判断渠道类型，统一绑定仍由应用层完成，因此不改变设计方向和兼容边界。

PR !1311 检视意见要求两个新增模块都不保留：应用层绑定函数从 `channel_client_binding.py` 并入既有 `channel_mount.py`；`channel_snapshot.py` 删除。去掉 `ChannelSnapshotPolicy`、改为 `ManagedRouter.bind_channel_runtime()` 直接接收选择/合并函数是实施选择，理由是应用层装配不必为注入规则再导入南向类型；检视意见只约束不新增文件。设计已按 2026-12-25 修订记录同步 D-02、5.1、5.2、5.3、5.4 与 I-01/I-02；依赖方向、兼容回退和渠道同步行为不变。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25；D-MRB-V-01、V-02、V-06 | 候选工作区；Windows，仓库 `.venv` Python 3.14.0 | `pytest tests/unit_tests/gateway/test_channel_runtime_binding.py --no-cov -q -o log_cli=false` | 6 passed；覆盖新旧客户端、握手认证、策略、挂载入口与源码依赖方向 | 无 |
| 2026-12-25；D-MRB-V-03 | 同上 | `pytest tests/unit_tests/gateway/test_channel_sync.py --no-cov -q -o log_cli=false` | 13 passed；覆盖绑定、未绑定、首次同步、扇出、失败与代次 | 无 |
| 2026-12-25；通道与 ADX 回归 | 同上 | `pytest tests/unit_tests/gateway/test_channel_runtime_binding.py tests/unit_tests/gateway/test_channel_sync.py tests/unit_tests/gateway/test_channel_runtime.py tests/unit_tests/extensions/test_adx_control_files.py tests/unit_tests/extensions/test_agentos_handshake_identity.py --no-cov -q -o log_cli=false` | 117 passed，1 failed | 唯一失败需调用系统 `sh`，当前 Windows 无此命令，未进入候选逻辑 |
| 2026-12-25；D-MRB-V-05 | 同上 | `pytest tests/unit_tests/extensions/test_agentos_router.py --no-cov -q -o log_cli=false`，随后单独重跑两项 TUI 预热用例 | 首轮 267 passed、6 failed；其中 2 项因误用 `"cli"` 代替事件值 `"tui"`，修正后 2 passed；其余 4 failed | 2 项缺上游 `openjiuwen.core.extension.conflicts`，2 项 Windows 无符号链接权限；未作为候选回归 |
| 2026-12-25；D-MRB-V-04 | 同上 | `pytest tests/unit_tests/gateway/test_application_assembly_contract.py::test_partial_protocol_mount_failure_cleans_already_mounted_tui --no-cov -q -o log_cli=false` | 1 passed | 只覆盖挂载失败回收；其他装配由绑定层和 ADX 定向测试覆盖 |
| 2026-12-25；最终相关回归 | 同上 | 上述绑定、同步、通道、ADX、握手、两项 TUI 预热和挂载失败用例合并运行，排除依赖系统 `sh` 的单测 | 120 passed，1 deselected | 被排除用例为本地环境缺少 `sh`，与候选逻辑无关 |
| 2026-12-25；结构守卫 | 同上 | `python scripts/check_no_jiuwenswarm_import.py`；源码扫描 `southbound` 对 `channel_manager` 的导入 | 无新增 `jiuwenswarm` 引用；`southbound` 无 `channel_manager` 导入 | 基线仍保留 6 处 `jiuwenswarm` 引用 |
| 2026-12-25；检视意见修复后定向回归 | PR 分支工作区（`codex/managed-router-channel-boundary`，在 head `12b14a23f` 上按检视意见修改）；Windows，仓库 `.venv` Python 3.14.0 | `pytest tests/unit_tests/gateway/test_channel_runtime_binding.py tests/unit_tests/gateway/test_channel_sync.py tests/unit_tests/extensions/test_adx_control_files.py --no-cov -q -o log_cli=false` | 54 passed，1 failed | 唯一失败为 `test_nonrecursive_mkdir_preserves_filesystem_contract`，需要系统 `sh`，当前 Windows 无此命令 |
| 2026-12-25；检视意见修复后扩展回归 | 同上 | 上述用例加 `tests/unit_tests/gateway/test_channel_runtime.py`、`tests/unit_tests/extensions/test_agentos_handshake_identity.py`、`tests/unit_tests/gateway/test_application_assembly_contract.py`，并 `--deselect` 依赖 `sh` 的用例 | 157 passed，4 failed，1 deselected | 4 项失败均为 `test_service_assembly_preserves_selection_storage_order_and_single_instances`；在未改动的 PR head 上同样失败，原因是 Python 3.14 将 `extensions/agentos/auth_revocation/service.py` 中 `finally` 内 `return` 的 SyntaxWarning 升级为错误，与本次改动无关 |
| 2026-12-25；检视意见修复后结构守卫 | 同上 | 源码扫描 `southbound` 对 `channel_manager` 的导入；`python scripts/check_no_jiuwenswarm_import.py` | `southbound` 无 `channel_manager` 导入；无新增 `jiuwenswarm` 引用 | 基线仍保留 6 处 `jiuwenswarm` 引用 |
| 2026-12-25；恢复枚举后 D-MRB-V-05 | `c1a526b83` 上的修订；Windows，Python 3.14.0 | `pytest tests/unit_tests/extensions/test_agentos_router.py -k 'warm or disconnect or delayed_cleanup or channel_event' --no-cov -o log_cli=false -q` | 35 passed，覆盖 Web/TUI 预热、SSH 不预热、断连和重连清理 | 238 deselected |
| 2026-12-25；恢复枚举后绑定与依赖回归 | 同上，测试进程 PATH 加入 Git for Windows 的 `bin` 目录 | 上述通道与 ADX 回归的五个文件，加 D-MRB-V-04 挂载失败用例和 `tests/unit_tests/extensions/test_southbound_route_contract.py` | 153 passed，包括依赖 `sh` 的文件系统用例；托管路由的渠道导入仅有 `base.ChannelType` | 未运行全仓测试 |

### 可见行为、副作用与证据有效范围

渠道快照请求字段、发送时机、失败计数和配置代次由原有测试验证；ADX 文件路由测试验证 Web 通道仍取得容器文件客户端。绑定层测试从 `ChannelMountPlan` 的真实前置条件进入，并分别验证新路径、旧客户端回退和无能力 no-op。

依赖 `sh` 的用例已在 Windows 上通过，未复测需要符号链接权限的用例。未执行全仓测试和真实 ADX 联调；候选相关接口、渠道挂载顺序或快照规则变化时需要重跑上述验证。

## 验证结论

- 已证明范围：应用层新路径完成认证、订阅与快照函数注入；旧客户端入口保留；未绑定快照函数不发快照；渠道同步、握手认证和预热行为通过定向回归；托管路由仅直接引用渠道类型枚举。
- 未覆盖或未通过的承诺：无已知候选回归未通过；环境相关测试未获得本地通过证据。
- 可支持的交付判断：设计定义的本地行为验证范围已满足，仍需进入只读检视和远端流水线验证。

### 覆盖与资料同步

已盘点并理解应用挂载、渠道同步、ManagedRouter 连接事件和 ADX Web 文件能力四段真实链路；已执行绑定、同步、握手、通道运行时、ADX 文件及挂载失败回归；未执行全仓与真实部署联调。

已更新 `S_02_adx-managed-client`，记录新的装配职责、快照函数注入和旧客户端回退。设计已记录用户批准、检视意见修订并处于实施阶段；本 feature 维护实际实现和证据。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 本地环境缺少符号链接权限及部分上游扩展模块 | 本地 Windows 环境限制，范围外 | 相关基线测试无法在本机完成；不影响本次定向逻辑证据 | 在具备完整依赖和权限的 CI/开发环境运行相邻扩测 |
| `test_application_assembly_contract` 的 4 项装配顺序用例在本机失败 | Python 3.14 将 `auth_revocation/service.py` 中 `finally` 内 `return` 的 SyntaxWarning 升级为错误；未改动的 PR head 上同样失败 | 与本次改动无关；本次未修改该模块及其导入链 | 在目标 Python 版本或修复该语法告警后重跑该文件 |
| 未进行真实 ADX 联调 | 本次只调整装配边界，不改变传输协议 | 实例、WS、快照失败路径由现有单测覆盖 | 发布流水线或 ADX 集成环境运行连接、文件与快照链路 |
