---
id: F_20261229_2208_upload-preparation-owner
title: 由上传准备请求负责签发前的目录清理
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions_v2/webui]
files: [agent_gateway/extensions_v2/webui/transfers.py, agent_gateway/extensions_v2/docs/specs/S_10_application-settings.md, tests/unit_tests/gateway/extensions_v2/test_gateway_file_transfer.py]
designs: []
design_note: TransferManager 的单模块资源归属修复，沿用既有上传协议及 S_10 不变量。
---

# 上传准备目录只交接一次

2026-12-29，Refs #121。延续 [F_13 的导入取消和卸载边界](../../../agent_gateway/extensions_v2/docs/features/F_13_application-settings-page.md)，
在 [S_10 第 6.5 节](../../../agent_gateway/extensions_v2/docs/specs/S_10_application-settings.md)澄清清理责任。

## 实施

`Upload.preparing` 只存在于进程内，不写入描述符。准备时仍占用名额，复核通过才交给接收与后台清理。
等待建目录、复核失败或取消由 `_prepare_upload` 在包的在途计数内统一收尾。没有把登记推迟到等待之后，
否则并发请求将绕过同连接的上限；不改变已签发凭据的过期、接收中撤销和卸载等待规则。
根因与复现见[故障记录](../bugfix/extensions_v2/B_20261229_2208_upload-preparation-owner.md)。

## 验证

Windows、Python 3.14.0，`306231b8a` 与其上本项差异，`PYTHONPATH` 指向锁定的 agent-core `386ec4188`。
使用 `python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no`：

- 在 `tests/unit_tests/gateway/extensions_v2/test_gateway_file_transfer.py` 只替换传输模块的文件操作入口，
  按事件或后台任务完成控制顺序。用 `--import-mode=importlib` 在原实现上执行新测试，5 项中 4 项失败；
  候选 5 项通过。旧测试函数按重载、重绘、断线各执行 20 次，基线分别出现 3、0、6 次错误码不符，候选 60 次通过。
- 完整传输文件：基线 47 通过、8 失败；候选 50 通过、7 失败。共同的 7 项下载测试在创建目录符号链接时
  报 `WinError 1314`，基线另有上传重载错误码失败。未修改下载逻辑或删除这些测试。
- 同目录传输、运行时生命周期、浏览器桥、请求、应用设置单测和 `tests/integration/gateway/test_listener_tls.py`，
  `-k 'not download_refuses_paths_outside_the_data_directory'` 排除上述 7 项后 150 通过。

未跑全仓、外部 AgentServer 或有符号链接权限的平台。修改建目录、接收或撤销时点时需重验。
