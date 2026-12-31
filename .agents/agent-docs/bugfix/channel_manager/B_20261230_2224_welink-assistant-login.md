---
id: B_20261230_2224_welink-assistant-login
title: WeLink 助手扫码重查卡死及并发重复回显
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_assistant_login.py
  - agent_gateway/channel_manager/web/welink_bindings.py
  - tests/unit_tests/gateway/test_welink_assistant_login.py
  - tests/unit_tests/gateway/test_persistent_web_bindings.py
designs: [D-20261230-2215-welink-assistant-login]
---

# WeLink 助手扫码重查卡死及并发重复回显

## 故障与根因

`2616fd3d5` 上，`refresh` 在二维码未就绪或已有结果时持非重入锁调用同样取锁的 `snapshot`。
并发查询则各自从锁外返回，没有检查会话是否已完成。Web 在异步保存前读 `saved`，在保存后才置位；
同事锁只能让两个写入先后执行，两个响应都能带上密钥。保存抛错还会把异常原文写入快照。

## 修复与验证

按 `D-20261230-2215-welink-assistant-login`，会话只接受首个扫码终态，取快照前释放锁。
保存者在会话级异步锁内读取凭据，退出时清除；失败或取消不再重试同次保存。仅改用可重入锁无法防止重复回显。
`docs/zh/reference/gateway-web-api.md` 已有一次性回显约束，不新增全局规则。

2026-12-30，Windows / Python 3.11.18，原主干上用有界锁检测到 3 次递归加锁，受控乱序的 4 个用例出现终态或凭据被覆盖；
真实注册的 Web 方法配合模拟授权和同事服务，另 4 项分别复现双回显、挂接失败透传异常、落盘后失败和取消残留凭据。
修复后均通过，运行范围和重复验证见 `F_20261230_2224_welink-assistant-login`。
运行态更新失败时 YAML 可能已经落盘；重查不能重放写入。未验证外部平台、跨进程恢复和客户端实际收件。
