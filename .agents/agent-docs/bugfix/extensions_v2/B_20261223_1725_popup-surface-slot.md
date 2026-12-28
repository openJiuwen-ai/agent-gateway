---
id: B_20261223_1725_popup-surface-slot
title: 外观包无法设置弹出层的颜色
type: B
author: Song Haoran
author_email: song.haoran@h-partners.com
modules: [agent_gateway/extensions_v2]
files:
  - agent_gateway/extensions_v2/webui/appearance.py
  - tests/unit_tests/gateway/extensions_v2/fixtures/gatewayAppearanceCases.json
designs: []
design_note: 在 S_08 已有的 tokens 白名单上增加一个变量，配色部件与快照格式不变。
---

# 外观包无法设置弹出层的颜色

## 现象与影响

启用带背景的主题壁纸后，弹窗、菜单和提示条随面板不透明度变透明，下层文字透上来看不清。让弹出层不再跟随不透明度是浏览器一侧的修复，
记录在 jiuwenswarm 仓的 `.agents/agent-docs/bugfix/jiuwenswarm/channels/web/frontend/B_20261223_1725_popup-surface-slot.md`。

弹出层变实以后，主题需要能给它配色，否则在深色调或强色调的主题里只能是白色。外观包在配色部件中提交 `--color-surface-popover` 时，
`validate_appearance` 返回 `token not allowed`，整个配色部件不生效。基线为 agent-gateway develop `24238b72`。

## 关联设计与当前契约

无独立 D。契约是 [S_08 受控外观](../../../../agent_gateway/extensions_v2/docs/specs/S_08_appearance.md)，本次修订第 2.2 节的白名单表、
第 3.2 节的弹出层取值与第 6 节的不变量。配色部件、分层叠加与快照帧不变。

## 根因与修复决策

S_08 第 2.2 节原先规定弹出层变量由宿主维护，白名单不含它。修复把 `--color-surface-popover` 加入 `TOKEN_NAMES`（共 19 个变量），
共享用例 `gatewayAppearanceCases.json` 增加一个合法用例，前端副本同步。

| 编号 | 决策 | 理由 |
| --- | --- | --- |
| D-1 | 只取颜色，忽略透明度；弹出层始终完全不透明（半透明模式下原为 0.97） | 弹出层盖在其他内容上，变透明就会看不清，0.97 时背后的大号标题仍有淡影。侧栏表面按原值使用，因为它下面只有背景图 |
| D-2 | Gateway 接受带透明度的写法，由浏览器忽略透明度 | 颜色格式校验（第 2.3 节）对全部变量一致，不为一个变量增加例外 |
| D-3 | 颜色太深时由浏览器提亮，直到宿主主文字的对比度达到 12:1 | 弹出层沿用宿主的文字颜色，插件不能改。可读性规则与强调色一样只在宿主一处实现（F_11 D-01） |
| D-4 | 对话文字变量不作用于对话时间线内的弹出层 | 时间线内的弹出层如果跟随对话文字颜色，D-3 的对比度便不成立 |

D-1、D-3 与 D-4 由浏览器实现，Gateway 只负责白名单与校验。

## 回归证据与适用范围

| 范围 | 命令 | 结果 |
| --- | --- | --- |
| Gateway 单测 | `pytest tests/unit_tests/gateway/extensions_v2/test_gateway_appearance.py` | 121 项通过，含新增共享用例 |
| 前端 | jiuwenswarm 修复分支，`npm run test:webui-components` | 569 项通过，含新增派生用例与共享用例 |
| 真实实例 | jiuwenswarm develop 当前固定的 agent-gateway 版本，换入本分支的 `appearance.py`，配合修复分支的前端，导入设置 `#fff1d6` 的主题 | 弹出层取主题给出的颜色，面板不透明度 30% 与 80% 时相同（在弹出层取值仍为 0.97 时验证；最终版本的验证见前端修复记录） |

适用范围与兼容：

- 未设置该变量时，弹出层沿用宿主的白色，已有主题不变。
- 旧宿主不认识该变量，会拒绝整个配色部件。插件应按宿主的 `TOKEN_NAMES` 过滤后提交，workswarm-theme 已经这样做。
- 旧前端遇到白名单外的变量会忽略整份外观快照，因此 jiuwenswarm 要先合入前端修复，再升级 agent-gateway 固定提交。

重验条件：白名单、共享用例或前端派生规则变化时，重跑共享用例与前端 `test:webui-components`；升级 jiuwenswarm 的固定提交后，在真实实例中复核弹出层颜色。

## 防错模式与资料同步

- 白名单在 Gateway `TOKEN_NAMES` 与前端 `APPEARANCE_TOKEN_NAMES` 各维护一份，由共享用例保证一致。
- 已同步：S_08 第 2.2、3.2、6 节，以及契约状态与关联文档；F_11 D-02 注明后续修订。

## 遗留与后续

- jiuwenswarm 需在本修复合入后升级 agent-gateway 固定提交，主题的弹出层颜色才会通过 Gateway 校验。
