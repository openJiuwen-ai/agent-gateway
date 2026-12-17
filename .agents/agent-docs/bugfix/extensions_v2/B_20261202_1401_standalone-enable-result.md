---
id: B_20261202_1401_standalone-enable-result
title: 独立 Gateway 扩展重新启用的加载回执
type: B
author: Song Haoran
author_email: song.haoran@h-partners.com
modules: [agent_gateway/extensions_v2, agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/extension_package_handlers.py
  - agent_gateway/extensions_v2/management/registry.py
  - agent_gateway/extensions_v2/runtime.py
  - agent_gateway/routing/e2a_proxy.py
designs: []
design_note: 修复既有启用操作的回执与实际激活语义。
---

# 独立 Gateway 扩展重新启用的加载回执

GitCode openJiuwen/jiuwenswarm #7266 反馈，禁用主题壁纸后再次启用，页面提示 `package did not finish loading`。候选基线为 agent-gateway develop 的 `cfe272c9`。

AgentServer 先选中安装副本并把状态写为 `pending`。原 Web 入口丢弃本域同步返回的加载结果，按包 ID 重读优先记录，将尚在等依赖的包也判成加载失败。现在对本次启用的独立包按 ID、版本核对本域结果，并在相同的请求时限内等候运行时重试。取消或超时只结束本次等待，宿主停机时负责收回加载任务。组合包继续走原有的成员汇总流程。回执契约见 [S_01](../../../../agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md)。

隔离验证还发现，在未配置共享安装报告时，重新启用复用了普通安装流程。安装流程尊重磁盘上次禁用时写下的标志，可以成功保存副本而无需发布处理器。现在显式启用走已有的激活逻辑，成功后重新发布并保存启用标志，普通安装仍尊重包的默认设置。

## 回归证据

- 通过 Web 注册入口、E2A 回执和临时安装状态文件验证目标结果、其他包/版本/组合包的结果、真实失败原因、等待超时、并发禁用或删除、运行时停机。额外断言仅有激活声明时不会误报成功。
- 本机隔离测试台加载标准 `workswarm-theme-2.2.8.zip`，分别启用和关闭共享安装报告，各执行两轮禁用、启用。每一步独立检查 Web 回执、安装记录及运行时中的包版本。启用时实际发布 2.2.8，禁用时卸载运行实例。此项用真实 Gateway 与主题包，AgentServer 回执由测试台模拟。
- Windows 安装版的页面表现仍需随宿主集成复测。
