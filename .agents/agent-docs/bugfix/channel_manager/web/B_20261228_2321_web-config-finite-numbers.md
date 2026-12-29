---
id: B_20261228_2321_web-config-finite-numbers
title: Web 配置转换接受非有限间隔或抛出溢出异常
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/app_web_handlers.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
designs: []
design_note: 修复现有 Web 配置入口的数值转换，不改变渠道业务规则。
---

# Web 配置转换接受非有限间隔或抛出溢出异常

## 现象与根因

基线 `0165fd471`：探活写入处理器直接调用 `float()`，布尔值被转为数字，
`"NaN"` 和 `"1e400"` 转成非有限值后也能通过服务的 `<= 0` 检查。
用注册处理器、未启动的真实探活服务及临时 YAML 模板回读，三者分别写入 `1.0`、`nan`、`inf`。
数组和超出浮点范围的整数则得到 `INTERNAL_ERROR`。微信已有有限数判断，但超大整数转换先抛
`OverflowError`，尚未进入返回 `BAD_REQUEST` 的分支。

## 修复和验证

不能只在 YAML 层拒绝，因为那时运行配置已经改变。改在[Web 数值解析](../../../features/F_20261228_2321_web-config-finite-numbers.md)
时处理非法输入，保留各处理器的错误响应逻辑。

2026-12-28，Windows / Python 3.14。`test_app_web_handlers.py` 中两个 `test_probe_` 用例及
`test_channel_wechat_set_conf_rejects_invalid_numeric` 共九个场景，基线六个失败，候选全部通过。
另在临时模板上交替调用 `health_check.set_conf` 和 `heartbeat.set_conf`：先写入 `"2.5"`，
再传 `"NaN"`、`"1e400"`、`true`、数组、零、负数和超大整数，七次均返回 `BAD_REQUEST`，
服务和文件回读都保持 2.5；后续正常写入 30 成功。缓存刷新使用替身。

## 检视修订（2026-12-29）

首版仍将 `"30"` 和 `"2.5"` 视为合法间隔。对两个入口分别补入这两条拒绝用例，
改前两条均错误返回成功，去掉字符串转换后上述定向测试共 11 项通过。
用 `WebChannel.invoke_method_handler`、未启动的真实探活服务和临时 YAML 再测：
先写数值 `2.5`，再交替提交上述两种数字字符串、首版七种非法输入和浮点 NaN、无穷值。
11 次均返回 `BAD_REQUEST`，运行配置、文件内容和缓存刷新调用次数不变，随后写数值 `30` 成功。
13 个响应帧均可严格 JSON 编码；连接与缓存刷新使用替身。
