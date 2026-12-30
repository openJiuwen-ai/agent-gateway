---
id: B_20261231_0525_web-proxy-release-binding
title: 代理重配后旧请求漏还或误还实例引用
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files:
  - agent_gateway/channel_manager/protocol/web_proxy/web_proxy_connect.py
  - agent_gateway/channel_manager/protocol/web_proxy/web_proxy_listen.py
  - tests/unit_tests/channel/test_web_proxy_revocation_gate.py
  - tests/unit_tests/gateway/test_web_proxy_router_startup.py
designs: [D-20261231-0515-web-proxy-release-binding]
---

# 代理重配后旧请求漏还或误还实例引用

## 触发与定位

在 `8b1b408d1` 的 `WebProxyMount` 上使用只提供 `resolve_web_endpoint` 和
`release_web_endpoint` 的扩展。`_held_web_resolver` 传 `acquire=True`，端点返回后，
让已注册的 `3rdagent.web` 停在 `send_response`。此时停用代理，再放行或取消应答。

`_reset_web_proxy_state` 先清空 `web_runtime_release` 再关闭动态监听。控制请求不在动态
监听上，退出时 `_release_web_runtime` 重新读取通道，找不到原回调。旧实例的 `task_count`
仍为 1，即使满足时间条件也不能空闲回收。如果另一个扩展已经接管同一通道并为同名业务键
持有一次引用，旧请求会误把新计数从 1 减到 0。后者是用第二个挂载对象构造的切换场景，
不代表默认部署会更换扩展。

## 修复与反例

按[设计 A](../../designs/active/D-20261231-0515-web-proxy-release-binding/design.md)，
在解析之前绑定两个回调，收尾不再读当前挂载。不能仅推迟通道清空，控制请求可能比监听活得更久。
默认 `AgentOSRouter.acquire_web_endpoint` 返回实例专属回调，优先级和调用方式不变。

Windows Python 3.11.18、3.14.0 分别执行：

```bash
python -m pytest --no-cov -q tests/unit_tests/channel/test_web_proxy_revocation_gate.py tests/unit_tests/gateway/test_web_proxy_router_startup.py -k release_binding
```

仅加入新增测试时各 8 失败、2 通过；专属回调和未取得端点是原本正确的两项。修复后各 10 通过。
真实挂载与管理器的补充实验中，旧式扩展在正常结束和取消时都能归还原引用，旧实例可空闲回收，
新扩展的占用保持到自己的释放；默认扩展在两侧均符合预期。环境、方法和限制见
[实施记录](../../features/F_20261231_0525_web-proxy-release-binding.md)。这是本地复现的独立问题。
