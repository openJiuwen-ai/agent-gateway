---
id: B_20261221_1623_theme-surface-slots
title: 外观包无法设置侧栏、悬停和对话气泡的颜色
type: B
author: Song Haoran
author_email: song.haoran@h-partners.com
modules: [agent_gateway/extensions_v2]
files:
  - agent_gateway/extensions_v2/webui/appearance.py
  - tests/unit_tests/gateway/extensions_v2/fixtures/gatewayAppearanceCases.json
designs: []
design_note: 在 S_08 已有的 tokens 白名单上增加变量，配色部件与快照格式不变；产品取舍记录在本文。
---

# 外观包无法设置侧栏、悬停和对话气泡的颜色

## 现象与影响

[openJiuwen-ai/agent-gateway#1510](https://github.com/openJiuwen-ai/agent-gateway/issues/1510)：启用带背景的主题壁纸后，侧栏、悬停色和对话气泡保持宿主原色，与主题不协调，外观包也无法修改。
基线为 agent-gateway develop `0a60b8b09`。在 WorkSwarm 0.2.10 测试版上读取计算样式，结果如下：

- 左侧图标栏与任务列表是 `rgba(245, 245, 245, o × 0.7)`，收起后悬停弹出的侧栏是 `rgba(245, 245, 245, 0.9)` 加模糊。
  颜色取宿主原版主题，主题只能影响透明度，做不出设计稿中不透明的主题色侧栏。
- 任务行与设置导航的悬停底色固定为 `#e6e6e6`。选中的任务行悬停时也变成 `#e6e6e6`，选中色消失。
- 用户气泡借用连接器图标底色 `--color-connector-tool-icon-surface`（`#f3f3f3`，不透明），没有使用已有的
  `--color-chat-bubble-user`。对话文字全部取全局文字变量，主题无法让对话与背景协调。

外观包在配色部件中提交这些位置的变量时，`validate_appearance` 返回 `token not allowed`，整个配色部件不生效。

浏览器一侧的问题（项目目录条透明度，以及前端白名单、样式和缺省值）见
[openJiuwen-ai/jiuwenswarm#16466](https://github.com/openJiuwen-ai/jiuwenswarm/issues/16466)，修复记录在 jiuwenswarm 仓的
`.agents/agent-docs/bugfix/jiuwenswarm/channels/web/frontend/B_20261221_1625_theme-surface-slots.md`。

## 关联设计与当前契约

无独立 D。契约是 [S_08 受控外观](../../../../agent_gateway/extensions_v2/docs/specs/S_08_appearance.md) 第 2.2、3.1、3.2 节，
本次修订第 2.2 节的白名单表、第 3.2 节的半透明覆盖规则和第 6 节的不变量。配色部件、分层叠加与快照帧沿用
[F_11 受控外观](../../../../agent_gateway/extensions_v2/docs/features/F_11_controlled-appearance.md) 与
[F_16 外观部件叠加与主页品牌](../../../../agent_gateway/extensions_v2/docs/features/F_16_layered-appearance-and-brand.md)，不做改动。

## 根因与修复决策

S_08 第 2.2 节的白名单只含 8 个装饰性高亮变量，表面与文字都由宿主维护。浏览器一侧另有三处问题：用户气泡读错变量；
`--color-chat-bubble-assistant` 定义了但没有使用；半透明模式下，侧栏表面总是被宿主派生值覆盖。

修复把 `TOKEN_NAMES` 扩到 18 个变量，新增以下 10 个：

| 用途 | 变量 |
| --- | --- |
| 侧栏表面 | `--color-sidebar-surface`、`--color-settings-nav-surface`、`--color-surface-floating` |
| 导航悬停 | `--color-sidebar-action-hover`、`--color-conversation-active-hover-surface`、`--color-icon-btn-hover-surface` |
| 对话 | `--color-chat-bubble-user`、`--color-chat-bubble-assistant`、`--color-chat-message-text`、`--color-chat-message-meta` |

共享用例 `gatewayAppearanceCases.json` 增加一个覆盖全部新变量的合法用例，前端副本同步。决策如下：

| 编号 | 决策 | 理由 |
| --- | --- | --- |
| D-1 | 扩展 `tokens` 白名单，不新增外观字段 | 变量已被组件消费，加入白名单即可生效；不改变部件结构与快照格式 |
| D-2 | 侧栏表面按原值使用，透明度以插件给出的颜色为准；半透明模式下覆盖宿主派生值 | 产品确认：主题给什么用什么，可实现设计稿的不透明侧栏，也允许插件自带透明度 |
| D-3 | 对话文字只作用于对话时间线：`.chat-timeline` 内把 `--color-text-primary`、`--color-text-meta` 改读 `--color-chat-message-text`、`--color-chat-message-meta` | 产品确认只开放对话区文字；变量重映射一处生效，覆盖气泡、Markdown 正文、名称、时间与耗时，其他页面不变 |
| D-4 | 选中任务行悬停读新变量 `--color-conversation-active-hover-surface`，缺省等于普通悬停 | 原版观感不变，主题可以保留选中色调 |
| D-5 | 用户气泡与助手回复改读 `--color-chat-bubble-user`、`--color-chat-bubble-assistant`；缺省值分别为原来的 `#f3f3f3` 与 `transparent` | 两个变量此前已定义但无人使用；改后原版观感不变 |
| D-6 | 插件设置助手回复底色时，宿主补上与用户气泡一致的内边距与圆角 | 助手回复默认无气泡（内边距为 0），只给底色会使文字贴边 |

放弃的做法：新增独立的外观字段（D-1）需要改部件结构和快照格式，收益只是分组。把对话文字变量做成全局文字变量（D-3）会改变设置页等其他页面，超出产品确认的范围。

D-2 至 D-6 由浏览器实现，Gateway 只负责白名单与校验。

## 回归证据与适用范围

| 范围 | 环境与命令 | 结果 |
| --- | --- | --- |
| 共享用例 | 本分支（基于 develop `0a60b8b09`），Gateway `validate_appearance` 逐条运行 `gatewayAppearanceCases.json`（跳过包初始化，只加载 `webui` 模块） | 92 项通过，白名单 18 个变量 |
| 前端 | jiuwenswarm 修复分支（基于 develop `0f77037c6`），`npm run test:webui-components` | 537 项通过，含新增派生用例与共享用例 |
| Gateway 完整单测 | `test_gateway_appearance.py` | 未执行：本地环境的 openjiuwen 缺少 develop 需要的 `openjiuwen.core.extension.conflicts` |
| 真实实例 | — | 未执行；效果以向运行中的应用临时注入样式的方式预览 |

适用范围与兼容：

- 未设置新变量时，各变量缺省值等于改动前的计算值，原版界面与已有主题不变。
- 旧宿主不认识新变量，会拒绝整个配色部件（`token not allowed`）。插件应按宿主白名单过滤后提交。
  workswarm-theme 插件运行时读取宿主的 `TOKEN_NAMES` 过滤，旧宿主上新变量被丢弃，其余配色照常生效。
- 浏览器一侧必须先认识新变量。改动前的 jiuwenswarm 前端遇到白名单外的变量，会把整份 `webui.appearance` 快照判为非法并忽略，配色、标识、欢迎语与吉祥物都不更新。
  因此 jiuwenswarm 先合入前端修复，再把 agent-gateway 固定提交升级到包含本修复的版本。顺序反过来时，按新白名单提交新变量的插件（如 workswarm-theme 2.2.10）在那个版本上整份外观不生效。
- 半透明派生的其余表面、弹出层与文本变量不受影响。

重验条件：白名单、共享用例或前端派生规则再次变化时，重跑共享用例与前端 `test:webui-components`；升级 jiuwenswarm 的 agent-gateway 固定提交后，在真实实例中复核侧栏、悬停与对话气泡。

## 防错模式与资料同步

- 白名单在 Gateway `TOKEN_NAMES` 与前端 `APPEARANCE_TOKEN_NAMES` 各维护一份，由共享用例 `gatewayAppearanceCases.json` 保证两端一致。增加变量时，两端与共享用例要同时修改。
- 已同步：S_08 第 2.2 节白名单表、第 3.1 节助手气泡布局、第 3.2 节侧栏表面覆盖、第 6 节不变量，以及契约状态与关联文档。

## 遗留与后续

- 生成中的助手文字使用 `--color-text-chat`，未纳入对话文字变量；Markdown 标题、加粗、链接与代码沿用宿主颜色。
- jiuwenswarm 需在本修复合入后升级 agent-gateway 固定提交，新变量才会通过 Gateway 校验。
