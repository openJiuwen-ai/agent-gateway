---
id: B_20261218_1455_ag-ui-terminal-release
title: AG-UI 已发送终帧时下一轮仍可能遇到线程占用
type: B
author: "Yukuan Jia"
author_email: "jiayukuan@huawei.com"
modules: [agent_gateway/channel_manager/protocol/ag_ui]
files: [agent_gateway/channel_manager/protocol/ag_ui/http.py, tests/unit_tests/gateway/test_ag_ui_lifecycle.py]
designs: [D-20261218-1209-ag-ui-shared-thread-store]
---

# AG-UI 已发送终帧时下一轮仍可能遇到线程占用

在 [#8607](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8607) 的[跨副本续跑设计](../../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md)中，终帧是客户端可发起下一轮的边界。旧实现先保存快照，再发送 `RUN_FINISHED`，最后在异步生成器清理时释放。第一条请求停在 ASGI send 时，另一实例立即回填可能得到 `409 THREAD_BUSY`。若原进程在此时退出，已完成的线程还会长期保持占用。

## 修复与回归

- 普通完成、工具等待、直接回复和丢弃输入共用“先保存并释放、再发送终帧”的顺序。终态开始提交后不再执行通用取消和清理。回执不明时核对存储状态，无法确认即报错。
- SQLite 事务进入工作线程后需等待写入结果。ASGI 直接取消任务时也先等写入结束，防止迟到的 claim 遗留占用或已提交的结果被清理覆盖。
- 2026-12-18 运行 `tests/unit_tests/gateway/test_ag_ui_lifecycle.py`。在发送终帧时暂停第一个响应，立即由第二个实例发起后续操作，验证复用会话、工具批次正确且旧请求不会回写。另覆盖提交回执丢失、清理中断、工作线程慢写与直接任务取消。结果纳入[实施记录](../../features/F_20261218_1455_ag-ui-shared-thread-store.md)。

后续新增成功出口时，需在 ASGI 发送终帧的时间点断言执行权已释放。只在客户端完整读完响应后检查数据库，可能掩盖清理与后继请求的竞态。
