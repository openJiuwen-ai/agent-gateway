---
id: B_20261218_1600_login-models-block-model-list
title: 登录服务卡住时 models.list 整体超时
type: B
author: zhangfuzhi
author_email: zhangfuzhi2@huawei.com
modules: [agent_gateway/auth]
files: [agent_gateway/auth/model_catalog.py, agent_gateway/auth/service.py, agent_gateway/auth/account_kit.py, agent_gateway/common/config.py, tests/unit_tests/gateway/test_login_models_nowait.py]
designs: []
design_note: 无独立 D，方案由用户确认后直接实施；消费方改动见 jiuwenswarm 仓 B_20261218_1600_login-models-block-model-list。
---

# 登录服务卡住时 models.list 整体超时

## 现象与影响

登录免费模型后，设置页的自定义模型列表显示“请求超时”；退出登录后恢复（jiuwenswarm issue 8557）。
线上入口 `aigw.openjiuwen.com` 间歇性 15 秒才响应或 30 秒返回 504，配置、登录、换 token、模型目录和推理都在这个域名下。

## 关联设计与当前契约

没有独立 D，契约见 `docs/zh/explanation/authentication.md`。自配模型和登录模型由同一个 `models.list` 响应下发，前端总超时 15 秒。

## 根因与修复决策

`list_login_model_entries` 在返回前同步续 token（单次 15 秒，最多两次）并拉目录（10 秒）。
原有保护只处理了报错，没处理卡住；续期失败也没有冷却，每次刷新页面都重新等满。

- 新增 `list_login_model_entries_nowait`：立即返回本地目录，更新放到后台，同一会话只跑一个；结果有变化时回调监听方。
  保留原函数的行为，旧版消费方升级 gateway 后不受影响。
- 续期失败区分“被拒绝”和“服务暂时不可用”，配置没拉到（`exchange_not_configured`）也算后者。后者仍列出免费模型：发消息前会同步续期，而从列表里拿掉会让新会话选好的模型被换成别的。
- 冷却只用于没过期的 token。已过期的仍然每次重试，否则服务恢复后用户还要等 30 秒才能发消息。
- 没有采用“最多等几秒再返回”：有本地目录时没必要等；首次登录没有目录时，后台完成后的通知会让页面重新拉。

## 回归证据与适用范围

基线 `4b9db8494`，候选为本记录 files 对应的工作区差异；Windows、Python 3.11.9。agent-core、agent-runtime 用本地 develop 源码，
部分第三方包缺失（没有联网安装）。

- `tests/unit_tests/gateway` 与 `tests/auth`：候选 6213 passed、41 failed、23 errors；基线 6194 passed、42 failed、23 errors。
  候选没有新增失败，基线多出的 1 个是 `test_outbound_lifecycle.py` 的偶发失败。
- 用 swarm 真实的 `models.list` 处理函数、让每个上游请求都卡满超时：旧版在 token 将过期或已过期时耗时 18～28 秒（含约 3 秒首次加载），
  新版请求处理 0.016 秒（不含进程首次加载模型库），四种场景都列出自配和免费模型。
- 测试现场日志（0.2.11，11-28 至 12-18）：`models.list` 共 210 次，超过 5 秒的 32 次，其中 27 次结束时刻与上游超时相差不到 2.5 秒。
  按日志中的顺序回放（token 已过期、配置先超时后恢复），自配模型始终立即返回，恢复后免费模型直接列出。
  `exchange_not_configured` 的修正在上述全量测试之后加入，之后重跑登录和模型相关用例，161 passed。
- 未验证：真实华为账号登录、真实 Gateway 与 AgentServer 进程间的推送。

## 防错模式与资料同步

可选的远端数据并入本地列表时，不能让远端决定响应时间；捕获异常不等于处理了卡住。已同步中英文 `authentication.md`。

## 遗留与后续

`/auth/status`、`/auth/quota`、`/auth/models` 仍同步等待，它们是独立请求，不影响模型列表。
配置接口在启动时超时，免费模型要等冷却（30 秒起）过后下一次读列表才出现，不会自动补上；这是原有行为。
入口 504 需要服务端处理，客户端无法规避。
