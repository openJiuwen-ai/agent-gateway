---
id: B_20261228_2133_extension-install-rollback
title: 扩展初始化中断后遗留运行时或包存储绑定
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/extensions_v2]
files:
  - agent_gateway/extensions_v2/assembly.py
  - tests/unit_tests/gateway/extensions_v2/test_gateway_extension_runtime_lifecycle.py
designs: []
design_note: 修复既有装配失败降级与单例释放流程，不改公开接口。
---

# 扩展初始化中断后遗留运行时或包存储绑定

WebChannel 在 `init_gateway_extensions` 返回后才设置 `_extensions_installed`。此时之前若被取消，
渠道停机不会替未交接的实例收尾。基线 `974299ddd` 的装配层只在 `runtime.start()` 抛普通异常时关闭它。

用 `test_gateway_extension_runtime_lifecycle.py` 的新增入口用例对该基线做反向验证：

| 中断点 | 原有结果 |
| --- | --- |
| 包存储已绑定，等待导入清理时取消 | `_data_store_bound` 仍为真 |
| 等待本机 CLI 启动时取消 | `get_gateway_runtime()` 仍返回原实例，重试会复用旧渠道 |
| 注册断连钩子抛错 | 异常穿过初始化入口，运行时未关闭 |

这三个用例均在基线上按预期失败。仅在启动处捕获取消也不够：普通失败后直接等待 `shutdown()`，
在清理期间取消可提前释放装配锁。应由仍持锁且持有候选实例的装配层回滚，不要求渠道猜测初始化进度。
本次覆盖进程内运行时，不回滚已写入磁盘的包数据；实施和重验范围见[实施记录](../../features/F_20261228_2133_extension-install-rollback.md)。
