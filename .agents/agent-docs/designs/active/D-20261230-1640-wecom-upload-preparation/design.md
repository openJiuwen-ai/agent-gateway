---
id: D-20261230-1640-wecom-upload-preparation
title: 企微出站文件准备与连接归属设计方案
slug: wecom-upload-preparation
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
modules: [channel_manager/im_platforms/wecom]
scope: 企微显式文件事件的本地读取、上传与发送边界
files: []
---

# 企微出站文件准备与连接归属设计方案

## 背景和目标

`ChannelManager` 等待 `WecomChannel.send` 处理 `chat.file` 或 `chat.media`。
通道同步探测路径，文件服务在同一个事件循环整读文件，直到 SDK 接手才可能拒绝超限内容。
慢盘会拖住无关协程。服务绑定创建时的客户端，但通道在上传返回后重新读取当前客户端，
等待期间若实例重启，就可能使用新客户端发送旧素材。常规热重配也可直接替换通道实例。

本次集中解决一次上传的准备和交接。不改会话路由、路径授权、下载、SDK 重连和分发并发度。
这是独立出站决定，不替代 [企微入站下载记录](../../../features/F_20261222_1635_wecom-media-download.md)
或 [钉钉上传规约](../../../specs/channel_manager/S_04_dingtalk-upload-io.md)。

## 约束和取舍

锁定的 `wecom-aibot-sdk` 1.0.8 的 `WSClient.upload_media` 要求完整字节，最多 100 片，
每片 512 KiB。以此限定单次准备上限，不复用 `max_download_size`。空内容仍交给 SDK。
版本范围内其他实现的限制未逐一验证；调整 SDK 时需核对该常量。无待决设计项。

方案 A：每个待发送路径只安排一次线程工作，文件服务独占文件，通道保留连接有效性判定。
仅转移 `read()` 会遗漏路径探测、打开与关闭；把整个上传移出事件循环会跨线程调用 SDK。
不绕开 SDK 自行实现分片、重试和回执处理。

```mermaid
sequenceDiagram
    participant C as 企微通道
    participant F as 文件服务
    participant W as 工作线程
    participant S as 本批客户端
    C->>F: 原路径、媒体类型、有效性检查
    F->>W: 检查并有界读取
    W-->>F: 关闭后交还字节
    opt 原通道仍允许上传
        F->>S: upload_media
        S-->>F: 素材标识
        F-->>C: media_id
        opt 仍可发送
            C->>S: send_media_message
            S-->>C: 正常返回后记录原路径
        end
    end
```

## 详细设计与兼容

1. `wecom_connect.py` 的 `_send_file_message` 捕获本批客户端和服务，按原接收者优先级、
   请求 ID 与路径字符串处理文件。下一项前、读取后、发送前用同一同步判断：
   未在停机、允许发送、原服务及客户端仍为当前对象、客户端已连接。失效则不再推进本批。
2. `wecom_file_service.py` 新增内部 `_read_upload_file(file_path: str) -> bytes`。
   在工作线程跟随既有符号链接语义检查普通文件及大小，打开后核对描述符身份与长度，
   最多读取预检长度加一个字节，实际长度不符即拒绝。成功和异常都在工作线程关闭。
3. `WecomFileService.upload_file(self, file_path: str, media_type: str, *,
   can_upload: Callable[[], bool] | None = None) -> str | None` 仍为协程。
   等待线程后在事件循环调用可选检查，再将字节、原文件名和类型交原 SDK。
   旧的两参数调用仍可用。读取或上传失败、缺标识或检查失败不产生可发送结果。
   单项失败可继续其他文件；发送异常不记成功。取消向调用者传播，迟到字节不触发上传。

不新增配置、依赖或持久数据；通道和文件服务一起回退。既有消息格式及串行等待保持不变。
本次不承诺一致快照、并发请求互斥或中止已进入 SDK 的操作。工作线程可能在取消后才完成；
SDK 内部摘要计算仍在事件循环执行。同一 SDK 客户端的内部重连不视为新实例。

## 验证与交接

| 场景 | 操作与通过条件 |
| --- | --- |
| V1 准备与交付 | 两类事件经 `send`，记录文件操作与 SDK 线程、参数和顺序。文件先关闭，只有 SDK 在原循环；超限不读，边界可读。 |
| V2 中断 | 用事件暂停读取或上传，触发取消、停机、断连或更换客户端。释放后文件关闭，未开始的上传、消息和剩余文件不再发起。 |
| V3 失败与兼容 | 覆盖文件变化、不可用、上传与发送失败、重试、禁用、去重及路由回退。按原路径仅记成功，核对 SDK 离线载荷。 |

交接 `jw-dev`：先从通道入口建立回归，再实施服务与通道的交接，维护模块规约、故障与实施记录。
本地替身和离线 SDK 不代表真实企业账号送达。

## 评审与修订

2026-12-30：按用户对方案 A、详细设计后继续开发与交付的持续授权推进，未另行组织人工评审。
