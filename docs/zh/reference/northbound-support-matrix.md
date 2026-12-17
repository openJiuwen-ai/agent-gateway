# 北向通道支持矩阵

本文是北向通道的场景支持事实表，口径由仓库工具 `scripts/northbound_support_matrix.py`
依据 `channel_manager/catalog.py` 的目录声明生成（该工具不随包发布）。

profile 只描述与查询：不 import 通道实现，不触发装配、启停或配置写入。
**目录登记不等于场景完整支持**，「归一进度」与「场景支持状态」分别声明。

## 场景判定

| 场景 | 判定 |
| --- | --- |
| `agentos` | `JIUWENSWARM_RUNTIME_PROFILE=agentos`（优先） |
| `enterprise` | `JIUWENSWARM_EDITION=enterprise` |
| `personal` | 其余情况 |

## 状态与归一口径

场景支持状态：

- `core`：该场景主入口，启动时装配。
- `configurable`：有通用实现，按 `channels.<key>` 配置或环境变量启用。
- `dedicated`：依赖该场景的南向路由或外部基础设施。
- `restricted`：模板或入口存在，但有明确门禁或能力缺口，**不算支持**。

归一进度（第一轮北向重构）：

- `normalized`：交互式通道（Web / TUI / ACP）出站目标模型已归一。
- `management_only`：IM 通道仅目录与管理面归一，出站与持久投递归一尚未纳入本轮。
- `compat`：保持兼容、尚未归一；A2A 数据面与代理通道治理留待后续专项。

## 支持矩阵

| 通道族 | 类别 | personal | enterprise | agentos | 归一进度 | 配置入口 |
| --- | --- | --- | --- | --- | --- | --- |
| `web` | message | core | core | core | normalized | `channels.web` |
| `tui` | message | core | configurable | core | normalized | 无（固定装配） |
| `acp` | message | core | configurable | configurable | normalized | 无（固定装配） |
| `a2a` | message | configurable | restricted | configurable | compat | `A2A_SERVER_*` 环境变量 |
| `feishu` | message | configurable | configurable | restricted | management_only | `channels.feishu` |
| `feishu_enterprise` | message | configurable | configurable | restricted | management_only | `channels.feishu_enterprise` |
| `xiaoyi` | message | configurable | configurable | restricted | management_only | `channels.xiaoyi` |
| `dingtalk` | message | configurable | configurable | restricted | management_only | `channels.dingtalk` |
| `welink` | message | configurable | configurable | restricted | management_only | `channels.welink` |
| `telegram` | message | configurable | configurable | restricted | management_only | `channels.telegram` |
| `discord` | message | configurable | configurable | restricted | management_only | `channels.discord` |
| `slack` | message | configurable | configurable | restricted | management_only | `channels.slack` |
| `whatsapp` | message | configurable | configurable | restricted | management_only | `channels.whatsapp` |
| `wecom` | message | configurable | configurable | restricted | management_only | `channels.wecom` |
| `wechat` | message | configurable | configurable | restricted | management_only | `channels.wechat` |
| `ssh` | proxy | restricted | restricted | dedicated | compat | `channels.ssh` |
| `web_proxy` | proxy | restricted | restricted | dedicated | compat | `channels.web_proxy` |

## 负向门禁

`restricted` 组合保持明确状态，不因目录登记或配置项存在而被视为支持：

- **AgentOS + IM**：多用户 IM 路由未完整实现，全部 IM 族在 `agentos` 场景受限。
- **个人 / 企业 + 代理通道**：`ssh`、`web_proxy` 依赖 AgentOS 南向路由，普通 WebSocket 南向不启动。
- **企业 + 普通 A2A**：入站路径无鉴权中间件，企业场景显式禁用。

## 核对方式

```bash
.venv/bin/python scripts/northbound_support_matrix.py            # 当前场景
.venv/bin/python scripts/northbound_support_matrix.py agentos    # 指定场景
```

脚本输出 Markdown 表格与该场景的受限族列表，用于与本文表格核对；它只读目录与
环境变量，不改动任何配置或运行状态。

---

## 返回导航

- [返回文档首页](../../README.md)
- [架构说明](../explanation/architecture.md)
