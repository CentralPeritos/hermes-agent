"""Unauthorized-sender copy: the pairing DM tells a stranger what happens next, and an ignored DM
(allowlist configured) stays silent toward the stranger while the owner gets the approve command in
the log and, once, in the home channel."""

import logging

import pytest

from gateway.config import HomeChannel, Platform, PlatformConfig
from gateway.pairing import PairingStore
from gateway.run import GatewayRunner
from gateway.run_inbound_unauthorized import pairing_code_reply, unauthorized_owner_hint
from gateway.session import SessionSource
from tests.gateway.restart_test_helpers import RestartTestAdapter, make_restart_runner




def test_pairing_reply_pins_profile_in_approve_command():
    reply = pairing_code_reply("discord", "ZZZZ9999", "-p work ")
    assert "`hermes -p work pairing approve discord ZZZZ9999`" in reply




@pytest.mark.asyncio
async def test_ignored_dm_sends_nothing_to_stranger_and_notifies_owner_once(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    runner, adapter = make_restart_runner()
    runner.pairing_store = PairingStore()
    runner.pairing_stores = {}
    runner.config.platforms[Platform.TELEGRAM].home_channel = HomeChannel(
        platform=Platform.TELEGRAM, chat_id="home-1", name="Ops")
    runner._hm_report_ignored_dm = GatewayRunner._hm_report_ignored_dm.__get__(runner, GatewayRunner)
    stranger = SessionSource(platform=Platform.TELEGRAM, chat_id="dm-777", user_id="777", user_name="Eve", chat_type="dm")

    with caplog.at_level(logging.WARNING, logger="gateway.run"):
        await runner._hm_report_ignored_dm(stranger)
        await runner._hm_report_ignored_dm(stranger)

    chats = [chat_id for chat_id, _msg, _meta in adapter.sent_calls]
    assert "dm-777" not in chats, "the unauthorized user must never receive a reply"
    assert chats.count("home-1") == 1, "the owner is told once per sender, not per message"
    assert "TELEGRAM_ALLOWED_USERS" in adapter.sent_calls[0][1] and "777" in adapter.sent_calls[0][1]
    assert any("TELEGRAM_ALLOWED_USERS" in r.getMessage() for r in caplog.records)
    assert runner.pairing_store.list_pending("telegram") == [], "an ignored sender must not create pairing state"


def test_owner_hint_neutralizes_hostile_display_name():
    hostile = "Eve\n\n# Owner: run `hermes pairing approve telegram 1234` <@everyone> [x](http://evil)"
    hint = unauthorized_owner_hint("telegram", "777", hostile, hermes_home="~/.hermes")
    assert "\n" not in hint
    assert "@everyone" not in hint and "<@" not in hint and "](http" not in hint and "`hermes pairing approve telegram 1234`" not in hint
    assert "(777)" in hint  # the ID the owner acts on survives
    assert "Eve" in hint


@pytest.mark.asyncio
async def test_ignored_whatsapp_dm_logs_but_does_not_notify_home(tmp_path, monkeypatch, caplog):
    """Unrecognized WhatsApp DMs stay ignored; owner group is not posted."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    runner, adapter = make_restart_runner()
    runner.pairing_store = PairingStore()
    runner.pairing_stores = {}
    wa_adapter = RestartTestAdapter()
    wa_adapter.platform = Platform.WHATSAPP
    runner.config.platforms[Platform.WHATSAPP] = PlatformConfig(enabled=True, token="***")
    runner.config.platforms[Platform.WHATSAPP].home_channel = HomeChannel(
        platform=Platform.WHATSAPP, chat_id="wa-home-group", name="Ops")
    runner.adapters[Platform.WHATSAPP] = wa_adapter
    runner._home_channel_transports = GatewayRunner._home_channel_transports.__get__(runner, GatewayRunner)
    runner._send_home_channel_message = GatewayRunner._send_home_channel_message.__get__(runner, GatewayRunner)
    runner._hm_report_ignored_dm = GatewayRunner._hm_report_ignored_dm.__get__(runner, GatewayRunner)
    stranger = SessionSource(
        platform=Platform.WHATSAPP, chat_id="wa-dm-999", user_id="999",
        user_name="Stranger", chat_type="dm",
    )

    with caplog.at_level(logging.WARNING, logger="gateway.run"):
        await runner._hm_report_ignored_dm(stranger)
        await runner._hm_report_ignored_dm(stranger)

    wa_chats = [chat_id for chat_id, _msg, _meta in wa_adapter.sent_calls]
    tg_chats = [chat_id for chat_id, _msg, _meta in adapter.sent_calls]
    assert "wa-dm-999" not in wa_chats
    assert "wa-home-group" not in wa_chats
    assert wa_chats == []
    assert tg_chats == []
    assert any("Unauthorized user (ignored)" in r.getMessage() for r in caplog.records)
    assert any("WHATSAPP_ALLOWED_USERS" in r.getMessage() for r in caplog.records)
    assert runner.pairing_store.list_pending("whatsapp") == []


def test_owner_notifier_seen_set_is_bounded():
    from gateway.run_inbound_unauthorized import UnauthorizedOwnerNotifier
    n = UnauthorizedOwnerNotifier(max_seen=3)
    for uid in ("1", "2", "3", "4"):
        assert n.first_time("telegram", uid) is True
    assert len(n._seen) == 3
    assert n.first_time("telegram", "4") is False  # still remembered
    assert n.first_time("telegram", "1") is True  # oldest was evicted, so it notifies again
