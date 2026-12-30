---
id: B_20261231_0558_agentos-watcher-stop
title: 并发停止提前返回与取消打断监听清理
type: B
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

# 并发停止提前返回与取消打断监听清理

## 触发与根因

在 `8b1b408d1` 上暂停 etcd 客户端 `aclose()`，再调用 `stop()` 会提前返回，
调用 `start()` 能打开第二条连接。取消第一个停止者会中断关闭，但调用方却正常返回。
原因是基类在等待前清空任务引用，又把调用方取消直接传给监听，最后无条件吞掉取消。
自然退出也有关闭窗口，单纯延后摘除无法避免重复取消。

按[方案 A](../../designs/active/D-20261231-0536-agentos-watcher-stop/design.md)区分停止请求与任务结束。
外部停止者等待同一个任务，监听和配置应用回调不等自身。配置刷新直接自停在主干
Python 3.11 触发递归取消，初版改成等待后仍出现两个任务互等；需由配置服务识别应用任务。

## 消费方回归与修正

在回环端口上启动实际代理管理器和两类会话，等注册监听进入关闭再取消重配或直接停机。
主干吞掉取消、客户端未关完，但端口可用；仅修监听后，客户端关完却跳过了管理器，
端口不能重绑、会话未关闭，重配还停在 `STARTING`。旧监听停止报错也会跳过管理器。
重配及回滚现由同一有序清理入口执行，直接停机在收到监听取消时等待剩余清理。

继续从 `ChannelManager.set_conf` 保存启用配置，在 `0e5159a28` 取消重配后原样保存，
两个版本均未重新绑定端口。配置检测快照已经更新，但挂载实际失败。现将挂载的失败状态和
期望配置一起作为重试依据；同值保存恢复原端口，第三次保存不会替换已恢复的管理器。

单独将首次取消推迟到端口或会话关闭，`35fcc58c8` 在两个版本上各有两项失败。
主干回环对照中，阻塞管理器锁时取消会留下端口和两个会话；暂停第一个会话关闭时取消，
端口已经释放，但两个会话都未关。此处不能依赖更早的注册监听抛出取消来启动保护。
统一等待剩余清理后，两种时序均能立即重绑，两个会话都已关闭。

## 证据与限制

Windows Python 3.11.18、3.14.0：主干首批 12 项各 10 失败、2 对照通过；
只改监听时新增 4 项 Web 场景各 3 失败，原始启动错误保留的对照通过。
修正后 19 项（含主监听报错）与 6 项历史用例十轮混排分别通过。真实回环服务观察
客户端关闭、会话关闭和端口重绑，不靠任务字段推断。详见[实施记录](../../features/F_20261231_0558_agentos-watcher-stop.md)。

这是本地复现的生命周期故障，不是历史 CI 失败的归因。未连接真实 etcd 集群；
若监听发起方式、应用任务、挂载释放顺序变化，重验[停止规约](../../specs/agentos/S_04_agentos-watcher-stop.md)中的两侧职责。
