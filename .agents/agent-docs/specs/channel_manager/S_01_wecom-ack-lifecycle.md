---
id: S_01_wecom-ack-lifecycle
title: WeCom 数字分身回执生命周期规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/wecom]
files: [agent_gateway/channel_manager/im_platforms/wecom/wecom_connect.py]
---

# WeCom 数字分身回执生命周期规约

## 任务归属

- 追问确认与跨群简短确认由 `WecomChannel` 持有，不能在发送主流程返回后失去强引用。
- 回执任务完成后由 channel 移除；通道进入停止状态后不再接受新的回执任务。
- `stop()` 取消并等待尚未完成的回执，再完成通道退出。群进度提示仍由独立 tracker 管理，不并入这组任务。

## 验证入口

- `tests/unit_tests/channel/test_wecom_ack_task_ownership.py` 覆盖完成前持有、停止时排空、停止后拒绝新任务。
- `test_group_ack.py`、`test_wecom_file.py`、`test_im_group_progress.py` 覆盖回执内容、文件链路与进度提示回归。
