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
design_note: 仅统一已有 Web 附件预处理，不改变请求、上传或持久化契约。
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
