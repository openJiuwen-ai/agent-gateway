---
id: B_20261224_1416_skill-metadata-status
title: 技能元数据错误在 Web 导入时被映射为 HTTP 500
type: B
author: zhangmeiliang
author_email: 215575865@qq.com
modules:
  - agent_gateway/channel_manager/web
files:
  - agent_gateway/channel_manager/web/web_http_routes.py
  - tests/unit_tests/gateway/test_skill_import_http.py
designs: []
design_note: 沿用已有技能包输入错误的 HTTP 400 约定，保留 RPC 响应结构。
---

# 技能元数据错误的 HTTP 状态码

[Issue #480](https://gitcode.com/openJiuwen/agent-gateway/issues/480) 中，技能导入已识别出错误的文件头，Web 调用方却收到 HTTP 500。`_envelope_from_res` 未列出 `SKILL_INVALID_METADATA`，因此走了未知错误的默认分支。

在共享映射中将该错误码归入 HTTP 400，与 `SKILL_INVALID_PACKAGE` 一致。所有经过该映射的 Web RPC 都适用。保留错误详情、请求标识及方法信息，未知错误仍返回 500。

## 验证

基于 `release/v0.1.0_enterprise` 的 `516fbd0c` 同步 [develop PR #1277](https://gitcode.com/openJiuwen/agent-gateway/pull/1277)。使用 FastAPI TestClient 调用 `POST /api/v1/skills/actions/import-local`，模拟下游 RPC 响应。修复前元数据用例返回 500，修复后元数据错误、包格式错误、未知错误分别返回 400、400、500。回归入口为 `tests/unit_tests/gateway/test_skill_import_http.py`。验证范围为本地 HTTP 路由，未部署到集群。定向回归 422 项通过。
