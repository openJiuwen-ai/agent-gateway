---
id: B_20261203_0953_execution-completion-marker
title: 携带执行标识的结束标记被发布为空 chat.final
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules: [agent_gateway/message_handler, agent_gateway/channel_manager/web, agent_gateway/channel_manager/im_platforms/wechat]
files:
  - agent_gateway/message_handler/message_handler.py
  - agent_gateway/channel_manager/im_platforms/wechat/wechat_connect.py
  - tests/unit_tests/gateway/test_message_handler_evolution.py
  - tests/unit_tests/channel/test_wechat_stream_completion.py
  - docs/zh/reference/e2a-protocol.md
  - docs/en/reference/e2a-protocol.md
designs: []
design_note: 补齐既有内部结束标记的执行标识兼容，不新增事件或改变业务事件语义。
---

# 携带执行标识的结束标记被发布为空 chat.final

## 现象与根因

[JiuwenSwarm #7360](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7360) 的原始插件通过 `chat.send` 执行 `/mock-ops-sess`。同一个 request/execution 先收到带插件结果的 `chat.final`，又收到空内容的 `chat.final`。原始 2026-11-27 日志已包含这两帧，和后来修复的 cwd/model 上下文取值分别归因。

Runtime 将内部 `{"is_complete": true}` 结束标记加上 `execution_id`。E2A 编解码保留这个字段，但 Gateway 的 `_is_terminal_stream_chunk` 只接受键集合不超出 `is_complete` 的标记，携带执行标识时漏过滤。Web 对没有显式事件类型的消息默认使用 `chat.final`，无正文时得到空字符串。

历史对照将新增执行标识追溯到 JiuwenSwarm !7038（`3c039901`），严格的结束标记过滤规则在更早的 !477 中已存在。后续拆仓和文件迁移不作为本问题的原始引入记录。

## 修复决策

仅将 `execution_id` 作为已知的结束标记元数据纳入允许键集合。标记仍须满足 chunk 已完成、`is_complete` 为 true，且没有显式事件类型、非空正文、错误或其他未知业务字段。显式空内容 `chat.final` 继续交给渠道，避免破坏已有分段边界；业务事件的执行标识不被删除。

既有传输完成、任务状态和 processing-status 收尾流程继续执行，仅阻止内部标记进入 robot_messages。公开约束同步到中英文 E2A 协议说明。

## 回归与适用范围

- 基线：agent-gateway develop `67acf210a48ad201608f22a140b9b3d16835de56`；Windows / Python 3.12.10，使用本仓 frozen 锁定依赖。
- 修改测试先于实现运行：新增目标验证在原实现中 2 项失败、8 项通过，失败点分别是携带 execution_id 的结束标记被发布，以及真实 E2A 编解码后的额外消息入队；无初始化错误。
- 修复后执行 `test_message_handler_evolution.py`、`test_message_handler_stream_cancel.py`、`test_web_channel_symphony_status.py`，183 项通过。覆盖业务 final 与执行标识保留、显式空 final、未知字段及未完成块的转发、取消和 Web 状态。
- 使用 JiuwenSwarm develop `ff079ac0` 的独立 frozen 环境和本次 Gateway 源码重放原 ZIP（SHA256 `45cd27baea95ba01d42799a5a019fa848d018f216b4153587ff60f653bf42702`）。真实 WebSocket → Gateway 进程 → Front/Supervisor → Windows IPC → Worker/AgentRuntime：基线连续两次命令各收到两条 final；候选首次命令及真实 GLM-5.2 对话后的命令各仅收到一条带结果的 final。两次命令均收到 processing=false/is_complete=true，后一条仍返回实际模型名及上一轮问答，执行标识保留。
- 服务验证使用公开部署设置 `JIUWENSWARM_DATA_LAYOUT=legacy` 和隔离目录/端口，不覆盖 Windows 新布局迁移、原安装包或现场环境。两组服务的 Worker 正常关闭，IPC 和服务监听清理完成。
- 母仓须消费包含本修复的 Gateway revision 才会生效；上游 PR 与母仓依赖更新分别交付，不把源码联调通过写成已发布安装版修复。

## 评审修订（2026-12-03）

Gateway !556 的评审指出，共用结束标记判定还会进入 server-push 的 Task 取消分支。通过真实 E2A 编解码后的 push 注入一个仍在等待 RPC 业务结果的 `process_stream`，可观察到携带 `execution_id` 的标记会取消消费者并丢失后续结果。新回归在修订前的受影响用例中 2 项失败、10 项通过；另一失败来自 WeChat 收到该标记后未清理 delta 缓存与会话状态。

修订将传输完成标记与原有取消指令区分：携带 `execution_id` 的纯标记在 push 入口仅被消费，RPC 消费者继续接收剩余结果并自行清理；原有 `None`、空字典及仅含 `is_complete` 的终止 push 仍取消对应消费者。回归同时检查取消请求、后续 final、流映射清理以及恰好一次 processing-status 收尾，避免仅用判定函数返回值证明生命周期正确。

WeChat 的缓冲区结束标记判断同步允许 `execution_id`；通过 `WechatChannel.send` 验证标记不会触发发送且会清理缓冲状态，带正文的完成通知仍实际进入发送边界。显式事件、非空正文/错误、未知业务字段及未完成载荷继续保留。

本轮 develop 已更新到上游 `5804c6fc8a64364ff8669aa29df08f9b1c3094ae`，使用 frozen 依赖运行消息发布、取消、trace、真实本地 WebSocket client、Web 状态和 WeChat 回归，260 项通过。原包及远端模型的前述记录对应首版候选；本轮验证覆盖评审涉及的 push、RPC 消费者生命周期和渠道边界。
