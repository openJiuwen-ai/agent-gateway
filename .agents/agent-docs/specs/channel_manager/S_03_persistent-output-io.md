---
id: S_03_persistent-output-io
title: 持久投递本地附件校验规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager, application]
files: [agent_gateway/channel_manager/persistent_output.py, agent_gateway/channel_manager/channel_manager.py, agent_gateway/application/services.py]
---

# 持久投递本地附件校验规约

最近一次修订日期：2026-12-30。关联 [实施记录](../../features/F_20261230_1352_persistent-output-io.md)
与 [阻塞复现](../../bugfix/channel_manager/B_20261230_1352_persistent-output-io.md)。

## 范围和入口

`ChannelManager.deliver_persistent_result` 对通过前置校验、没有非空白平台 `file_key`
的飞书和钉钉附件执行本地解析。文本、已上传文件和 WeLink 不走此解析器。
`set_persistent_output_file_resolver` 接收三参数回调，按顺序传入 `key`、`file_ref`、
`size`。同步回调在调用任务中执行，返回 `Path` 或 `None`；也可返回产生同一结果的可等待对象。

## 不变量

- I-1：内置解析器不得在共享事件循环上遍历文件目录或读取文件计算摘要。工作线程只做校验，
  不访问渠道注册表、不上传、不发回执。同步入口 `resolve_output_file` 仍是校验规则的唯一来源。
- I-2：内置解析只接受工作区会话输出目录中通过目录、文件类型、身份、字节数和摘要校验的文件。
  管理器只调用一次已配置的解析器，等待结果后才按应用匹配当前渠道，不能使用等待前的渠道快照。
- I-3：未配置解析器或解析结果为空时，返回 `failed / OUTPUT_FILE_MISSING`，不发送。
  未预期异常上抛，消息处理层按 `unknown / GATEWAY_DELIVERY_ERROR` 回执。
  在校验等待时取消会传播取消；迟到的路径不得触发发送。

取消等待不能强制中止已开始的磁盘读取。校验不保证后续上传时文件未变，也不负责跨请求排序。
装配由 `test_application_assembly_contract.py` 核对；I-1 至 I-3 见
`tests/unit_tests/gateway/test_persistent_delivery_admission.py`，文件接受条件另见 `test_persistent_bindings.py`。
