---
id: B_20261230_1400_dingtalk-upload-io
title: 钉钉文件上传阻塞事件循环并在等待 HTTP 时持有媒体文件
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/dingtalk]
files: [agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_file_service.py, tests/unit_tests/gateway/test_persistent_dingtalk_transport.py]
designs: [D-20261230-1357-dingtalk-upload-io]
---

# 钉钉文件上传阻塞事件循环并在等待 HTTP 时持有媒体文件

`77a34a4bd` 中，两种上传都在请求协程中读取整个文件，旧版群空间还要扫描内容计算预检值。
媒体上传把已经读出的字节交给 HTTP，但 `await post` 在 `with open` 内，网络等待也占用源文件。
上游即使已完成文件校验，仍会在此处再次读文件。

按照 D-20261230-1357-dingtalk-upload-io，工作线程独立打开、读完和关闭，只返回上传内容。
不能仅把 `read` 移走，取消时协程可能关闭工作线程仍在使用的文件；也不能把异步客户端移到工作线程。
防错约束见 [S_04](../../specs/channel_manager/S_04_dingtalk-upload-io.md)。

2026-12-30，Windows / Python 3.14，在相同测试工作树先后运行 11 项针对性用例，旧生产代码 5 失败：
两条读取路径及两种旧版签名上传的预检在循环线程，媒体请求开始时文件尚未关闭。
改动后 11 项通过。取消时通过事件放行读取，核对关闭且未发请求；模拟传输对照、未测项和重验条件
见 [实施记录](../../features/F_20261230_1400_dingtalk-upload-io.md)。
