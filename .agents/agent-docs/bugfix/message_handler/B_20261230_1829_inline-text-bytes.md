---
id: B_20261230_1829_inline-text-bytes
title: Windows 文本写入重复转换内联附件测试的 CRLF
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [message_handler]
files: [tests/unit_tests/gateway/test_inline_attachment_safety.py]
designs: []
design_note: 仅固定测试输入字节，不修改附件读取和转发契约。
---

# Windows 文本写入重复转换内联附件测试的 CRLF

Windows 上 `Path.write_text` 默认转换换行，样本已有的 `\r\n` 被写成 `\r\r\n`。
`read_inline_file` 按字节读取并解码，忠实保留了多出的回车，导致 `2616fd3d5` 上
`test_unicode_format_characters_in_valid_text_are_preserved` 的原文断言失败。
改为写入明确的 UTF-8 字节，不在读取端或断言中归一化换行，以免掩盖格式字符丢失。

Windows、Python 3.14.0 和 3.11.18 下，四个样本都通过。3.14 下另核对了解码再编码的结果与磁盘
字节一致，首个样本只含一个 CRLF。`pytest --no-cov` 覆盖内联附件、文件引用、附件持久化、
多模态写入和 `test_message_handler*.py`，481 项通过，3 项按既有 POSIX 环境条件跳过。
未在 Linux 复验；如变更文件读取模式或编码，需重验样本字节和消息中的实际文本。
