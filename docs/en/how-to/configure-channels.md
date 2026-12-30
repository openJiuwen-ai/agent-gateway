# Configure Channels

The gateway is the single entry point for IM platforms, the Web UI, the TUI, and ACP clients. Channels are loaded lazily: a channel and its dependencies are initialized only when its entry exists under `channels` in `config.yaml`.

## Configuration file

Default path: `$AGENT_GATEWAY_HOME/.jiuwenswarm/config/config.yaml`. On a first standalone start, Gateway installs its bundled template when this file is missing and preserves existing user configuration. Changed channel entries are reloaded automatically after the file is saved.

Minimal configuration — explicitly disable all IM channels:

```yaml
channels: {}
```

## Supported channels

| Region | Channel | Config key | Private chat | Group chat |
| --- | --- | --- | --- | --- |
| China | Xiaoyi | `xiaoyi` | Yes | No |
| China | Feishu (Lark) | `feishu` | Yes | Yes (@mention) |
| China | DingTalk | `dingtalk` | Yes | Yes (@mention) |
| China | WeCom | `wecom` | Yes | Yes (@mention) |
| China | Personal WeChat | `wechat` | Yes | No |
| International | Telegram | `telegram` | Yes | Yes (@mention) |
| International | Discord | `discord` | Yes | Yes (@mention) |
| International | Slack | `slack` | Yes | Yes (channel threads) |
| International | WhatsApp | `whatsapp` | Yes | No |

Feishu and WeCom additionally support the group Digital Avatar feature (`group_digital_avatar: true`).

With Digital Avatar enabled, WeCom briefly batches consecutive group and direct text messages in memory.
Disabling the channel or changing its configuration in a way that restarts it discards batches that have not
yet reached the message handler. They are not replayed. If you get no reply, resend the message after the channel restarts.

## Common configuration example

Replace the placeholder credentials with real values; other fields can keep their defaults:

```yaml
channels:
  feishu:
    apps:
      - app_id: "cli_xxx"          # Replace with the Feishu app ID
        app_secret: "xxx"          # Replace with the Feishu app secret
        allow_from: []             # Not enforced for inbound messages; kept for compatibility
        group_digital_avatar: false

  telegram:
    bot_token: "123456:ABC"        # Replace with the token from BotFather
    allow_from: []
    group_chat_mode: mention       # mention / always

  dingtalk:
    client_id: "xxx"               # Replace with the DingTalk client ID
    client_secret: "xxx"           # Replace with the DingTalk client secret
```

## Channel options

| Channel | Main options |
| --- | --- |
| `feishu` | `apps[]`: `app_id`, `app_secret`, `encrypt_key`, `verification_token`, `allow_from` (not enforced for inbound messages), `enable_streaming`, `group_digital_avatar`, `my_user_id`, `bot_name` |
| `xiaoyi` | `apps[]`: `ak`, `sk`, `agent_id`, `api_id`, `allow_from` (matched against inbound `agentId`; empty list allows all), `enable_streaming` |
| `dingtalk` | `client_id`, `client_secret`, `allow_from` |
| `telegram` | `bot_token`, `allow_from`, `parse_mode`, `group_chat_mode` |
| `discord` | `bot_token`, `application_id`, `guild_id`, `channel_id`, `allow_from`, `block_dm` |
| `slack` | `bot_token`, `app_token`, `allow_from`, `allowed_channel_ids`, `default_channel_id`, `reply_in_thread` |
| `wecom` | `bot_id`, `secret`, `ws_url`, `allow_from`, `enable_streaming`, `group_digital_avatar` |
| `wechat` | `base_url`, `bot_token`, `ilink_bot_id`, `ilink_user_id`, `allow_from`, `auto_login` |
| `whatsapp` | `bridge_ws_url`, `allow_from`, `default_jid`, `enable_streaming`, `auto_start_bridge` |

## Platform credentials

App creation, permission requests, and credential acquisition differ per platform and are maintained in the external platform documentation:

- China channels: [China Channels](https://gitcode.com/openJiuwen/jiuwenswarm/blob/develop/docs/en/ChinaChannels.md)
- International channels: [International Channels](https://gitcode.com/openJiuwen/jiuwenswarm/blob/develop/docs/en/InternationalChannels.md)

## Verify

1. Start the gateway; the log should contain `[ExtensionManager] 加载 ...` and the registration log for the channel.
2. If the log shows `channels.<name> missing or invalid`, check the config key and required credentials.
3. If a channel does not start, make sure it is not explicitly set to `enabled: false` and that required credentials are non-empty.

---

## Navigation

- [Documentation home](../../README.md)
- [Quick Start](../tutorial/01-quick-start.md)
- [Local validation](local-validation.md)

## Employee group lifecycle events

Feishu apps bound to an `agent_id` should subscribe to bot joins, departures, chat updates and `im.chat.disbanded_v1`, then publish the subscriptions. Lifecycle callbacks succeed only after host confirmation. Missing routes, host failures or confirmation timeouts after three seconds fail the SDK callback so the platform can retry. Channels without an employee binding ignore these events.

Feishu synchronous callbacks run on the shared SDK event loop for the same app. Waiting for confirmation delays that app's subsequent frames, including ordinary messages, and their ACKs for up to three seconds. Other apps have independent loops.

Employee DingTalk apps use a Stream EVENT handler for subscribed `chat_add_member`, `chat_remove_member`, `chat_quit`, `chat_update_title` and `chat_disband` events, separately from robot message CALLBACKs. Configure subscriptions in the DingTalk app; adding a robot or completing user OAuth alone does not establish event delivery. Gateway validates app binding, event identity and timestamps, then forwards facts through the existing internal route. The host owns membership verification, registration and authorization revocation. A member change alone does not prove the robot left; unknown membership must not be treated as departure.

DingTalk waits up to 120 seconds for host confirmation. Swarm's online membership check makes three sequential CLI calls for authorization status, the current profile and group bots, each with a 30-second timeout; the remaining budget allows local and E2A processing. A timeout cancels the wait and returns 500 so the platform can retry. Ignored events produce debug logs; invalid payloads and confirmation timeouts produce warning logs. These carry available event type, event ID and receiving app ID, without event bodies.

These timeouts are Gateway host-wait budgets, not a platform guarantee against redelivery during that period. Both channels use an at-least-once delivery contract: timeout cancellation does not roll back changes already persisted by the host, and a platform retry may deliver the event again. The host must handle stable platform event IDs idempotently within the app/Agent scope; cancellation is not proof that the event never ran.
