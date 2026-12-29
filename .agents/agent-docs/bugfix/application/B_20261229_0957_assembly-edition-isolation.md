---
id: B_20261229_0957_assembly-edition-isolation
title: 应用装配测试把版本替身留在惰性导入的 Cron 工厂
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [application]
files: [tests/unit_tests/gateway/test_application_assembly_contract.py]
designs: []
design_note: 只隔离一个测试的进程级输入，不改变版本判定、选库或对外行为。
---

# 应用装配测试把版本替身留在惰性导入的 Cron 工厂

## 现象与定位

2026-12-29，Windows、Python 3.14.0，干净基线 `7c541de9b`。
同一进程依次执行以下两个节点，12 个装配场景通过，随后选库用例的企业分支得到
`EtcdCronJobStore` 而非 `GatewayDbCronJobStore`。不涉及真实 etcd 或数据库请求。

```text
python -m pytest --no-cov -q -o log_cli=false tests/unit_tests/gateway/test_application_assembly_contract.py::test_service_assembly_preserves_selection_storage_order_and_single_instances tests/unit_tests/gateway/test_cron_db_store.py::test_gateway_factory_picks_store
```

装配首个场景将 `agent_gateway.enterprise.is_enterprise` 替换成返回个人版判断的闭包。
随后在包上替换 `create_gateway_cron_store` 时，读取原值触发 `cron.__getattr__`，
`cron.factory` 首次导入并持有这个闭包。pytest 可以恢复包属性，但不会改写工厂已经绑定的局部名称。
因此后续测试设置企业版环境变量也无法让工厂走企业分支。工厂已提前加载时不一定复现。

## 决策与复测

装配测试在导入前设置 `JIUWENSWARM_EDITION`，由 pytest 按用例恢复。保留真实判定函数，
让先后导入的调用者都在调用时读取同一个输入。不重载模块，不在消费侧再补一个替身，
也不改执行顺序或放宽类型断言。原两个节点在候选正序、倒序均为 13 通过。

同类惰性导入问题先检查生产方被替换时的首次加载点，再以独立 pytest 进程对照两种顺序。
这是测试隔离问题，不改变生产选库契约；扩展验证见[实施记录](../../features/F_20261229_0957_assembly-edition-isolation.md)。
