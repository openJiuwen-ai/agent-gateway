---
id: B_20261230_1806_pr1511-peer-foundation
title: PR 1511 Peer 基础连接生命周期与信任回归修复
type: B
author: simonkorl28
author_email: machuan6@huawei.com
modules: [agent_gateway/peer, agent_gateway/extensions]
files:
  - agent_gateway/extensions/sdk/__init__.py
  - agent_gateway/peer/connections.py
  - agent_gateway/peer/identity.py
  - tests/unit_tests/peer/test_review_foundation.py
designs: []
design_note: 按现有 Peer SDK 契约修复检视确认的边界问题并补充回归，无独立新设计。
---

# PR 1511 Peer 基础连接生命周期与信任回归修复

## 检视来源与现象

2026-12-30 通过 `curl --noproxy "*"` 直连读取 [PR !1511](https://gitcode.com/openJiuwen/agent-gateway/pull/1511) 的最新一轮检视。该轮确认上一轮缺失 `bindings.py` 的问题已修复，新增两项 P2 和三项 P3；本轮基线为首提交 `ac6fb7afb`。

新增行为回归在修复前运行 23 项，其中 10 项失败、13 项通过：公开 SDK 未导出 `NotPublished`；空 TLS 节点表流入证书配置、未知节点抛 `KeyError`；已失效、已关闭或重复的 `ready()` 发出虚假上线通知；非单调 TTL 的过期记录不能及时清理。验签、任务取消等分支原实现可以工作，但此前没有覆盖，新增回归对这些路径补齐保护。

## 根因、决策与现行边界

1. `NotPublished` 加入 SDK 懒加载导出及 `__all__`，公开异常与 `PeerPort` 约定一致。
2. `ready()` 只接受当前映射中的连接，要求宿主未关闭、socket 未关闭、link 尚未就绪。旧代次和重复通知直接忽略，不改事件或再次通知订阅者。
3. 空节点表在加载证书前拒绝；未知节点、缺少证书与不匹配指纹统一抛 `PermissionError`。CA、双向 TLS 和逐节点指纹要求保留。
4. 重放窗口检查全部到期项，不依赖插入顺序与 TTL 顺序一致。保留原有容量上限，重复帧与窗口满分别报错；遍历范围受该上限限制。
5. 补充实际行为测试：sender/recipient/key_id 绑定、密钥与签名提供者调用、签名和验签后的身份复检、无效签名、重复帧/容量/过期、接收帧大小与并发上限、失败任务计数、关闭取消任务和 `1001` 关闭 socket、入站路由及未知节点拒绝。

未新增可选依赖降级、导入异常包装或密码学实现；未把测试需求推迟到后续提交。未引入第二套重放索引，以保持当前有界结构和生命周期简单；清理语义由混合 TTL 回归锁定。

## 验证与范围

Windows Python 3.12，使用本仓 `.venv` 和 `PYTHONUTF8=1`。首提交不依赖后续编译器、驱动、信箱文件。

- 修复后 Peer 专项：31 项通过，含新增的 24 项回归；缺证书用例为修复后额外补充。
- 首提交加现有应用装配、注册与启动顺序：100 项分项验证通过。首轮 98 项通过，Web 导入和 personal 装配两项触发原有 25 秒子进程超时；保留原限制定向重跑两项及全部 Peer 回归，33 项在 6.89 秒内通过，未改无关实现或超时限制。主测试命令为 `python -m pytest tests/unit_tests/peer tests/unit_tests/gateway/test_application_assembly_contract.py tests/unit_tests/gateway/test_configured_agent_client_registration.py tests/unit_tests/gateway/test_control_startup_priority.py --no-cov -q -o addopts='' --asyncio-mode=auto`。
- 本轮网页、红绿回归 JUnit 与本机临时文件位于 `D:/OAP-design/.tmp/pr1511-review/`，未提交网页、配置、凭据或日志。网页访问显式禁用代理，未改系统代理。

本记录证明基础单元的状态和调用边界；TLS 对象与签名提供者在该单元使用测试替身，不代表真实组织账号、模型或远端 WSS 验收。后续修改回调、TTL、校验或提交边界时需重跑相应回归。

## 防错模式与遗留

异步上线回调必须与丢失回调使用同一连接身份栅栏，且同一代次只通知一次。清理测试需要保留活动任务和活动 socket，断言取消与实际关闭，而不是提前 `lost()` 后仅验证空集合。异步关闭测试有超时，避免取消回归造成测试无限等待。无本轮未处理的检视项。
