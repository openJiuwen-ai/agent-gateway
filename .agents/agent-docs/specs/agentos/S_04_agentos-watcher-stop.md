---
id: S_04_agentos-watcher-stop
title: AgentOS 监听停止与 Web 回收规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions/agentos, application, channel_manager/web]
files:
  - agent_gateway/extensions/agentos/client_lifecycle.py
  - agent_gateway/extensions/agentos/registry_watcher/service.py
  - agent_gateway/extensions/agentos/config_updater/service.py
  - agent_gateway/application/web_proxy_mount.py
  - agent_gateway/application/optional_channels.py
  - agent_gateway/channel_manager/web/web_connect.py
---

# AgentOS 监听停止与 Web 回收规约

最近修订：2026-12-31。[设计](../../designs/active/D-20261231-0536-agentos-watcher-stop/design.md)
与[实施记录](../../features/F_20261231_0558_agentos-watcher-stop.md)。

## 监听任务

适用于一个事件循环内的单个 `RegistryWatcherService` 或 `ConfigUpdaterService` 实例。
`enabled` 表示端点已配置，不表示连接就绪。账户吊销订阅有独立的停止规则。

1. `await start()` 在无端点、已有任务运行或清理时不重复启动，也不排队重启。
   旧任务结束后可再次显式启动。尚未首次调度即取消时没有监听循环或惰性连接需要关闭。
2. 外部 `await stop()` 对无任务实例幂等。对同一在途任务只请求一次取消，所有外部停止者
   等它退出。自然退出已进入清理时也不得再取消。配置监听先结束应用任务，再关闭客户端。
3. 监听本身取消不等于等待者取消。等待者被取消时仍等到任务结束，再向该等待者传播取消。
   普通关闭错误传给未取消的在途等待者，不在下一次停止时重放，也不自动重试。
4. 注册回调在监听任务中直接停止自身时以取消退出；配置刷新在应用任务内直接停止时
   只请求监听退出。两者均不能等待自身；外部停止仍遵循第 2 条。

## Web 持有者

`WebProxyMount` 重配先禁用旧代理，再依次停止注册监听和关闭端口管理器。
停止报错仍尝试关闭管理器；半启动失败回收不得覆盖最初的启动异常。
重配取消在清理后传播，挂载标为 `FAILED`，不更新上次成功的 `effective`；
它不是当前就绪证明。已发布配置遵循[渠道配置规约](../channel_manager/S_02_channel-config-rollback.md)。
下一次配置回调仍携带相同的失败目标时，`OptionalChannels` 重新尝试挂载。这不是后台重试。
成功后相同配置不触发重复重建，显式要求强制重启除外。

`WebChannel.stop()` 从停止注册监听到写协程退出期间收到上层取消，仍要收尾管理器、代理会话、
主监听和写协程，再传播取消。未配置注册监听时从管理器清理开始适用。此保证不覆盖更早的扩展
和连接关闭阶段。监听地址与证书策略遵循 [Web TLS 规约](S_03_web_tls_listeners.md)。

本规约依赖回调与关闭操作协作退出，没有强制回收期限；不保证外部直接取消私有任务、
跨任务间接自等或进程强杀后的状态。不改变 etcd 读写格式、配置版本或转发协议。
验证入口为 `test_agentos_etcd_client_lifecycle.py`、`test_optional_channels_lifecycle.py` 和 `test_web_proxy_router_startup.py`
的 `test_watcher_stop_` 用例，参见[故障记录](../../bugfix/agentos/B_20261231_0558_agentos-watcher-stop.md)。
