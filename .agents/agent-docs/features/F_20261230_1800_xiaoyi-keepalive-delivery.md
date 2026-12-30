---
id: F_20261230_1800_xiaoyi-keepalive-delivery
title: 小艺团队路由按保活写入结果续期
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/im_platforms/xiaoyi]
files:
  - agent_gateway/channel_manager/im_platforms/xiaoyi/xiaoyi_connect.py
  - tests/unit_tests/gateway/test_xiaoyi_team_delivery.py
designs: []
design_note: 在小艺通道内落实保活成功才续期的既有规则，不改变平台帧、窗口配置或推送协议。
---

# 小艺团队路由按保活写入结果续期

## 决策

`_send_agent_response` 捕获写入异常后保留日志并返回失败，状态帧发送将结果传回保活循环。
普通状态和终态的调用方仍按原规则处理。保活循环对每个活跃用户快照双路连接，写入前和续期前
都核对当前路由；至少一路成功且仍是同一条目才更新 `last_seen`。首路成功不跳过另一路。
额外检查只在保活周期内执行，不给正文逐帧增加等待或重试。

不把单路失败视为离线，也不重发结果未知的正文。写入成功只代表本地 WebSocket 接受发送。
活动超窗后仍由 `_send_team` 选择推送，后续处理沿用[每用户推送任务](F_20261228_2117_xiaoyi-push-window-owner.md)。

## 验证与限制

2026-12-30，Windows、Python 3.14.0，`develop` 基线 `2616fd3d5`。开启 `PYTHONASYNCIODEBUG=1`，
`test_xiaoyi_team_delivery.py -k keepalive` 6 项通过。`pytest --no-cov` 运行 `tests/unit_tests` 的
`test_*xiaoyi*`、`test_im*`、`test_*channel_manager*`、`test_*channel_catalog*`、join 校验、
协议运行时导入、渠道派发、可选渠道生命周期、fanout 来源回退、实时派发及订阅清理，
共 36 个文件 680 项通过。含测试的反向依赖守卫无新增。
见[对照证据](../bugfix/channel_manager/B_20261230_1800_xiaoyi-keepalive-delivery.md)。

未联调真实小艺、手机、TLS 或 AgentServer。未改变活跃窗口内业务帧发送失败时的投递策略；
若修改双路写入、路由释放或在线窗口，需要重验超窗投递与路由替换。
