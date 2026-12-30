---
id: B_20261229_2208_upload-preparation-owner
title: 上传准备与后台撤销重复删除同一目录
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions_v2/webui]
files: [agent_gateway/extensions_v2/webui/transfers.py, tests/unit_tests/gateway/extensions_v2/test_gateway_file_transfer.py]
designs: []
design_note: 落实 S_10 第 6 节既有错误码、并发限额与目录清理职责，单模块修复。
---

# 上传目录准备与撤销竞态

2026-12-29，Refs #121。`306231b8a` 在 Windows 上运行 `test_gateway_file_transfer.py`，
重载或断线发生在 `begin_upload` 等待建目录时，偶发返回 `BAD_REQUEST` 而非 `TARGET_INACTIVE`。

## 复现与根因

为计入同连接的并发上限，`_prepare_upload` 在建目录前就登记记录。
`BrowserBridge` 释放包或断开连接时取走记录并调用 `discard_later`，过期和限额淘汰也会安排删除。
此时创建者仍需复核目录和目标，失败后会再次删除同一目录。记录存在不代表目录已交接。

在真实建目录完成而创建请求尚未恢复时改变目标，并等待浏览器后台任务结束。
重载、断线和过期时，原实现均提前删掉准备目录；重绘仅改变目标，未提前删除。
另用事件暂停交接，原实现内部 `receive` 已接受尚未签发的记录。此为进程内状态对照，不代表浏览器已经取得该 ID。

## 修复与验证

目录与目标复核成功才结束准备。撤销仍同步释放名额，准备期间由原请求独占收尾；
已签发的记录继续按包登记后台删除。保留路径检查、错误码与文件操作计数。
回归要求准备期拒收、交接后接收成功，撤销时记录立即消失且只删除一次。
结果见[实施记录](../../features/F_20261229_2208_upload-preparation-owner.md)。
