---
id: B_20261231_0817_channel-resave-after-cancel
title: 渠道工厂取消后原值保存未补建实例
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/application]
files:
  - agent_gateway/application/optional_channels.py
  - tests/unit_tests/gateway/test_optional_channels_lifecycle.py
designs: [D-20261231-0806-channel-resave-after-cancel]
---

# 渠道工厂取消后原值保存未补建实例

## 现象与定位

在 `8b1b408d1` 的真实配置回调中分别配置普通飞书、企业飞书、小艺。使用实际配置类和替身渠道，
第二个应用 B 加载模块时取消保存，再释放导入线程。`set_conf` 和 `set_config` 共六个场景
再次保存同一配置后都只有 A 在注册表中。模块加载总计两次，B 仍显示 `STARTING`。
标记整族强制重启可以恢复 B，但 A 也停止了一次。这里验证的是取消后的再次保存，不是导入速度。

管理器按约定保留可见值。装配方在首次等待前覆盖检测快照，工厂取消又绕过了普通异常分支，
留下未注册的记录。再次保存时快照相等，连按键比对也没执行。整表后续尚未执行的族也缺失这次机会。

## 处理与回归

按 [D-20261231-0806-channel-resave-after-cancel](../../designs/active/D-20261231-0806-channel-resave-after-cancel/design.md)
区分已发布配置和未完成装配，回收本次工厂占位。主干首批六项回归五项失败，主动移除 B 的对照通过。
直接按版本重做会使并发同值保存重复重建 Web Proxy；仅等待结束、不及时登记同值写入版本又会阻塞无关保存。
若尚未执行删除就消费其标记，再次取消还会漏删。这些分支均保留在
`tests/unit_tests/gateway/test_optional_channels_lifecycle.py` 中，使用事件控制顺序，检查注册、释放与重复调用。

变更检测、配置版本或工厂交接调整后，按[回调规约](../../specs/application/S_02_channel-config-apply.md)
复测。[实施记录](../../features/F_20261231_0817_channel-resave-after-cancel.md)列出验证版本及限制。
