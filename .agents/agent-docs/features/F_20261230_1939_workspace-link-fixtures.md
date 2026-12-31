---
id: F_20261230_1939_workspace-link-fixtures
title: 托管工作区路由测试使用可验证的目录重定向
type: F
author: mingo007
modules: [tests/unit_tests/extensions]
files: [tests/unit_tests/extensions/_workspace_links.py, tests/unit_tests/extensions/test_adx_router.py, tests/unit_tests/extensions/test_agentos_router.py]
designs: [D-20261230-1936-workspace-link-fixtures]
author_email: maoqiming1@huawei.com
---

# 托管工作区路由测试使用可验证的目录重定向

2026-12-30，基于 `2616fd3d5`，Refs #121。按[设计](../designs/active/D-20261230-1936-workspace-link-fixtures/design.md)
调整两个测试文件的准备步骤，未修改生产路径判定、默认权限、收集范围或全局夹具。

## 实施与边界

`link_workspace_directory` 对现存目录先尝试符号链接，只有 Windows 创建符号链接报 1314
才使用目录联接。`samefile` 验证公开入口确实能访问目标。不可达和目标类型变化按平台构造，
保留 POSIX 相对链接与缺失中间目录的检查。不能把联接当作任意链接的等价替代，见
[故障记录](../bugfix/extensions/B_20261230_1939_workspace-link-fixtures.md)。

## 验证

Windows Python 3.11.18、3.14.0 运行 `python -m pytest --no-cov -q -o log_cli=false`
及 `tests/unit_tests/extensions` 下 `test_adx_router.py`、`test_agentos_router.py`，
各 313 项通过、零跳过。V1 至 V4 覆盖五个节点，包括两类公开挂载路径、不可达时无创建调用、
父段解析后的公开路径和文件类型错误。另以局部替身验证已存在、普通权限、其他系统错误和
未实现异常原样传播且不创建联接。反向依赖守卫相对基线新增 0 处。

本地没有创建 Windows 符号链接的特权，未验证有特权的 Windows 分支、Linux 候选、
外部 ADX 服务或全仓。POSIX 路径仍须由对应平台复验。

## 2026-12-30：补验默认临时目录

上面的首轮回归使用工作盘 `--basetemp`。针对默认临时目录中的建目录失败，调整 ADX 夹具的
初始化写入位置，不改 V1 的相对根输入和公开路径断言。`e9b35fe2a` 加此修订，在本机不指定
`--basetemp` 重跑同一组路由测试，Python 3.11.18、3.14.0 各 313 项通过，零跳过。
