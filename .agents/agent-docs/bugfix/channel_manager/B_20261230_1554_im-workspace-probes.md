---
id: B_20261230_1554_im-workspace-probes
title: IM 最终回复在共享事件循环上同步探测工作区
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms, channel_manager/im_platforms/dingtalk, channel_manager/im_platforms/feishu]
files:
  - agent_gateway/channel_manager/im_platforms/workspace_files.py
  - agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_connect.py
  - agent_gateway/channel_manager/im_platforms/feishu/feishu_connect.py
  - tests/unit_tests/channel/test_im_workspace_probes.py
designs: [D-20261230-1531-im-workspace-probes]
---

# IM 最终回复在共享事件循环上同步探测工作区

`2616fd3d5` 上两渠道的 `send` 同步调用 `resolve_workspace_files`，即使文件服务已异步
读取文件，前面的 `realpath` 和 `isfile` 仍会占用事件循环。钉钉另有先查目录、发送前
再查文件和路径键的操作。通知文件大小查询也在循环上。

通过 `send` 向临时工作区分别提交普通文本以及两次引用同一 `report.pdf` 的最终回复。
替换平台发送，保留文件检查，记录 `isdir`、`realpath`、`isfile` 调用线程。以下是每次
回复的观察结果，不包含上传实现内部的 I/O。

| 渠道与输入 | 基线循环探测次数 | 候选循环探测次数 | 候选线程探测次数 | 两版附件发送次数 |
| --- | ---: | ---: | ---: | ---: |
| 钉钉普通文本 | 1 | 0 | 0 | 0 |
| 飞书普通文本 | 0 | 0 | 0 | 0 |
| 钉钉重复引用 | 6 | 0 | 6 | 1 |
| 飞书重复引用 | 3 | 0 | 3 | 1 |

`test_im_workspace_probes.py` 的前五项直接对照中，基线仅飞书无候选通过。异步化后，
用线程事件暂停 `isfile`，在等待期间调用 `stop()`，发现两个渠道都保留了文件服务实例：
仅比较服务对象仍会在停机后发送。补充运行状态检查，并在通知等待期间切换 HTTP 客户端时
以 `ConnectionAbortedError` 明确中断，避免旧令牌复用或静默成功。最终新增 17 项均通过。

复查条件：渠道启停、目录来源、去重记录、候选提取、线程调度或上传边界变化。
