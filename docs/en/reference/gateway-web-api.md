# Web API cancellation

Send `chat.interrupt` with `intent: "cancel"` to stop a session over WebSocket. `cancel` is the default intent. The immediate response acknowledges receipt with `accepted: true`. Read `success` on the subsequent `chat.interrupt_result` for the outcome. An interrupt receipt that omits `intent` is treated as `cancel`.

The Gateway sends STOP to AgentServer and waits for its result. It closes the original stream consumers only when AgentServer returns a successful response carrying `chat.interrupt_result` with `success: true`. It then emits `chat.processing_status` with `is_processing: false` over WebSocket. If AgentServer rejects the request, the request fails in transit, or the response lacks a confirmed stop, the Gateway returns `success: false`. The original stream can continue delivering output and the previous session busy state is preserved.

For `POST /api/v1/chat/{session_id}/actions/interrupt`, a matching `chat.interrupt_result` is returned with HTTP 200. Read `data.success` for the cancellation outcome. When `data.success` is `false`, an active SSE stream continues delivering the original turn's output.

In Team mode, `chat.interrupt` with `intent: "pause"` waits for the AgentServer's result. The Gateway passes through `work_stopped`, `resumable`, `outcome`, and `message`. It closes the captured Team streams after AgentServer confirms `work_stopped: true`. Older AgentServer versions can confirm with `success: true` when `work_stopped` is absent. If the pause is unconfirmed, the original stream remains open. `resumable: true` means the same session can continue the task.

See the [complete Web API reference in Chinese](../../zh/reference/gateway-web-api.md) for other interrupt intents and event details.
