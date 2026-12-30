---
id: S_04_dingtalk-upload-io
title: 钉钉上传文件准备规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/dingtalk]
files: [agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_file_service.py]
---

# 钉钉上传文件准备规约

最近一次修订日期：2026-12-30。[实施依据](../../features/F_20261230_1400_dingtalk-upload-io.md)及
[故障证据](../../bugfix/channel_manager/B_20261230_1400_dingtalk-upload-io.md)。

## 文件服务的内部约束

- I-1：`DingTalkFileService` 的上传读取不得阻塞共享事件循环。工作线程负责打开、读取及关闭，
  只将字节交给协程，不跨线程使用 HTTP 客户端。读取等待期间取消必须传播取消，迟到的内容
  不得触发上传。已开始的读取可继续到关闭；此约束不撤销已经发出的外部请求。
- I-2：`upload_media` 先检查文件，再请求令牌，最后读取内容。文件不存在、未取得令牌或
  读取遇到 I/O 错误，返回 `None` 且不发媒体请求。媒体请求发送原文件名、MIME、内容与媒体类型，
  此时本地文件已关闭；媒体标识不代表消息已送达。
- I-3：`upload_group_file` 在路由校验后按实例大小上限检查普通文件、打开前后身份和实际长度。
  文件不可用或长度变化为 `OUTPUT_FILE_INVALID`，超限为 `DINGTALK_UPLOAD_FAILED`，均不查询群空间。
  旧版预检使用与签名上传相同的内容，在事件循环外计算摘要。根目录协议不计算该摘要。
  判定成功仍需提交回执包含文件条目标识和 UUID。

本规约不定义上游路径准入、跨请求去重或流式传输。回归入口：
`tests/unit_tests/gateway/test_persistent_dingtalk_transport.py` 的取消、媒体请求和群空间上传用例。
