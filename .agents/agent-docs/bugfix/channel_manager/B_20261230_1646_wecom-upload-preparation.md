---
id: B_20261230_1646_wecom-upload-preparation
title: 企微文件整读占用事件循环且旧批次可跨客户端发送
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/wecom]
files:
  - agent_gateway/channel_manager/im_platforms/wecom/wecom_connect.py
  - agent_gateway/channel_manager/im_platforms/wecom/wecom_file_service.py
  - tests/unit_tests/channel/test_wecom_upload.py
designs: [D-20261230-1640-wecom-upload-preparation]
---

# 企微文件整读占用事件循环且旧批次可跨客户端发送

2026-12-30，基线 `2616fd3d5`。`WecomChannel.send` 处理显式文件时，通道用 `isfile`
检查路径，服务同步 `read()` 后才交 SDK。即使文件已超过 SDK 分片上限，整个文件仍会在
事件循环内读入。上传使用服务创建时的客户端，发送却再取通道当前客户端。

## 复现与判据

- `test_restarted_channel_never_sends_old_media_or_remaining_files` 用两个文件，首个上传返回前调用
  `stop()` 并在同一通道重新绑定客户端和文件服务。基线的新客户端收到两次发送调用，
  候选在重新投递事件前为零。此为受控的重启交错，不推断每次热重配都复用通道。
- `test_shutdown_blocks_delivery_before_disconnect_returns` 暂停断开，在客户端仍报告连接时发送。
  基线已开始上传，候选不进入 SDK。读取等待的用例另用线程事件控制调度；
  基线同步路径没有这个等待窗口，不能将其结果解释为取消后仍有后台线程上传。
- 离线运行 SDK 1.0.8 时，50 MiB 加一个字节的文件在基线读入 52,428,801 字节，
  候选未打开；两者均未向传输层提交帧。完整环境和边界对照见
  [实施记录](../../features/F_20261230_1646_wecom-upload-preparation.md)。

## 修复决定

按 `D-20261230-1640-wecom-upload-preparation` 将文件生命周期交给一个工作线程，
分开检查本地准备结束和远端素材返回后的连接归属。只捕获原客户端仍可能在停止后上传；
只看当前连接状态则无法区分新旧对象。约束与复查入口见
[S_11](../../specs/channel_manager/S_11_wecom-upload-preparation.md)。
已进入 SDK 的调用可能产生外部效果，停机不能证明其已撤销。未连接真实企业账号。
