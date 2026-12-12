"""Automatic fallback banners are omitted only from WhatsApp cron delivery."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from cron import scheduler_delivery as delivery


@pytest.mark.parametrize("with_notice", [True, False])
def test_per_target_report_and_failure_preservation(with_notice):
    notice = "⚠️ Provider fallback: primary unavailable; using secondary."
    report = "Report from agent (including a human-requested result)."
    content = f"{notice}\n\n{report}" if with_notice else report
    job = {"id": "test-only", "deliver": "all"}
    if with_notice:
        job["_fallback_notice_for_delivery"] = notice
    seen = []
    mirrors = []

    def prepare(job, target, **kwargs):
        mirrors.append((target["platform"], kwargs["mirror_text"]))
        return SimpleNamespace(live_adapter_ready=True)

    def send(_target, text, _media, **kwargs):
        seen.append(text)
        return True

    with (patch.object(delivery, "_resolve_delivery_targets", return_value=[
            {"platform": "whatsapp", "chat_id": "dm"},
            {"platform": "slack", "chat_id": "group"}]),
          patch("gateway.config.load_gateway_config", return_value=SimpleNamespace()),
          patch("cron.scheduler.load_config", return_value={"cron": {"wrap_response": False}}),
          patch.object(delivery, "_prepare_target_delivery", side_effect=prepare),
          patch.object(delivery, "_deliver_via_live_adapter", side_effect=send),
          patch.object(delivery, "_record_delivery_verification")):
        assert delivery._deliver_result(job, content) is None

    assert seen == ([report, content] if with_notice else [report, report])
    assert mirrors == ([('whatsapp', report), ('slack', content)] if with_notice
                       else [('whatsapp', report), ('slack', report)])
    # No runtime banner classification means human text is not inspected or stripped.
    assert job.get("_fallback_notice_for_delivery") == (notice if with_notice else None)
