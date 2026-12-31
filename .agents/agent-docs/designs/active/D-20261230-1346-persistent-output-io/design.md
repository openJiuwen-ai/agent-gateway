---
id: D-20261230-1346-persistent-output-io
title: 持久投递本地附件异步校验设计方案
slug: persistent-output-io
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-30
updated: 2026-12-30
approved-date: 2026-12-30
domain: channel
modules: [channel_manager, application]
scope: 飞书和钉钉持久投递的内置本地附件解析、装配和等待边界
type: D
files: []
---

# 持久投递本地附件异步校验设计方案

## 背景、目标与范围

`MessageHandler` 接到持久投递推送后等待 `ChannelManager.deliver_persistent_result`，
再把投递结果通过 E2A 回执发给 AgentServer。对未上传的本地附件，`application/services.py`
注入的 `resolve_output_file` 会同步检查路径和文件身份、分块读取整个文件并核对摘要。
等待共享磁盘时，同一事件循环无法处理其他会话。目标是只让本条投递等待文件校验。
不改变文件接受条件、渠道选择、回执或 SDK 上传实现。

## 决策与约束

- D-01（方案 A）：装配内置异步入口，保留现有同步解析函数。管理器调用一次解析器，
  结果可等待时才等待。文件模块负责阻塞操作的调度，渠道注册表和发送操作仍在事件循环。
  沿用运行期间稳定的工作区配置，使用默认执行器，不引入单独线程池。
- 方案 B：管理器将所有解析回调提交工作线程。代码较少，但现有自定义回调可能使用
  当前事件循环或非线程安全对象，不能替调用方假定线程安全。整体移走发送也不适用于异步渠道。
- 每次本地附件至多增加一次线程池调度。默认执行器饱和时本条投递仍须等待；
  取消等待不能强制停止已经开始的读取。没有新的配置、持久状态或待决依赖。

## 详细设计

```mermaid
sequenceDiagram
    participant H as 消息处理
    participant M as 渠道管理器
    participant W as 文件校验工作线程
    participant C as 当前匹配渠道
    H->>M: 等待本次投递
    opt 本地附件且没有平台文件键
        M->>W: 逻辑键、摘要、长度
        W-->>M: 已验证的路径或空值
    end
    alt 校验失败
        M-->>H: failed / OUTPUT_FILE_MISSING
    else 正常投递且命中唯一渠道
        M->>C: 等待平台发送
        C-->>M: 投递结果
        M-->>H: 原结果
    end
```

1. `persistent_output.py` 新增 `async def resolve_output_file_async(key: object, file_ref: object,
   size: object) -> Path | None`。通过 `asyncio.to_thread` 调用原同步函数，文件句柄仍由同步函数关闭。
   不在工作线程读取渠道、调度上传或提交回执。
2. `ChannelManager.set_persistent_output_file_resolver` 接受原三参数回调，返回值扩展为
   `Path | None | Awaitable[Path | None]`。`deliver_persistent_result` 按返回值判断，
   保留无解析器、未命中、歧义和错误语义。等待结束后才查当前渠道，不能缓存等待前的实例。
   文本、已有 `file_key`、WeLink 和前置拒绝均不调用文件解析器。
3. `assemble_services` 使用内置异步入口；同步注入仍在原任务执行。异常继续交给上层，
   等待期间取消则传播取消，不再调用渠道或发送成功回执。单次发送仍先验证后投递，
   不承诺跨独立请求排序，也不保证校验完成后文件不会再变化。

## 验证与交接

| 场景 | 通过条件 |
| --- | --- |
| V1 装配与阻塞隔离 | 装配覆盖各部署形态。按已装配的入口模拟慢磁盘，用事件控制返回，确认文件检查不在循环线程且等待期间其他投递能完成。 |
| V2 校验与路由 | 两个渠道读取真实临时文件，匹配时只发送一次，内容不符时不调用渠道。等待期间撤销渠道后不投给旧实例。 |
| V3 兼容与取消 | 同步回调在原线程，平台文件键和文本不解析。取消后放行工作线程，不触发补发。 |
| V4 回执与回归 | 经消息处理入口核对投递结果与关联字段，运行持久投递、装配和依赖守卫，区分平台前置条件失败。 |

更新渠道规约、单进程装配中英文说明和实施记录。可整项回退，无协议或数据迁移。
2026-12-30：依据用户对后续方案的持续授权采用 A，进入开发。无独立人工评审结论。
