---
id: B_20261218_1600_login-models-block-model-list
title: 登录服务卡住时 models.list 整体超时
type: B
author: zhangfuzhi
author_email: zhangfuzhi2@huawei.com
modules: [agent_gateway/auth]
files: [agent_gateway/auth/model_catalog.py, agent_gateway/auth/service.py, agent_gateway/auth/account_kit.py, agent_gateway/auth/passthrough.py, agent_gateway/channel_manager/web/web_http_auth.py, agent_gateway/channel_manager/web/web_connect.py, agent_gateway/cron/controller.py, agent_gateway/common/config.py, tests/unit_tests/gateway/test_login_models_bounded.py, tests/unit_tests/gateway/test_web_http_auth_routes.py]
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

- 新增 `list_login_model_entries_bounded`：本地有目录就立即返回，更新放到后台，同一会话只跑一个；结果有变化时回调监听方。
  保留原函数的行为，旧版消费方升级 gateway 后不受影响。
- 续期失败区分“被拒绝”和“服务暂时不可用”，配置没拉到（`exchange_not_configured`）也算后者。只有 400/401 且 `error` 指向凭据才算拒绝；
  408、看不懂的响应、403/404 都不算。没有只认 `invalid_grant`：华为也返回数字错误码，漏判会让用户一直看不到登录过期。
- 拒绝和冷却分开记，拒绝绑定那份 id_token：之后的临时故障冲不掉，凭据换新自动作废。
- 续期失败后重新读一次会话：Gateway 和 AgentServer 可能同时用同一个 refresh_token，后到的会被拒绝，这时会话里已是新凭据，不能报登录过期。
- 暂时续不上时 `/auth/status` 返回 `islogin: true` 加 `credentialUnavailable: true`。以前返回 `expired`，页面会丢掉本地会话，一次 504 就要重新登录。
  同理不撤销在用的凭据句柄，否则登录服务恢复了任务也续不回来。
- 目录按账号分开存。没有采用“账号不匹配就当没有缓存”的单份缓存：两个账号同时登录会互相顶掉，发消息时认不出免费模型。
  文件顶层保持旧格式，新旧版本能互读。登出只清自己的，会话注销后才返回的目录丢弃。
- 登录预取和读列表共用一次请求，列表没拉到时预取再试一次。预取在 Gateway 进程、列表由 AgentServer 应答，所以 WebChannel 也登记监听并广播。
- 暂时续不上时，仍列出免费模型：发消息前会同步续期，而从列表里拿掉会让新会话选好的模型被换成别的。
- 冷却只用于没过期的 token。已过期的仍然每次重试，否则服务恢复后用户还要等 30 秒才能发消息。
- 一个免费模型都列不出来时最多等 3 秒。第一版完全不等、靠通知补，复查时否决：Worker 冷启动还没有配置，第一次列表必然缺免费模型，
  页面会把会话选中的免费模型当成已删除，换成别的并用 `session.selection.set` 存下来。
- 登记监听之前发生的变化在登记时补发。现场日志里第一次 `models.list` 比监听登记早 1.7～3.2 秒，而正常拉配置只要约 0.2 秒，通知会丢。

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
- 上面几组数据取自第一版；加上 3 秒上限和补发之后的结果见下一条。
- 冷启动模拟（上游每次 0.2 秒，1.7 秒后登记监听）：第一版首次列表没有免费模型且收不到通知；现在 0.23～0.66 秒首次就列全。
  配置、续期或目录卡住时 3 秒左右返回，只有续期卡住时仍列出免费模型。
- 同样的 318 个测试文件分组重跑：6303 passed，没有发现本改动引起的失败。`test_enterprise_link_mtls.py`、`test_config_poll_revision.py`
  的失败与基线单独运行时相同；`test_openjiuwen_fs_rwlock_patch.py` 本次在基线和候选上都会卡住，没有跑完。
- 检视意见修复后重跑 `tests/unit_tests/gateway`、`tests/auth`、`tests/unit_tests/channel`（不含会卡住的 `test_openjiuwen_fs_rwlock_patch.py`）：
  7325 passed、38 failed、12 errors，没有发现本改动引起的失败。不在基线记录里的 2 个，`test_dual_protocol_ws_jsonrpc_roundtrip` 在基线上同样必现，
  `test_concurrent_imports_of_one_connection_respect_the_open_ticket_limit` 在基线和候选上都是 8 次失败 1 次。
- 未验证：华为 refresh_token 真正失效时返回的错误码（现场日志 47 次续期失败都是临时故障）；真实华为账号登录、真实 Gateway 与 AgentServer 进程间的推送。

## 防错模式与资料同步

可选的远端数据并入本地列表时，不能让远端决定响应时间；捕获异常不等于处理了卡住。
反过来，先返回不完整的列表再补，也要查清消费方会不会把“缺了”当成“删了”。已同步中英文 `authentication.md`。

## 遗留与后续

登录服务故障、token 又已过期时发消息，AgentServer 仍提示需要登录：请求里没有凭据，它分不清原因，要改协议。
配置或目录超过 3 秒才拿到时，第一次列表仍然没有免费模型，后台拿到后会通知页面重新拉；此时若正打开用免费模型的会话，选中的模型仍会被页面换掉。
原来要配置接口失败才会这样。
`/auth/status`、`/auth/quota`、`/auth/models` 仍同步等待，它们是独立请求，不影响模型列表。
配置接口在启动时超时，免费模型要等冷却（30 秒起）过后下一次读列表才出现，不会自动补上；这是原有行为。
入口 504 需要服务端处理，客户端无法规避。

## 2026-12-30 冷启动测试隔离

CI 里首次加载超时用例没有收到更新通知，日志显示实际访问了 `config.example.com`。在 `2616fd3d5`
的 `_cold_start` 清空缓存后立即调用 `warm_up_in_background()`，用离线探针拦截 HTTP，可复现
一次未被替身接管的请求。请求失败触发配置冷却，放行后仍无通知。该调度可复现症状，不代表已知 CI 中的线程顺序。

第一版将配置替身移到 `env` 中，在启用示例地址前安装。模拟冷启动时先关闭放行开关再清缓存，清理时重新放行。
不延长首屏等待或通知时限，不跳过真实的后台同步和缓存判断。Windows、Python 3.14.0 下重复上述调度，
四个冷启动场景各 20 次全过，未触及 HTTP。登录列表、认证注入、Web 认证、模型目录和凭据网络契约
5 个文件共 106 项通过，含测试的反向依赖守卫无新增。未修改生产代码或访问真实账号服务。

复查时让另一个预热请求先进入离线 HTTP 替身，等本用例首次返回空列表再让旧请求超时。
第一版只接管新请求，旧请求仍会写入进程级冷却；放行后 3 次均无通知、列表仍为空。
因此改在模型目录、APIG 和账号模块的配置读取入口提供同一个用例内替身，不再重置进程级缓存。
冷启动时只读查询仍拿不到配置，后台加载放行后才可读。Web 启动不做远端预热。
并发用例观察两次真实同步返回同一未完成信号后再放行，不再靠固定休眠猜测并发时序。

Windows、Python 3.11.18 下重复迟到失败场景 20 次，均收到通知并读到 `glm-5`。
分别在 3.11.18 预置失败冷却、3.14.0 预置活动关闭的配置，四项冷启动用例各跑 25 轮，
每个版本 100 次通过，配置 HTTP 触达 0，既有状态未被改写。上述 5 个文件两版本各 106 项通过。
本组验证模型列表的限时等待、同步和通知，不验证远端配置服务本身或真实账号登录。
