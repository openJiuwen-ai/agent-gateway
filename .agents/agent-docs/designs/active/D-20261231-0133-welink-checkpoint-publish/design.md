---
id: D-20261231-0133-welink-checkpoint-publish
title: WeLink JSON 检查点在替换成功后确认写入
slug: welink-checkpoint-publish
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
tags: [welink, checkpoint]
scope: WeLink 本地 JSON 文件替换与游标及成员缓存更新
related: []
type: D
files: []
---

# WeLink JSON 检查点在替换成功后确认写入

## 目标和边界

Windows 上目标文件被短暂打开时，即使已关闭自己的写句柄，同目录替换也可能返回
WinError 5。共享待办写入直接失败，游标及成员存储还会留下固定临时文件、在内存中
暴露磁盘上不存在的值。下轮轮询与重启后读取同一个游标可能得到不同结果。

这是 WeLink 本地文件发布的一项新决定。涵盖共享读取器和独立频道的 JSON 检查点、
`CursorStore.set` 和 `MembershipStore.set`。保留路径、UTF-8 内容、同步调用、异常
契约和旧导入位置。不处理 SQLite、业务投递重试、跨进程多写者合并、旧线程归属、
多文件事务或强制退出时的恰好一次投递。无专项 spec 或外部 API 调整。

## 方案 A

将已有 `write_checkpoint(path, value)` 的同目录独立临时文件和异常清理放到渠道内
独立模块。读取器继续提供原导入位置；轮询器直接使用底层模块，避免循环依赖。
原来有 `fsync` 的文件仍在替换前同步；游标和成员原本只关闭流，不为每次提交增加
强制刷盘。替换之前构造候选映射，不就地修改已确认缓存。

```mermaid
sequenceDiagram
    participant S as 游标或成员存储
    participant W as 检查点写入器
    participant F as 文件系统
    S->>W: 当前映射加本次更新的副本
    W->>F: 写独立临时文件并关闭
    W->>F: 替换目标
    alt Windows 短暂拒绝
        W->>F: 有界重试同一临时文件
    end
    alt 替换完成
        W-->>S: 成功
        S->>S: 切换到新映射
    else 失败
        W->>F: 清理本次临时文件
        W-->>S: 传播异常，旧映射仍有效
    end
```

只在 `Path.replace` 抛出 `PermissionError` 且 Windows 错误为 5 或 32 时重试。
最多四次替换，间隔 1、2、4 毫秒；成功路径不等待。总请求等待 7 毫秒，不是
墙钟上界。共享读取器已有同步 I/O，故障期间会短暂占用事件循环，限制尝试次数。
不重做序列化、同步、网络调用或投递。其他错误立即透传，耗尽时抛最后一次异常。

整轮重跑可能重放已接收消息；先删除目标会使旧值不可见；直接导入配置模块私有
重试函数会引入无关依赖、扩大重试类型和等待时间。均不采用。保留单写者假设：
独立临时路径只保证各次发布内容完整，不阻止后一次完整写入覆盖前次。

## 验收和交接

- V1：待办、游标、成员各自模拟一次或多次 Windows 拒绝，验证同一暂存文件最终
  发布一次；Windows 另测真实目标读句柄从占用到释放。
- V2：持续拒绝后异常可见，磁盘旧值不变，无暂存残留，当前和新建存储的读值相同；
  后续更新其他群不夹带失败值。
- V3：普通权限错误、写入或同步异常不重试；保留已有并发写、旧格式和重启覆盖。
  按正常发布次数核实额外等待和刷盘成本。
- V4：通过轮询和实际待办恢复验证游标和接收方，不增加业务调用；复验历史 UT 失败项。

无需迁移，回退保持文件可读。2026-12-31 按用户对后续方案的统一授权采用 A，
非单独人工评审。交 `jw-dev` 依次执行故障对照、实现、相关回归，无其他待决项。
