---
id: B_20261230_1352_persistent-output-io
title: 后台投递任务同步校验文件阻塞同一事件循环
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager, application]
files: [agent_gateway/channel_manager/persistent_output.py, agent_gateway/channel_manager/channel_manager.py, agent_gateway/application/services.py, tests/unit_tests/gateway/test_persistent_delivery_admission.py]
designs: [D-20261230-1346-persistent-output-io]
---

# 后台投递任务同步校验文件阻塞同一事件循环

## 现象与根因

`77a34a4bd` 上，文件推送虽由 `MessageHandler` 创建后台任务处理，任务仍与其他投递共用事件循环。
旧装配直接调用同步解析器，目录检查和分块读取期间没有让出执行权。慢盘会延迟无关文本投递。
这不是平台发送慢，也不能通过再包一层 `create_task` 隔离。

## 修复与回归

按 D-20261230-1346-persistent-output-io，只在线程中执行内置校验。自定义同步回调可能访问当前循环，
不能统一移到线程。防错边界见 [I-1 至 I-3](../../specs/channel_manager/S_03_persistent-output-io.md)。

2026-12-30，Windows / Python 3.14：给新增测试临时绑定旧同步调用，两项受控等待测试均因校验
发生在事件循环线程而失败。候选 `test_pending_file_check_does_not_block_text_or_send_after_retirement`
以事件暂停校验，文本先完成，分别取消或注销渠道后再放行，未补发。真实文件对照、依赖与未测范围
见 [实施记录](../../features/F_20261230_1352_persistent-output-io.md)。
变更装配、执行器或任务取消路径时重跑；尚未测量共享存储饱和时的排队延迟。
