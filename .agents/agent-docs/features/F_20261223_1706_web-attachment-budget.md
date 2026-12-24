---
id: F_20261223_1706_web-attachment-budget
title: Web 文档和图片预上传共用内联预算逻辑
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/app_web_handlers.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
designs: []
design_note: 统一 Web 附件预处理，按已有文档识别规则补齐缺省类型的预算判断，不改变请求、上传或持久化契约。
---

# Web 文档和图片预上传共用内联预算逻辑

## 决策

2026-12-23，基于 `24238b728`。本项独立于 `F_20261223_1251_web-unary-proxies`，两个入口仍分别注册。
原先 `document.persist` 和 `media.persist` 各自估算开销、严格解码、判断是否分块及处理失败。
现在以有序字段和类型筛选同时确定开销排除项与扫描范围，防止两处规则漂移。文档先处理 `documents`，
再处理 `media_items` 中的文档；图片仅处理 `media_items` 中的图片，其他字段计入开销。
仅内联成功解码的数据扣减预算。超限上传返回 `None` 保留原项，上传异常仍向外传播。
文件校验和落盘记录有类型差异，不合并。沿用 `docs/zh/reference/gateway-web-api.md` 附件接口，无 spec 变更。

## 验证与限制

Windows、Python 3.14.0，使用 core `c08d6f8a`、protocol `3d70ab8a` 源码。`pytest -q --no-cov -o log_cli=false`
运行 `tests/unit_tests/gateway/test_app_web_handlers.py` 和
`tests/integration/gateway/test_gateway_message_trace.py::test_attachment_pre_upload_trace`，基线 338 通过，候选 340 通过。
两个新增用例在原实现上也通过：检查跨列表共用预算、恰好用完、失败不扣减、类型过滤、无效编码、下标和对象身份。
5 个集成用例从 Web 注册入口检查分块与最终请求顺序、内联和失败响应；使用模拟对端，未验证真实 AgentServer
落盘或运行全仓测试。若变更开销估算、扫描字段或分块实现，需重新核对边界和下游请求。

## !1253 检视修订

`501ae9e71` 仅按显式类型筛选 `media_items`，缺省类型的文档既不扣减预算，也不会在超限时分块。
对照 AgentServer `4b97dfd88` 的 `_collect_document_items` 和 `is_supported_document`，改由各字段传入筛选函数：
文档入口接受显式 `document`，以及 `type` 缺省或为 `None` 且文件名有效、未命中禁用扩展名的项。
按 `filename`、`name`、`path` 顺序识别；分块上传与下游存储一样用 `filename` 或 `name` 命名，仍校验归一化后的文件名。
`documents` 列表与图片入口的筛选不变。

同一环境下新增 3 个用例在修复前均失败，修复后重跑上述范围 343 通过。注册入口验证先发 `file.upload_chunk`，
再发不含该文档 base64 的 `document.persist`；混合列表验证预算扣减及禁用扩展名、无文件名和显式图片的排除。
对端仍为模拟，未验证真实落盘。
