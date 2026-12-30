---
id: S_07_feishu-upload-receipt
title: 飞书异步附件上传回执规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/feishu]
files: [agent_gateway/channel_manager/im_platforms/feishu/feishu_file_service.py]
---

# 飞书异步附件上传回执规约

最近修订：2026-12-30。[实施依据](../../features/F_20261230_1451_feishu-upload-receipt.md)及
[故障证据](../../bugfix/channel_manager/B_20261230_1451_feishu-upload-receipt.md)。
仅适用于 `FeishuFileService` 的异步上传，不定义渠道路径准入、发送重试或持久投递。

- I-1：`upload_image` 的图片尝试及文件回退各限 20 MiB，`upload_file_resource` 限 30 MiB。
  每次以交给 SDK 的打开文件为准，超过上限不发本次请求。打开、检查、同步上传和关闭在工作线程内完成。
- I-2：图片接口成功使用 `image_key`；仅明确拒绝时改用 `stream` 上传并返回 `file_type=file`。
  普通文件保留按扩展名映射的类型和分类。文件回执的 `file_size` 是本次上传前的句柄大小（字节），
  源路径随后消失或被重用不得使有效的 `file_key` 丢失或改变该大小。上传回执不等于消息送达。
- I-3：本地读取失败、超限、SDK 异常或回退失败返回 `None`。取消等待必须传播取消，
  不再从迟到的图片响应启动回退；已启动的同步调用可继续至关闭文件，不承诺撤销远端操作。

不保证文件在两次打开间或 SDK 读取期间不可变。回归入口：`tests/unit_tests/channel/test_feishu_upload.py`。
