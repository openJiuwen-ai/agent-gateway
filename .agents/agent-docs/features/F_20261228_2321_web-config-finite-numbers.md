---
id: F_20261228_2321_web-config-finite-numbers
title: Web 探活与微信配置共用有限数解析
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/app_web_handlers.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
designs: []
design_note: Web 模块内落实既有数值输入和 BAD_REQUEST 约定，不改各字段范围和配置格式。
---

# Web 探活与微信配置共用有限数解析

2026-12-28，Refs #121。依据 `docs/zh/reference/gateway-web-api.md` 第 8.4 节和微信配置数值边界。
此项负责 Web 输入转换，不改变[渠道绑定](F_20261222_1113_channel-set-conf-registration.md)或
[保存后的后台任务](F_20261226_1920_web-maintenance-task-owner.md)。

## 决策

把微信校验器内的有限数判断移到同一模块的 `_finite_config_number`，同时处理转换溢出。
探活 `every` 与微信四个数值参数只接受 JSON 数字，已检查的退避参数直接比较。
2026-12-29 按 !1422 检视意见移除首版的数字文本兼容分支。第 8.4 节已规定 `every` 为
number，两个探活入口都不再把字符串隐式转换为数字。
正数、范围、整数及字段间关系仍由原有校验负责。不在整个处理器捕获 `TypeError` 或
`OverflowError`，以免配置保存等内部错误被误报为请求错误。参见[故障对照](../bugfix/channel_manager/web/B_20261228_2321_web-config-finite-numbers.md)。

## 首版验证（2026-12-28）

Windows、Python 3.14，基线 `0165fd471` 加本次改动。`python -m pytest --no-cov -q -o log_cli=false`
运行 `tests/unit_tests/` 下的 `test_web_http.py`、`channel/test_web_channel_user_id.py` 和 `gateway/`
下的 `test_app_web_handlers.py`、`test_web_req_method_routing.py`、`test_channel_sync.py`、
`test_heartbeat_contracts.py`、`test_health_check_service.py`、`test_config_saved_effects.py`、
`test_persistent_web_bindings.py`：789 项通过。反向依赖守卫含测试新增 0 处。

另通过 `WebChannel.invoke_method_handler` 检查入队前的五个响应帧：
探活文本 `2.5` 成功，非法探活和微信请求共四次均为 `BAD_REQUEST`，全部可严格 JSON 编码。
使用模拟连接及渠道管理器，未连接外部渠道或 AgentServer。启动配置、环境变量和存量文件修复不在本次范围内。

## 检视修订验证（2026-12-29）

基线 `c958d3aaa` 加本次改动，Windows / Python 3.14，使用项目锁定的 agent-core 和
agent-protocol 源码，设置 `PYTHONUTF8=1` 后重跑上述九个文件，791 项通过。
默认 GBK 下的九项飞书 YAML 读取失败在未修改的 `67b23aea8` 上同样复现。
反向依赖守卫含测试新增 0 处。字符串拒绝与数值写回见[故障对照](../bugfix/channel_manager/web/B_20261228_2321_web-config-finite-numbers.md)。
