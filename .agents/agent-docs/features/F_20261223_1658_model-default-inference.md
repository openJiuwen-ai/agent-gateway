---
id: F_20261223_1658_model-default-inference
title: 在已隔离的模型条目上推断默认项
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [common]
files:
  - agent_gateway/common/config.py
  - tests/unit_tests/gateway/test_model_resource_helpers.py
designs: []
design_note: 仅调整私有推断函数的副本所有权，不改变模型配置契约。
---

# 在已隔离的模型条目上推断默认项

## 实施与决策

2026-12-23，基于 `24238b728` 的独立重构。`_decrypt_model_entries` 在修复和解密前已经深拷贝，
推断默认项是它的最后一步，也是私有推断函数的唯一调用点。直接在这个副本上按名称分组，
优先取首个严格为 `True` 的下标，否则取组内首项。跳过非字典条目但保留下标。
不用浅拷贝，以免修改嵌套配置；不改变 `load_models_config` 的快照边界和 AgentOS 追加策略。
无独立设计或相关 spec 变更，不替代已有模型选择规则。

## 验证与限制

- Windows、Python 3.14.0，使用钉住的 core `c08d6f8a`、protocol `3d70ab8a` 源码。
  `pytest -q --no-cov -o log_cli=false` 运行 `tests/unit_tests/gateway/` 下的
  `test_model_resource_helpers.py`、`test_resolve_model_config_obj.py`、`test_login_models_bounded.py`
  和 `test_app_web_handlers.py::test_models_get_returns_desensitized_editable_detail`，基线 79 通过，候选 81 通过。
  新增用例覆盖交错分组、非布尔真值、原配置隔离、解密失败回退及 ModelCatalog 中备份模型不抢默认。
- 同进程对比 `get_default_models`，每 5 条同名且第 4 条显式默认，含嵌套 headers 和 stop 列表，
  不启用加密提供者。先核对返回值相同、修改返回值不影响输入，再测 `timeit` 7 轮单次中位耗时和
  `tracemalloc` 单次峰值。10 条（每轮 1000 次）70.0 → 38.4 µs，24200 → 14848 B；
  500 条（每轮 20 次）3514.0 → 1885.5 µs，1211248 → 750920 B。
- 微测不含 YAML 读取或真实解密，不代表端到端延迟。未运行全量测试或交互式 TUI；若调整副本边界需重验输入隔离。
