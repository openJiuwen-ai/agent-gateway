---
id: F_20261215_2310_builtin_system_plugins
title: Gateway 如何加载内置系统插件和普通系统插件
type: F
author: lizhiyuan
author_email: lizhiyuan65@huawei.com
modules: [agent_gateway/extensions_v2, agent_gateway/common, agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/extension_package_handlers.py
  - agent_gateway/common/extension_conflicts.py
  - agent_gateway/common/extension_packages.py
  - agent_gateway/common/extension_workspace.py
  - agent_gateway/common/system_plugin_recovery.py
  - agent_gateway/extensions_v2/assembly.py
  - agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md
  - agent_gateway/extensions_v2/loader.py
  - agent_gateway/extensions_v2/management/containers.py
  - agent_gateway/extensions_v2/management/install_state.py
  - agent_gateway/extensions_v2/management/registry.py
  - agent_gateway/extensions_v2/runtime.py
  - agent_gateway/extensions_v2/splash_hint.py
  - pyproject.toml
  - uv.lock
  - tests/unit_tests/gateway/extensions_v2/test_extension_workspace.py
  - tests/unit_tests/gateway/extensions_v2/test_gateway_package_management.py
  - tests/unit_tests/gateway/extensions_v2/test_management_sync.py
  - tests/unit_tests/gateway/extensions_v2/test_package_events.py
  - tests/unit_tests/gateway/test_jiuwenswarm_compatibility_contract.py
  - tests/unit_tests/gateway/test_system_plugin_recovery_bundle.py
designs: []
design_note: 沿用 Gateway 扩展运行时规约，在现有加载流程中读取应用准备的安装记录。
---

# Gateway 如何加载内置系统插件和普通系统插件

应用负责把插件文件放到安装目录。**Gateway 读取应用选好的版本和开关，只运行属于 Gateway 的插件。** 这样，应用升级后，Gateway 不需要重新解压内置插件，也不会把用户关掉的普通插件重新打开。

## 启动时怎样选出要运行的插件

Gateway 和 AgentServer 可以分别启动。工作区完成迁移后，Gateway 始终从安装记录读取内置目录、普通插件的版本和开关。能否确认另一个服务的插件已启动，取决于两个服务是否共用运行报告。

```text
Gateway 启动
  ├─ PreparedPackages.bind() 登记内置插件的只读目录，接入普通插件开关
  └─ GatewayPackageManager.load_installed() 加载本次启动选中的插件
       ├─ 有运行报告 → 检查启动冲突，按依赖顺序加载，必要时等待 AgentServer
       ├─ 无运行报告 → 只加载本地依赖已就绪的 Gateway 插件
       └─ record_startup() 记录加载结果，保留用户的开关选择
```

例如，Gateway 插件 A 依赖 AgentServer 的内置插件 B。两个服务共用运行报告时，Gateway 等 B 启动成功且版本满足要求后才加载 A。没有运行报告时，Gateway 无法确认 B 的状态，会跳过 A，其他独立插件照常加载。

## 用户能管理哪些插件

| 场景 | Gateway 的处理 |
| --- | --- |
| 内置系统插件 | 启动时按只读目录加载，参与依赖检查。管理查询不列出它，后台同步也不会把它当作已卸载的普通插件停掉。 |
| 普通系统插件 | 用户切换开关时，更新安装记录中对应的版本，保留包内的 `manifest.json`。加载失败时记下错误，用户原来选择的“开启”仍然保留。 |
| 普通插件和内置插件 ID 相同 | 新安装时提示改名。已有的普通副本保留在磁盘上，查询时显示它的冲突原因。内置副本正常加载，管理页面看不到它。 |

工作区完成迁移后，`system_plugin_install_state.json` 的 `schema_version` 为 `2`。该文件保存用户选择的版本和开关，`extension_install_report.yaml` 记录两个后端的运行结果。尚未迁移的工作区沿用原来的清单和冲突文件。

迁移会保留用户之前关闭的插件。迁移后新上传的普通系统插件默认开启，即使包内写着 `enable: false`。用户之后关闭它，重启时仍然关闭。

### 2026-12-21：Web 如何刷新组合包列表

管理响应含组合包列表时，`_refresh_management_payload()` 只读取一次组合包记录，列表和同一响应中的单个组合包共用这份记录，避免逐条读取时看到不同的成员状态。指定版本时精确匹配，未指定时取该 ID 的最高版本，找不到时保留远端结果。索引仅在本次响应内使用。

`test_management_sync.py` 覆盖多版本、跨请求刷新和空台账。用 50 个组合包的列表对照 `40f23a8a8`，组合包展示阶段的台账读取从 50 次降为 1 次，输出一致。此计数不含独立的操作回执校正。

### 开启失败时，Gateway 怎样处理

- **开关已保存，依赖启动失败。** Gateway 记录加载失败，保留用户选择的“开启”。下次启动会重试。
- **插件已加载，开关保存失败。** Gateway 立即撤销这次加载，清理本次新装的副本。切换版本时会尝试恢复原来运行的版本，用户已有的文件保留。

## 多个进程怎样避免互相覆盖

- 更新安装记录时，Gateway 通过 Core 的 `InstallState.update()` 在锁内读取最新内容，只改本次操作涉及的字段。
- 首次运行时没有安装记录，按空列表处理。已有文件损坏或无法读取时，Gateway 停止本轮同步，避免误停正在运行的插件。
- 检查工作区是否从别处复制而来时，Gateway 读取安装记录和运行报告都使用对应的文件锁。两个服务同时启动时，后拿到迁移锁的服务会重新检查安装记录中的目录。已有服务完成迁移就跳过，保留它刚写入的内置插件和冲突信息。
- 恢复开关时，只用包含插件 ID 和版本的有效记录更新上次启用的版本。损坏的记录保留原样，其他插件可以正常恢复。

### 2026-12-21：同一批管理回执使用同一份安装记录

Web 和本地 CLI 在同步后调用 `adjust_management_reports()` 核对成功回执。原来逐条读取时，另一个宿主可能在两次读取之间切换版本，导致选中的版本与包状态来自不同时间。现在 `selected_snapshot()` 一次读取包、版本偏好和组合包成员关系，单包查询也使用相同的选择规则。下一批重新读取，不跨请求缓存。组合包有多个版本时，仍不根据缺少版本号的回执推断卸载失败。

`test_package_events.py` 模拟两次读取间切换版本，验证批内结果一致、下一批可见新选择，没有待核对的包时不读文件。用 50 个独立 Gateway 包的成功回执对照 `40f23a8a8`，回执校正的台账读取从 200 次降为 1 次，静态台账下输出相同。

## 验证范围

回归测试覆盖并发迁移、部分记录损坏、新旧工作区的上传行为，以及有无运行报告时的版本选择和同名插件处理。

- 在独立工作区启动三个服务，确认 Gateway 会等待 AgentServer 的依赖，且后台同步后内置插件仍可用，管理查询中仍不可见。
- 用两个进程同时读写安装记录和运行报告，确认 Gateway 等写入结束后才读取路径，未触发多余迁移。
- 模拟安装记录写入失败，验证新启用的插件会停止、新安装的副本会清理，切换版本失败后可以恢复原版本并重试。
- 用中文和英文分别查询重名的普通插件，确认只展示普通副本的安装路径和冲突原因。

实现入口见 [读取安装记录](../../../agent_gateway/common/extension_packages.py) 和 [Gateway 插件管理器](../../../agent_gateway/extensions_v2/management/registry.py)。详细规则见 [Gateway 扩展运行时规约](../../../agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md)。
