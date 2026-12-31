---
id: D-20261231-0515-web-proxy-release-binding
title: Web 代理按请求绑定实例释放回调设计方案
slug: web-proxy-release-binding
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-31
updated: 2026-12-31
approved-date: 2026-12-31
domain: channel
modules: [channel_manager]
scope: Web 代理解析端点时选择的扩展与请求退出时使用的释放回调
type: D
files: []
---

# Web 代理按请求绑定实例释放回调设计方案

## 背景、范围与约束

`WebProxyMount` 优先装配 `acquire_web_endpoint`。默认 AgentOS 实现把端点和本次实例的
零参数释放回调一起交给代理。没有该入口的扩展经 `_held_web_resolver` 以 `acquire=True`
解析地址，另提供 `release_web_endpoint(user_id, agent_type)`。后者是本次问题所在：
`3rdagent.web` 等待应答写出时若停用代理，挂载方先清空回调，再关闭监听。
旧请求退出时找不到原回调，活动引用会阻止空闲回收。重新挂载时还可能误用另一回调。

HTTP、流式响应和 WebSocket 隧道也从同一通道取回调。本次只处理解析成功并交给代理的引用；
不调整实例创建、未交付引用的回收、重试、端口选择或配置生效顺序。账户检查仍按
[吊销规约 4.2e](../../../specs/agentos/S_02_auth_revocation_subscription.md)读取实时状态。

## 方案与取舍

选 A：在 Web 代理内部按请求保存一对回调。在同一事件循环中，读取两项之间不让出执行权。
挂载方可立即清空或替换通道上的回调。已取得的引用由原请求持有，按原有时机交还。

```mermaid
sequenceDiagram
    participant R as 旧请求
    participant C as WebChannel
    participant E as 原扩展
    R->>C: 同步读取解析与兼容释放回调
    R->>E: 请求代理端点
    Note over C: 可停用或切换挂载
    E-->>R: 端点与可选专属回调
    Note over R: 等待应答、流或隧道结束
    R->>E: 调用专属回调或原兼容回调
```

方案 B 把清空回调推迟到监听停止后，但控制请求不由动态监听管理，仍可能晚于新挂载结束。
仅在 `_held_web_resolver` 包装返回值则覆盖不到直接注入的解析器和返回 `(地址, None)` 的扩展。
不增加全局请求表或跨请求的锁。代价是每次进入解析阶段保留两个回调引用，最长到流或隧道退出。

## 详细设计

在 `web_proxy_connect.py` 新增内部不可变对象 `_WebRuntimeBinding`。
`capture(channel: Any) -> _WebRuntimeBinding` 同步取得 `web_resolver` 和
`web_runtime_release`，缺失记为 `None`。`web_proxy_listen.py` 的 `_forward_http`、
`_proxy_ws` 和 `handle_3rdagent_web` 各捕获一次。保持原始解析函数及其追踪参数判断；
不把通道、用户凭据或回调绑定写入全局状态。

`async _release_web_runtime(binding: _WebRuntimeBinding, user_id: str, agent_type: str, hold: Any = None) -> None`
只消费该绑定和本次解析结果。无端点或解析异常不交接引用。成功后按以下规则至多调用一次：

| 返回值 | 归还对象 |
| --- | --- |
| 地址与专属回调 | 只调用专属回调，不传参数 |
| 地址或 `(地址, None)` | 按解析时的业务用户和 Agent 类型调用当时的兼容回调 |
| 当时没有兼容回调且没有专属回调 | 无动作，不借用后来装配的回调 |

普通应答和隧道由原 `finally` 归还。事件流由 `close_stream` 接管，原请求退出时不重复释放。
已取得端点后写出失败或取消仍走同一收尾。保留回调普通异常记日志、不重试、不换回调的处理。
不修改公开导出、扩展签名、配置或持久化格式，可独立回退。开发时同步 Web 代理引用规约。

## 验证与限制

| 编号 | 操作与通过条件 |
| --- | --- |
| V1 | 在解析未返回时替换回调，在 HTTP、隧道和控制入口确认只归还原持有方；下一请求用新持有方 |
| V2 | 流交接后重配，流结束前不释放，结束或断开后只归还一次；原上游和吊销登记照常退出 |
| V3 | 覆盖专属回调、原回调缺失、空结果及取消；不误用新回调、不改变现有响应和错误处理 |
| V4 | 真实挂载和管理器、替身平台：应答期间停用代理，两种扩展入口均由一次占用回到零，满足空闲条件时能回收 |

无待决项。兼容回调自身只按用户和类型查找时，不能据此获得实例代次隔离，需由扩展提供专属回调。
不保证第三方回调内部失败或再次被取消后已完成释放，不处理跨线程改写通道。

## 确认与交接

2026-12-31：按用户对后续方案 A 的持续授权进入开发，未另行组织人工评审。交接 V1 至 V4；
实际实现、验证及偏差由实施记录维护。
