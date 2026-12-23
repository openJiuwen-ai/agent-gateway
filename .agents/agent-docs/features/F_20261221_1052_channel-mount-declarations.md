---
id: F_20261221_1052_channel-mount-declarations
title: 通道挂载声明与回调装配收敛
type: F
author: d-0771
author_email: dingyichen1@huawei.com
modules:
  - agent_gateway/application
  - agent_gateway/channel_manager
  - tests/unit_tests/gateway
files:
  - agent_gateway/channel_manager/catalog.py
  - agent_gateway/channel_manager/channel_manager.py
  - agent_gateway/application/channel_runtime.py
  - agent_gateway/application/optional_channels.py
  - tests/unit_tests/gateway/test_channel_catalog.py
  - tests/unit_tests/gateway/test_channel_runtime.py
  - tests/unit_tests/gateway/test_optional_channels_lifecycle.py
designs: []
design_note: "方案二（统一启动期通道挂载模型）中与启动装配 profile 改动无冲突的通道声明、回调装配与 A2A 运行记录部分；设计依据为本地临时文档，未入库。"
---

# 通道挂载声明与回调装配收敛

在通道目录中补充启动期挂载声明，并让运行记录与注册适配器消费这些声明，为后续统一挂载循环提供纯数据基线，不改变对外启动顺序、监听端口与配置键，也不改变除 A2A 外各通道的停止顺序与停止语义。

目录声明覆盖配置来源、监听归属、入站方式、启动阶段、停止等待方式、族级资源前置停止、失败隔离与重试标记；`ChannelSpec` 默认继承对应族的声明，显式传入可覆盖单实例语义。`adapter_for_inbound` 按声明选择共享入站、自带入站、外部入站适配器，`NONE` 表示不注册为独立消息通道。`ChannelManager` 将默认入站与自定义入站两条注册路径的入站回调、群扇出、事件上报和附件落盘回调装配收敛到同一入口。

A2A 从私有 `_a2a_channel` / `_a2a_task` 字段迁入 `_runtimes` 运行记录，启动仍保持同步构造与非阻塞后台启动，停止改走统一停止路径并按 `ChannelKey` 精确注销，不再误删同 `channel_id` 的其它实例键。`stop_channels` 的后台等待族集合改为从目录停止声明派生，消除硬编码。

A2A 停止行为变化（兼容性影响）：改走统一停止路径后，运行任务取消等待使用 5s 超时；通道 `stop()` 通过挂载声明 `stop_timeout_sec=None` 保留基线的无超时优雅退出等待，避免统一 10s 超时截断 uvicorn 退出等待而跳过 `_pending` 唤醒与清理，导致在途请求回复丢失。超时或异常改为记录 warning 日志并继续注销与清理，不再向调用方抛出（原 `stop_a2a` 直接 `await channel.stop()` 且异常向上传播）；兼容性影响仅限于进程内部停机/重启流程（`single.py` 调用点，无对外 HTTP/RPC 契约变化）：`stop_a2a()` 调用方不再因 A2A `stop()` 异常中断后续 protocol/TUI/Web/`services.stop()` 及重启步骤。停止时先取消未完成的启动任务再清理运行记录，避免启动与停止竞态重新写入 `_runtimes`；注销前校验精确键仍由本实例占用，启动任务被取消或注册冲突跳过时不会误删同键其它实例。停止阶段仍保持先停 A2A 再停其余组件的顺序不变。`inbound_mode`、`stop_mode` 与 `stop_timeout_sec` 已有生产消费方，其余挂载声明字段为后续统一挂载循环预留。

验证：`.venv/bin/python -m pytest tests/unit_tests/gateway/test_channel_runtime.py tests/unit_tests/gateway/test_channel_catalog.py tests/unit_tests/gateway/test_channel_catalog_coverage.py --no-cov -q`（37 passed）；`test_optional_channels_lifecycle.py`（81 passed）；通道管理相关四个用例文件（30 passed）。未运行全量单测与集成/黑盒测试。

遗留：Web/TUI/ACP 的 spec 挂载接入与统一启动/停止循环、Web Proxy 代理挂载项、初始配置并入 reconcile 依赖启动装配 profile 改造合入后再接入；本次仅完成声明、适配器与 A2A 运行记录迁移。
