# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import pytest

from agent_gateway.channel_manager.web import sensitive_mask as mask


@pytest.fixture(autouse=True)
def shared_config(monkeypatch, tmp_path):
    monkeypatch.setattr(mask, 'is_enterprise', lambda: False)
    (tmp_path / 'config-gateway.yaml').write_text('sensitive_mask: {enabled: false}\n', encoding='utf-8')
    monkeypatch.setattr(mask, 'get_config_dir', lambda: tmp_path)
    (tmp_path / 'config.yaml').write_text(
        "sensitive_mask:\n  enabled: true\n  rules:\n    - title: phone\n"
        "      pattern: '1[3-9]\\d[ -]?\\d{4}[ -]?\\d{4}'\n", encoding='utf-8',
    )
    mask.reset_sensitive_mask_state()
    yield
    mask.reset_sensitive_mask_state()


def test_final_flushes_once_after_config_change(monkeypatch):
    for event in ('chat.delta', 'chat.reasoning'):
        payload = {'content': '正文138 384'}
        mask.apply_web_event_mask(event, payload, 'r', 'ws')
        assert payload['content'] == '正文'
    (mask.get_config_dir() / 'config.yaml').write_text('sensitive_mask: {enabled: false}\n', encoding='utf-8')
    assert not mask.get_sensitive_mask_config()['enabled']
    assert not mask.pop_final_tail_frames({}, 'r', 'other')
    frames = mask.pop_final_tail_frames({}, 'r', 'ws')
    assert [frame['payload']['content'] for frame in frames] == ['138 384', '138 384']
    assert not mask.pop_final_tail_frames({}, 'r', 'ws')


def test_password_and_phone_without_newline():
    output = ''
    for char in '138-3848-3848，密码：a b,c':
        payload = {'content': char}
        mask.apply_web_event_mask('chat.delta', payload, 'r')
        output += payload['content']
    assert output == '138＊＊＊＊3848，密码：＊＊＊＊'
    assert not mask.pop_final_tail_frames({}, 'r')


def test_tool_result_does_not_modify_original():
    original = {'password': 'fake', 'port': 123}
    payload = {'tool_result': original}
    mask.apply_web_event_mask('chat.tool_result', payload)
    assert payload['tool_result'] == {'password': '＊＊＊＊', 'port': 123}
    assert original['password'] == 'fake'


def test_context_only_and_disabled(monkeypatch):
    section = {'enabled': True, 'context_rules': [{'keywords': ['暗号'], 'separators': ['：']}]}
    monkeypatch.setattr(mask, '_section', lambda: section)
    payload = {'content': '暗号：abc', 'tool_result': {'暗号': 'fake'}}
    mask.apply_web_event_mask('chat.tool_result', payload)
    assert payload == {'content': '暗号：＊＊＊＊', 'tool_result': {'暗号': '＊＊＊＊'}}
    assert mask.mask_history_message({'content': '暗号：abc'})['content'] == '暗号：＊＊＊＊'
    parts = []
    for chunk in ['暗', '号：', 'fake']:
        frame = {'content': chunk}
        mask.apply_web_event_mask('chat.delta', frame, 'r')
        parts.append(frame['content'])
    assert ''.join(parts) == '暗号：＊＊＊＊'
    section['enabled'] = False
    mask.reset_sensitive_mask_state()
    assert mask.mask_history_message({'content': '暗号：abc'})['content'] == '暗号：abc'


def test_concurrent_streams_keep_cross_frame_masking():
    for index in range(130):
        frame = {'content': '138 384'}
        mask.apply_web_event_mask('chat.delta', frame, str(index))
        assert frame['content'] == ''
    for index in range(130):
        frame = {'content': '8 3848。'}
        mask.apply_web_event_mask('chat.delta', frame, str(index))
        assert frame['content'] == '138＊＊＊＊3848。'


def test_idle_cleanup_preserves_recent_stream(monkeypatch):
    now = 0
    monkeypatch.setattr(mask, 'monotonic', lambda: now)
    for rid in ('active', 'idle'):
        mask.apply_web_event_mask('chat.delta', {'content': '138'}, rid)
    now = mask._STREAM_IDLE_SECONDS - 1
    mask.apply_web_event_mask('chat.delta', {'content': ' 384'}, 'active')
    now += 2
    mask.apply_web_event_mask('chat.delta', {'content': '正文'}, 'new')
    assert not mask.pop_final_tail_frames({}, 'idle')
    assert mask.pop_final_tail_frames({}, 'active')[0]['payload']['content'] == '138 384'


@pytest.mark.asyncio
async def test_sse_close_releases_only_own_streams():
    from agent_gateway.channel_manager.web.outbound import HttpSseOutbound

    outbound = HttpSseOutbound()
    for scope in (outbound.outbound_id, 'ws'):
        mask.apply_web_event_mask('chat.delta', {'content': '138'}, 'r', scope)
    await outbound.close()
    assert not mask.pop_final_tail_frames({}, 'r', outbound.outbound_id)
    assert mask.pop_final_tail_frames({}, 'r', 'ws')


def test_error_masks_text_and_nested_fields():
    payload = {'content': '密码：fake', 'error': '13838483848', 'tool_result': {'password': 'fake'}}
    mask.apply_web_event_mask('chat.error', payload)
    assert payload == {'content': '密码：＊＊＊＊', 'error': '138＊＊＊＊3848', 'tool_result': {'password': '＊＊＊＊'}}


def test_invalid_context_rules_and_literal_separator(monkeypatch, caplog):
    section = mask.get_sensitive_mask_config()
    mask.reset_sensitive_mask_state()
    monkeypatch.setattr(mask, '_section', lambda: section)
    section['context_rules'] = [{'keywords': '暗号'}, None, {'keywords': ['x' * 65], 'separators': ['=']}]
    assert mask.mask_history_message({'content': '密码：fake'})['content'] == '密码：＊＊＊＊'
    assert '跳过 3 条' in caplog.text
    mask.reset_sensitive_mask_state()
    section['context_rules'].append({'keywords': ['暗号'], 'separators': ['[']})
    assert mask.mask_history_message({'content': '暗号[fake'})['content'] == '暗号[＊＊＊＊'
    mask.reset_sensitive_mask_state()
    section['context_rules'] = []
    assert mask.mask_history_message({'content': '密码：fake'})['content'] == '密码：fake'
