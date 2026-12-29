---
id: B_20261229_1050_revocation-task-finalization
title: 吊销订阅任务收尾阻断 Python 3.14 严格导入
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions/agentos]
files:
  - agent_gateway/extensions/agentos/auth_revocation/service.py
  - tests/unit_tests/extensions/test_agentos_auth_revocation_service.py
designs: [D-20261210-1341-agentos-auth-revocation]
---

# 吊销订阅任务收尾阻断 Python 3.14 严格导入

2026-12-29，在 Windows、Python 3.14.0、`c958d3aaa` 上，将 `PYTHONPYCACHEPREFIX` 指向空目录，
设置 `PYTHONDONTWRITEBYTECODE=1`，执行 `python -m pytest --no-cov`，选择 `tests/unit_tests/extensions/`
的 `test_agentos_auth_revocation_service.py` 和 `test_agentos_auth_revocation_assembly.py`。
两个文件都在收集阶段失败：`service.py:374` 的 `finally` 中含有 `return`，
仓库告警策略把 `SyntaxWarning` 提升为 `SyntaxError`。只禁止写缓存不能阻止读取已有字节码。

`_run` 原先用两次身份判断分别决定清空任务槽和写入停止状态。第二处用提前返回跳过写入，
还会压掉非持有者离开时正在传播的异常。`stop()` 已同步关闸，只在任务结束后才补清理，
正常停止时并没有提前换掉持有者。把两次写入放在同一身份判断里即可，不需要从 `finally` 返回。

回归 `test_restart_waits_for_the_stopping_subscription_to_exit` 在读取快照时延迟响应取消，
验证停止超时后仍由原任务占用槽位、重复启动不接管、释放后原任务以取消结束，随后新订阅可以就绪。
不要求改动调用方或放宽仓库告警。范围和结果见[实施记录](../../features/F_20261210_1341_agentos_auth_revocation_subscription.md)。
