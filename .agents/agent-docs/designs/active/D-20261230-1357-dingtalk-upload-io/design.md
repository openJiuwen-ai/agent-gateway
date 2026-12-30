---
id: D-20261230-1357-dingtalk-upload-io
title: 钉钉上传的本地文件准备与请求调度设计方案
slug: dingtalk-upload-io
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-30
updated: 2026-12-30
approved-date: 2026-12-30
domain: channel
modules: [channel_manager/im_platforms/dingtalk]
scope: DingTalkFileService 的普通媒体和群空间上传准备
type: D
files: []
---

# 钉钉上传的本地文件准备与请求调度设计方案

## 背景和范围

`DingTalkChannel.start` 为实例装配文件服务。普通文件、图片、音视频及持久投递的附件经
`upload_media` 上传，群空间投递使用 `upload_group_file`。两者均在异步请求中同步读完整文件。
前者还在等待 HTTP 时持有文件，后者需核对文件身份和长度，旧版群空间还要对内容计算摘要。
上游准入校验不负责准备平台上传字节，不能仅靠优化上游解决这一问题。

只调整文件服务中的本地准备边界，不修改渠道选择、调用方的路径检测和去重、凭据策略、
文件接受条件、上传协议、回执或下载服务。沿用同一个异步 HTTP 客户端和已配置的文件大小上限。

## 方案与约束

方案 A 在默认执行器完成阻塞操作，只把值交回原协程。旧版群空间的摘要必须等空间查询后
按需计算，避免让新版承担额外扫描。方案 B 把文件流交给请求层，虽有机会降低内存占用，
但现有签名上传回调接收 `bytes`，也不能保证 HTTP 客户端异步读取普通文件，暂不改变该契约。

```mermaid
sequenceDiagram
    participant S as 文件服务协程
    participant W as 工作线程
    participant P as 钉钉接口
    S->>W: 按上传类型准备源文件
    W-->>S: 关闭文件后返回字节或报告错误
    alt 普通媒体
        S->>P: multipart 上传
    else 群空间
        S->>P: 查询身份和群空间
        opt 旧版空间
            S->>W: 对本次字节计算预检摘要
            W-->>S: 摘要结果
        end
        S->>P: 预检、签名上传、提交
    end
    P-->>S: 平台结果
```

## 详细设计

1. `upload_media` 仍先判定文件存在，再取令牌，最后读取文件。存在性检查和读取分别
   通过 `asyncio.to_thread` 调度，避免无令牌时读文件、无文件时请求令牌。读取和关闭
   在同一工作线程完成。保持 multipart 文件名、MIME、字节、类型和 `media_id` 解析；
   原本返回 `None` 的错误不改分类。
2. `upload_group_file` 在路由校验后等待同步私有函数 `_read_group_file(path: Path, max_size: int) -> bytes`。
   函数只持有路径和大小上限，保留 `lstat`、打开标志、文件身份核对、最多多读一字节及
   `finally` 关闭。读取异常仍映射为 `DingTalkFileUploadError`，失败不查询身份。
   仅旧版空间通过执行器计算既有 MD5 预检值；签名上传使用同一份字节，不重新从路径读取。
3. 默认执行器可能排队。媒体最多两次调度，群文件一次，旧版群空间另加一次。
   多请求并发会同时占用文件内存，不新增缓存或队列；本方案不提供流式上传、全局内存预算或跨请求互斥。
   取消等待不能强停已经开始的磁盘操作，工作线程负责关文件，不得发起网络请求。
   不承诺撤回取消前已经发出的请求。

## 验证与交接

- V1：以事件控制两条路径的真实本地文件操作，证明循环仍可运行，取消后放行，检查关闭和无后续请求。
- V2：经渠道和文件服务检查真实字节、媒体类型、发送目标与回执；文件不存在、无令牌、读取错误不上传。
- V3：覆盖群文件上限和长度变化、旧版预检与新版根目录协议、签名上传及提交。核对预检内容和错误分类。
- V4：运行钉钉、附件、投递及反向依赖回归，区分平台跳过项。更新实施和故障记录。

2026-12-30：依据用户对后续方案的持续授权采用 A。无独立人工评审结论，无待决依赖。
不改变公开 API、持久数据或用户操作方式，可整项回退。
