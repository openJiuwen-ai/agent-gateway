---
id: B_20261228_2225_git-watch-snapshot-sources
title: 会话摘要覆盖工作区文件导致 Git 轮询推空并漏报
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/git_diff_watcher.py
  - tests/unit_tests/gateway/test_git_diff_watcher_files.py
designs: []
design_note: 仅纠正轮询内部选取状态的来源，保留首次快照、失败降级和事件契约。
---

# 会话摘要覆盖工作区文件导致 Git 轮询推空并漏报

## 现象与根因

`/ws/git` 默认开启 `include_last_turn`。为 `current` 订阅文件和详情时，首响有内容；
轮询先按需取得项目文件及 hunk，随后以 `include_files=false, include_hunks=false` 查询会话摘要。
`_compute_and_push_remote` 在成功路径整包替换项目快照，导致 `current.files` 变空，
首次推送错误清空，后续真实修改仍与空指纹相同。不能把摘要查询未请求的字段当成删除。
修复与未扩大查询范围的理由见[实施记录](../../../features/F_20261228_2225_git-watch-snapshot-sources.md)。

## 验证

- Windows / Python 3.14.0。在 `5a62756d4` 加新用例，两项分别因文件缺失、使用会话响应的仓库信息失败。
  更新至 `0165fd471` 后 Web 基线代码未变。候选覆盖连续变更、未变去重、会话失败降级、
  不同会话的 `last_turn` 及出站改写统计和 hunk 时的隔离。
- 在 `0165fd471` 对照运行 `tests/unit_tests/` 下 `gateway/test_git_diff_watcher_{cleanup,files}.py`、
  `gateway/test_diff_watch_session_id_propagation.py`、`channel/test_web_channel_dual_protocol.py`、
  `gateway/test_application_assembly_contract.py`、`gateway/test_e2a_proxy.py`、`gateway/test_app_web_handlers.py`。
  基线 490 通过、候选 492 通过，两侧仅 `test_dual_protocol_ws_jsonrpc_roundtrip` 未收到普通 `/ws`
  ping 响应，不经过 Git 轮询；依赖守卫基线外新增 0。
- 本机 WebSocket 经 `WebChannel.handle_connection`、装配的轮询获取器与 E2A 代理，模拟 AgentServer
  按请求选项返回字段。首响版本 1，后续轮询 1、2、3，每轮都是一次项目详情和一次会话摘要。
  基线 Web 代码只推一次空列表和空详情；候选版本 1 不重复，2、3 各推一条列表和一条详情，
  列表不含 hunk，详情分别包含 `+2`、`+3`。未运行全仓或外部 AgentServer，未测线上耗时。
