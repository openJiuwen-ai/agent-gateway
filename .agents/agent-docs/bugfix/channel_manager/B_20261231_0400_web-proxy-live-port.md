---
id: B_20261231_0400_web-proxy-live-port
title: 沙箱预热期间端口转移后仍返回旧地址
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files: [agent_gateway/channel_manager/protocol/web_proxy/web_proxy_listen.py, tests/unit_tests/channel/test_web_proxy_channel.py]
designs: [D-20261231-0355-web-proxy-live-port]
---

# 沙箱预热期间端口转移后仍返回旧地址

2026-12-31，Refs #121。`8b1b408d1` 的查询入口把预热前的监听端口当成了预热后的事实。
管理器不存在或已关闭时，查询还通过 `_manager_for` 新建管理器并启动保活任务，绕过挂载项的 watcher 接线。

## 复现

1. 通过 `register_3rdagent_web_method` 注册控制方法。本地监听器将 `openclaw` 绑定到 20000，
   在解析器中用事件暂停预热，请求通过方法表进入。
2. 等待 `reconcile({"claude-code": 20000})` 完成，确认原类型已没有监听，新类型持有该端口，再放行预热。
   原实现返回含 20000 的成功 URL；修复后返回 `NO_WEB_ENDPOINT`，无 URL 或端口。两侧释放回调均执行一次。
3. `close_all()` 后保持开关开启再查。两侧错误码相同，但只有原实现替换了管理器并启动保活任务。
   因此回归不能只断言错误码，还要核对管理器身份与启动次数。

## 回归

在 `test_web_proxy_channel.py` 以 `-k 'never_starts_a_manager or rechecks_port_after_warmup or releases_hold_on_interrupted_reply'`
运行首批 14 项。在原实现中 2 项因新建管理器失败，9 项因通告失效端口失败，3 项对照通过；
修正后 14 项通过。测试只替换底层监听器，使用真实管理器执行变更，不依赖预热时长。
范围和重验条件见[实施记录](../../features/F_20261231_0400_web-proxy-live-port.md)。
