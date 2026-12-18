---
id: B_20261218_1027_agent-image-not-found
title: 第三方 Agent 镜像缺失被标记为可重试
type: B
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules: [extensions/agentos, southbound/orchestration]
files:
  - agent_gateway/extensions/agentos/agentos_router/registry_client.py
  - agent_gateway/southbound/orchestration/managed/agent_manager.py
  - agent_gateway/southbound/orchestration/managed/router.py
  - tests/unit_tests/extensions/test_agentos_router.py
designs: []
design_note: 修正创建前的错误分类，沿用现有运行时清理机制。
---

# 第三方 Agent 镜像缺失被标记为可重试

[agentos-enterprise #312](https://gitcode.com/openJiuwen/agentos-enterprise/issues/312) 中，路由统一捕获 `RegistryError`，导致缺少镜像记录时 `3rdagent.switch` 返回 `INTERNAL_ERROR`，Web 提示 5 秒后重试。

镜像模块未启用时也会返回 404。只有 `launch-spec` 的 404 明确指出所请求的镜像或版本缺失时，网关才返回 `IMAGE_NOT_FOUND`。该异常继承 `AgentPreCreateError`，清除创建占位，允许镜像补注册后再次创建。Registry 的 `detail` 文案变化时需复核匹配规则。

在 `develop` 基线 `f29ce1aa0` 上用 Python 3.11 运行 `test_agentos_router.py` 等相关单测。新增的三种缺镜像用例修复前均失败，修复后通过。Web 返回 502 且不带 `Retry-After`，补注册后创建一次沙箱。模拟 Registry 断连和 503 时仍返回可重试的 503。未在 B060 实机验证。
