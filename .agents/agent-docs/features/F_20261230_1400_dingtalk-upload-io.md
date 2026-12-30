---
id: F_20261230_1400_dingtalk-upload-io
title: 钉钉上传的本地文件准备移出事件循环
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/dingtalk]
files: [agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_file_service.py, tests/unit_tests/gateway/test_persistent_dingtalk_transport.py]
designs: [D-20261230-1357-dingtalk-upload-io]
---

# 钉钉上传的本地文件准备移出事件循环

## 归属与取舍

依据 [D-20261230-1357-dingtalk-upload-io](../designs/active/D-20261230-1357-dingtalk-upload-io/design.md)
独立调整 `DingTalkFileService` 的本地准备，不替代
[兜底文件投递](../bugfix/channel_manager/B_20261219_1541_dingtalk-file-delivery.md) 的去重或路由决策。
`DingTalkChannel.start` 将令牌回调和异步 HTTP 客户端交给文件服务；
普通媒体发送和持久附件共用 `upload_media`，群空间投递走 `upload_group_file`。

按方案 A 将读取与关闭放在同一同步函数中，使用 `asyncio.to_thread` 等待。
媒体分两次调度以保留存在性检查、取令牌和读取的先后顺序。群文件读一次，在查询到旧版空间时
再调度一次预检摘要计算。读取过程中使用的分块列表不再随网络请求保留。
不把打开的文件交给客户端，也不改变签名上传回调接收 `bytes` 的约定。无设计偏差。
内部边界见 [S_04](../specs/channel_manager/S_04_dingtalk-upload-io.md)，
定位见 [阻塞与句柄占用](../bugfix/channel_manager/B_20261230_1400_dingtalk-upload-io.md)。

## 验证

2026-12-30，Windows、Python 3.14.0、pytest 9.1.1、锁定依赖；干净基线 `77a34a4bd` 和
同基线 `codex/dingtalk-upload-io-20261230` 候选。HTTP 和平台回执使用替身。

- V1、V3：在 `test_persistent_dingtalk_transport.py` 通过渠道入口控制读取和取消；
  另覆盖群文件丢失、超限、缩短、增长、两版预检、签名上传及提交。读取中取消可观察到关闭，
  没有后续 POST 或 PUT。旧版计算摘要不占用循环，新版无需该计算。
- V2：真实临时文件与 `httpx.AsyncClient` + `MockTransport`，分别上传 PNG、PDF、MP3、MP4，
  每类使用空文件及 1,048,833 字节二进制文件。解析实际 multipart 各部分核对文件名、类型、
  MIME、原始字节与查询参数。两侧各 8 次均符合预期；打开文件发生在循环线程的次数由 8 降至 0，
  请求时已关闭文件的次数由 0 增至 8。不是外网性能测试。
- V4：`pytest --no-cov` 覆盖 `tests/unit_tests` 内 `*dingtalk*.py`、`test_attachment_persist.py`、
  `test_im_file_names.py`、`test_im_file_types.py`、`test_channel_manager_file_fanout.py`、
  `test_persistent_delivery_admission.py`。基线 265 通过，候选 273 通过；各跳过 2 项工作区检测
  （Windows 文件名冒号和符号链接权限）。反向依赖守卫含测试对照存量基线无新增。

未执行全仓、真实钉钉或共享存储压测。保留整文件驻留内存和默认执行器排队成本，取消无法强停
已开始的读取。调用方的文件路径探测不在此范围。文件读取、HTTP 调用、凭据时序或平台协议变更时重验。
