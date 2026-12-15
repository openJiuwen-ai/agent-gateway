---
id: B_20261208_2134_enterprise-models-catalog
title: 企业版 web models.list 下发幽灵模型条目
type: B
author: zmingh
author_email: sicilyzhu@foxmail.com
modules: [agent_gateway/channel_manager]
files: [agent_gateway/channel_manager/web/app_web_handlers.py, tests/unit_tests/gateway/test_app_web_handlers.py]
designs: []
design_note: 无独立 D，方案取舍浓缩于修复与遗留节；服务端另一半修复见 jiuwenswarm 仓 B_20261208_2127。
---

# 企业版 web models.list 下发幽灵模型条目

## 现象

企业版 E2A websocket 形态下，前端模型目录含 config.yaml 占位条目 `mdl_default_primary`；cron 恢复轮前端选中它随请求下发，AgentServer 报 `unknown model_id`。

## 根因

models.list 本地分支判定为 `is_enterprise() and gateway_owns_config`，E2A websocket 形态不满足 → 代理到 AgentServer 读 config.yaml（未配模型环境变量时 model_name 为空）合并 zen 免费模型下发。企业运行时固定按 Manager 模板解析（model_id = template_id），双数据源不一致。

## 修复

`_register_config_proxy` 新增 `enterprise_local` 仅关键字参数：True 时本地分支判定只看 `is_enterprise()`，不再叠加 `gateway_owns_config`；仅 models.list 注册处传 True。企业分支经既有 `_enterprise_models_list_payload` 从 Manager 库构建（model_id = template_id）；失败不回退 E2A，目录未就绪（loader None）或为空时返回 INTERNAL_ERROR 不静默空目录，错误文案通用化不下发内部异常细节。个人版与其余 config.* / models.* 方法不变。

## 验证

- 单测：企业 E2A 走本地分支、个人版仍代理、runtime 形态不回归、企业分支失败/目录未就绪返回 INTERNAL_ERROR 且错误文案不含内部细节，全部通过。
- 168 REST `GET /models` 返回 Manager 模板（fd38be27 / GLM-5.2），无幽灵条目、无 zen、无 api_key。

## 遗留

无。企业目录不含 zen（运行时无法解析，有意排除）与 model_groups（暂无分组需求）。
