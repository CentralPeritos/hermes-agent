"""Codex fallback must lease credentials for its requested model, across profiles."""
import base64
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("raw_codex", [False, True])
@pytest.mark.parametrize("profile", [False, True])
def test_codex_fallback_ignores_unrelated_model_bench(tmp_path, monkeypatch, raw_codex, profile):
    import agent.auxiliary_client as auxiliary
    from agent.auxiliary_client import resolve_provider_client
    monkeypatch.setattr(auxiliary, "_create_openai_client", lambda **kwargs: SimpleNamespace(**kwargs))
    from hermes_cli import auth
    from agent.credential_pool import load_pool

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    home = tmp_path / "runtime"
    home.mkdir()
    active = home / "profiles" / "partner" if profile else home
    active.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(active))
    monkeypatch.delenv("HERMES_CODEX_BASE_URL", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    (active / "config.yaml").write_text("model:\n  provider: anthropic\n  default: claude-sonnet-5-5\n")
    claims = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + 86400}).encode()).decode().rstrip("=")
    (home / "auth.json").write_text(json.dumps({"version": 1, "providers": {}, "credential_pool": {
        "openai-codex": [{"id": "test-row", "label": "test-account", "auth_type": "oauth",
            "source": "manual:device_code", "priority": 0, "access_token": "e30." + claims + ".test",
            "refresh_token": "test-refresh", "last_status": "ok",
            "base_url": "https://chatgpt.com/backend-api/codex",
            "model_cooldowns": {"unsupported-model": time.time() + 86400}}]}}))
    auth._global_auth_store_cache = None
    pool = load_pool("openai-codex")
    assert pool.has_available(model="gpt-6-sol")
    assert not pool.has_available(model="unsupported-model")
    client, model = resolve_provider_client("openai-codex", model="gpt-6-sol", raw_codex=raw_codex)
    assert client is not None
    assert model == "gpt-6-sol"
    blocked, _ = resolve_provider_client("openai-codex", model="unsupported-model", raw_codex=raw_codex)
    assert blocked is None
