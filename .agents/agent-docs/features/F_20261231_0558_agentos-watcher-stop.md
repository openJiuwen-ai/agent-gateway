---
id: F_20261231_0558_agentos-watcher-stop
title: 两类 AgentOS 监听共享停止等待与 Web 回收
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions/agentos, application, channel_manager/web]
files:
  - agent_gateway/extensions/agentos/client_lifecycle.py
  - agent_gateway/extensions/agentos/config_updater/service.py
  - agent_gateway/extensions/agentos/registry_watcher/service.py
  - agent_gateway/application/web_proxy_mount.py
  - agent_gateway/application/optional_channels.py
  - agent_gateway/channel_manager/web/web_connect.py
  - tests/unit_tests/extensions/test_agentos_etcd_client_lifecycle.py
  - tests/unit_tests/gateway/test_web_proxy_router_startup.py
  - tests/unit_tests/gateway/test_optional_channels_lifecycle.py
designs: [D-20261231-0536-agentos-watcher-stop]
---

# 两类 AgentOS 监听共享停止等待与 Web 回收

## 决策与实现

2026-12-31，在 `develop@8b1b408d1` 上实施[方案 A](../designs/active/D-20261231-0536-agentos-watcher-stop/design.md)。
本次新增[停止规约](../specs/agentos/S_04_agentos-watcher-stop.md)，不替代账户吊销、Web TLS 或渠道配置规约。

`EtcdWatcherServiceBase` 持有监听任务直至结束，统一决定停止请求和完成后的摘除。
通过 `asyncio.wait` 观察任务，不将等待者取消传给客户端。子类只标记自然清理入口并按原顺序关资源。
直接从监听回调停止时同步退出，避免推迟的取消落在客户端关闭上；配置服务单独识别应用任务，
不靠任务名称或配置内容判断。完成回调按身份清理，异常日志仅补充类型。

按同日修订补足 Web 持有者：`WebProxyMount` 的重配和半启动回滚复用 `run_shutdown`，
不为无资源的重配创建任务。`WebChannel` 在注册监听阶段之后创建并等完一个清理任务，
主监听报错仍收尾写协程。全局停机仍由 `application.single` 编排。
新增等待发生在停止或重配时，可能延长代理族锁占用至客户端关闭；不增加逐请求或逐帧操作。
未改动对外协议、依赖和配置，无数据迁移。与修订后的方案无其他偏差。

## 验证范围

Windows，Python 3.11.18 / 3.14.0，分支 `codex/agentos-watcher-stop-20261231`。
使用现有虚拟环境和锁定依赖，`python -m pytest --no-cov -q`，关闭控制台日志。
基线与开发中间版本的失败及成因见[故障记录](../bugfix/agentos/B_20261231_0558_agentos-watcher-stop.md)。

- `tests/unit_tests/extensions/test_agentos_etcd_client_lifecycle.py` 与
  `tests/unit_tests/gateway/test_web_proxy_router_startup.py` 的 `-k test_watcher_stop_`
  覆盖并发、自然退出、取消、自停、重启、Web 资源顺序及错误优先级。19 项与此前失败的
  Runtime、登录模型和 AG-UI 共 6 项按十种顺序混排，两版各 250 次通过。
- 扩展至两类服务、配置应用、网关装配与停机、代理、监听、写协程、配置回滚和上述历史用例所在
  18 个 UT 文件，两版各 539 项通过，按类名及用例名核对一致。另跑
  `tests/integration/gateway/test_listener_tls.py -k test_web_proxy_` 各 3 项通过，
  覆盖单向 TLS、证书复用、HTTPS/WSS、明文拒绝和端口释放。反向依赖守卫存量 5 处，无新增。
- 仓外回环实验：aiohttp 模拟 range/watch，实际两类客户端和服务连接，暂停 httpx 关闭。
  正常、取消、重启共六组均等到关闭，无重复连接，显式重启成功。隔离循环执行配置回调自停，
  客户端关闭、无遗留任务。
- 实际 `WebPortManager`、Uvicorn 动态端口与两类 aiohttp 会话，监听使用可暂停关闭的替身客户端。
  重配及直接停机分别取消一次、两次，均在返回取消时立即重绑成功、会话关闭，停机路径完成写协程收尾。

同日追加 V8：`0e5159a28` 上两个版本的 `test_watcher_stop_cancelled_reload_retries_unchanged_web_proxy`
都在同值保存后仍为 `FAILED`。`OptionalChannels` 现通过挂载失败状态和本次目标识别未生效的保存，
不另设一次性标记，不修改已发布配置或其他渠道的比较规则。`ChannelManager.set_conf` 回环验证：
新提交前相同目标未恢复端口，修正后两版都能再绑定原地址，之后相同保存复用管理器。
两版上述 18 个文件各 540 项通过；20 个新增和 6 个历史用例十轮混排，各 260 次通过。

同日追加 V9：`35fcc58c8` 只在取消先落在注册监听时保护剩余清理。现直接停机固定使用
一个任务，覆盖无监听及首次取消落在端口、会话的情况。两版真实回环验证端口和会话释放，
最终 18 个文件各 542 项通过，新增两项与前述用例十轮混排各 280 次通过。此改动不保护更早的扩展或连接停止步骤。

未对真实 etcd 集群、AgentServer、企业部署或不配合退出的第三方回调做联调。
监听的交付任务、配置刷新方式、挂载或停机顺序变化时需重新验证两端，不能只重跑客户端用例。
