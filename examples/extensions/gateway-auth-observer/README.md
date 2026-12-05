# gateway-auth-observer：鉴权观察包

[鉴权归一](https://gitcode.com/openJiuwen/agent-gateway/issues/284)一期的 M3 交付。这是一个 **只观察、不接管** 的 Gateway 扩展包：挂在鉴权相关的三个点位上，各记一行日志，然后原样交给下一个处理器。

## 它做什么

| 点位 | 记录的内容 |
| --- | --- |
| `gateway.handshake` | 渠道、传输方式、路径（去掉 query）、带了哪些凭据：`authorization` 头、`x-token` 头、query 里的 `user_id` |
| `gateway.request`，`entry=ws_frame` | 渠道、方法、连接身份是否为空、帧内是否带 `authorization` 头、路由身份里有哪些键 |
| `gateway.request`，`entry=http_dispatch` | 渠道、方法、连接身份是否为空、路由身份里有哪些键 |

凭据用 `present=` 一项项列出，没有则记 `present=-`。字段名刻意避开 `authorization`、`token`、`user_id` 这些键名：Gateway 的日志脱敏按键名把等号右边的值整个打码，如果写成 `has_authorization=yes`，日志里只会看到 `******(fp:…)`，就分不出有没有了。

## 它不做什么

- 永远不返回 `handled=True`：不拒绝、不接管、不本地应答。
- 不绑定连接身份，不返回 `identity_source="verified"`。
- 不做任何网络调用，不需要配置出站白名单，也不占握手链的 5 秒预算。
- 不登记 `http_pre_route` 和 `gateway.disconnect`。
- 日志只记“有没有”，不记凭据和身份的值。

## 安装

与其它 Gateway 域的扩展包相同，三条途径任选：

1. 把 `gateway.auth.observer/` 目录放进配置的 `extensions.gateway.install_dir`（默认 `extension_pkgs`），Gateway 启动时扫描加载，最高版本生效。
2. 通过 Web 端的 `extensions.v2.*` 帧安装、重载、卸载。
3. 本地 CLI：传入 `.zip` 的绝对路径。

把本目录打包时，zip 内要有 `gateway.auth.observer/0.1.0/manifest.json` 和 `auth_observer/extension.py`。

## 验证

```
.venv/bin/python -m pytest tests/unit_tests/gateway/extensions_v2/test_auth_observer_package.py -q
```

用例从磁盘经真实的 manifest / loader 路径加载本包，核对三件事：三个点位各记一行且不漏值；握手、WS 帧、HTTP 分发的结果与不装包时语义相同；处理器抛错、握手链超时、卸载三种情况下结果仍与不装包时相同。

## 注意

安装任何带 USER 处理器的 Gateway 域扩展包都会激活扩展运行时，这是平台行为，与本包无关：运行时激活后连接上会收到扩展声明，浏览者桥接也会建立。本包自身不改变握手、帧和 HTTP 分发的结论。
