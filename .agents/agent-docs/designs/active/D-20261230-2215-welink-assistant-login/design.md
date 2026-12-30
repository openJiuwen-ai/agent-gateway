---
id: D-20261230-2215-welink-assistant-login
title: WeLink 助手扫码终态和一次性回显设计方案
slug: welink-assistant-login
type: D
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-30
updated: 2026-12-30
approved-date: 2026-12-30
domain: channel
modules: [channel_manager]
scope: 单个助手扫码会话的状态查询、绑定保存与凭据回显
files: []
---

# WeLink 助手扫码终态和一次性回显设计方案

## 问题和边界

同事在两个页面查询同一次助手授权时，二维码尚未就绪或已有结果的查询会在取快照时再次获取自己的非重入锁。
两个在途查询又能互相覆盖状态，并且都能在保存前读到未保存标志。目标是让重复查询能返回，
并遵守 `docs/zh/reference/gateway-web-api.md` 对 `channel.welink.assistant_login_status` 的约定：
自动保存，只有本次成功响应能回显访问密钥和秘密密钥（AK/SK）。

沿用本地 Web 入口、企业版拒绝、现有同事连接与配置写入流程。一个进程内的助手会话由当前 Web 事件循环处理，
阻塞请求仍在线程中执行。无外部协议、YAML 或数据迁移；不改变读账号 CLI、手工录入、撤销和会话保留期限。
这是该会话的独立决定，未找到需要替代的既有设计。无待决接口问题。

## 关键决策与取舍

方案 A：助手会话控制轮询结果是否仍有效，按会话串行消费确认的凭据。Web 负责保存和组装回显，
不再直接修改助手状态。既有同事锁仍负责与删除互斥，不能单靠它防止第二个请求再次写入。
只换可重入锁能解开快照死锁，却挡不住迟到结果和重复回显；用渠道全局锁包住轮询则会阻塞无关同事。

```mermaid
sequenceDiagram
    participant Q as 两次 Web 查询
    participant S as 同一助手会话
    participant W as WeLink
    participant B as 连接和配置
    Q->>S: refresh
    S->>W: 锁外查询已就绪的授权码
    W-->>S: 首个确认，发布凭据
    W-->>S: 迟到结果，忽略
    Q->>S: 首个保存者取凭据
    Q->>B: 校验、挂接、写配置、更新运行态
    B-->>Q: 绑定视图
    Q->>S: 清除临时凭据，结束保存
    S-->>Q: 保存者可回显，等待者只取公开快照
```

## 详细设计和实施影响

1. 在 `welink_assistant_login.py` 中，`AssistantLoginManager.start` 仍按同事和账号复用待扫码会话。
   `refresh(self, session: AssistantLoginSession) -> dict[str, str]` 在短临界区获取查询材料。
   未就绪和已有结果时直接返回公开快照；线程锁不跨网络、异步等待或重复获取。网络异常保持可重试。
2. 创建结果和查询结果由 `AssistantLoginSession` 在同一线程锁下发布。只有 `pending` 能接收扫码结果：
   等待保持原状，取消、过期、无效结果进入 `failed`，完整 AK/SK 才进入 `success`。离开等待后清除查询令牌。
   后续响应不能改变终态或替换凭据。快照不含令牌或 AK/SK。
3. `welink_bindings.py` 的助手状态入口对确认结果按会话获取异步保存锁，入锁后重读凭据。
   有凭据的请求调用既有 `_save_welink_connection`，成功后清除临时凭据并仅为该请求合并绑定视图及回显。
   等待者重读到空凭据，只取最新快照。异步锁先于同事锁和授权锁，其他入口不反向获取。
4. 保存抛错时清除凭据、标记 `failed`，不将异常原文写进日志或响应。保存者取消也结束本次授权并传播取消；
   排队时取消不改变保存者。重新扫码使用新会话。已发生的挂接、落盘不能用本地状态回滚，不能在同会话重放。
   响应发送中断后也不补发密钥。保证限于单次授权，不承诺跨进程事务或客户端必达。

## 验证设计与通过条件

| 场景 | 准备和入口 | 通过条件 |
| --- | --- | --- |
| V1 快照 | 暂停创建，同账号再次启动；另查已确认、已拒绝的会话 | 有界返回，无额外请求；不同账号独立 |
| V2 乱序 | 用事件控制两个查询的返回次序 | 首个终态和凭据不被迟到的等待、拒绝或成功覆盖 |
| V3 并发保存 | 通过实际注册的本地方法阻塞首次保存，放入另一查询，再读临时 YAML | 一次挂接和运行态更新，仅一份响应含密钥；重查不再写入 |
| V4 异常 | 注入保存错误、取消和重试，检查返回、日志和存盘 | 无密钥泄漏或重复写入，取消传播；新会话可重新授权 |

由开发阶段在 `test_welink_assistant_login.py` 和 `test_persistent_web_bindings.py` 补充离线回归。
无需真实账号；外部平台可用性不在该证据范围。

## 确认与交接

2026-12-30：按用户对后续方案直接同意并继续开发、测试、检视、正式 PR 的授权采用方案 A。
未进行独立人工评审。以上范围和 V1 至 V4 交给开发阶段，实施证据另记于 features。
