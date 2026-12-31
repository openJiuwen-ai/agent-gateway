---
id: B_20261230_1451_feishu-upload-receipt
title: 飞书图片回退上传后清理临时文件导致漏发
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/feishu]
files: [agent_gateway/channel_manager/im_platforms/feishu/feishu_file_service.py, tests/unit_tests/channel/test_feishu_upload.py]
designs: [D-20261230-1442-feishu-upload-receipt]
---

# 飞书图片回退上传后清理临时文件导致漏发

## 现象与根因

`FeishuChannel.send` 收到 `chat.file`，图片接口拒绝，文件接口成功。在文件关闭后删除
临时图片，`_upload_image_as_file` 再按路径取大小时抛出 `FileNotFoundError`，异常被转为
`None`，`_send_image_message` 因而没有调用 `message.create`。反之，路径被重用时
回执会带上其他文件的大小。普通文件在打开前检查路径，也可能错用先前的大小。

## 修复与回归

采用 `D-20261230-1442-feishu-upload-receipt` 的句柄方案。每次请求前取得自己的大小，
与响应一起交回；不沿用首次图片尝试的元数据，不在上传成功后重查源路径。
适用范围及取消边界见 [规约](../../specs/channel_manager/S_07_feishu-upload-receipt.md)。

在 `ddbbcbc54` 生产代码上运行 `tests/unit_tests/channel/test_feishu_upload.py` 的首批九个新增场景，
六个失败：清理后少一次消息请求，回退大小为 11 而非 6，普通文件边界值沿用 7 字节，
图片首次、图片回退和普通文件三个超限场景均调用了 SDK。候选修正上述六处，
并保留拒绝、异常时关闭文件且不发送的行为。环境、取消及本机 HTTP 对照详见
[实施记录](../../features/F_20261230_1451_feishu-upload-receipt.md)。
不保证两次尝试期间文件身份不变，也不将上传成功当作消息送达。
