"""Local account-level activity; credentials and conversation contents are never stored."""
from __future__ import annotations

import hmac
import json
import logging
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

log = logging.getLogger(__name__)


@contextmanager
def activity_db(home: Path):
    home.mkdir(parents=True, exist_ok=True)
    path = home / "account-monitor.sqlite3"
    # Private from creation, including when first opened by a background worker.
    import os
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    db = sqlite3.connect(path, timeout=1)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS monitor_meta(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS monitored_accounts(
                account_key TEXT PRIMARY KEY, provider TEXT, credential_id TEXT, label TEXT,
                first_seen REAL, quota_checked_at REAL, quota_json TEXT, quota_error TEXT, plan TEXT);
            CREATE TABLE IF NOT EXISTS account_activity(
                hour INTEGER, account_key TEXT, profile TEXT, model TEXT, task TEXT,
                calls INTEGER, input_tokens INTEGER, output_tokens INTEGER,
                cache_read_tokens INTEGER, cache_write_tokens INTEGER, reasoning_tokens INTEGER,
                last_at REAL, PRIMARY KEY(hour,account_key,profile,model,task));
        """)
        db.execute("INSERT OR IGNORE INTO monitor_meta VALUES('started_at',?)", (str(time.time()),))
        yield db
        db.commit()
    finally:
        db.close()


def effective_accounts(provider: str | None = None) -> list[dict]:
    from hermes_cli import auth
    from hermes_constants import get_hermes_home

    own = auth._load_auth_store().get("credential_pool", {})
    global_file = auth._global_auth_file_path()
    pools = auth.read_credential_pool()
    accounts = []
    for slug, entries in pools.items():
        if provider is not None and slug != provider:
            continue
        home = get_hermes_home() if own.get(slug) or global_file is None else global_file.parent
        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            label = " ".join(str(entry.get("label") or entry["id"]).split()).split(" | ", 1)[-1]
            accounts.append({"account_key": f"{slug}:{entry['id']}", "provider": slug,
                             "credential_id": entry["id"], "label": label,
                             "home": Path(home), "entry": entry})
    return accounts


def identify_account(provider: str, api_key: object, credential_id: str | None = None) -> dict | None:
    accounts = effective_accounts(provider)
    if credential_id:
        matched = next((a for a in accounts if a["credential_id"] == credential_id), None)
        if matched:
            return matched
    if not isinstance(api_key, str) or not api_key:
        return None
    for account in accounts:
        token = account["entry"].get("access_token") or ""
        if isinstance(token, str) and token and hmac.compare_digest(token, api_key):
            return account
    if provider == "openai-codex":
        from agent.credential_pool import _codex_principal_identity
        principal = _codex_principal_identity(api_key)
        if principal:
            return next((a for a in accounts if _codex_principal_identity(
                a["entry"].get("access_token")) == principal), None)
    return None


def ensure_account(db, account: dict) -> None:
    db.execute("""INSERT INTO monitored_accounts(account_key,provider,credential_id,label,first_seen)
                  VALUES(?,?,?,?,?) ON CONFLICT(account_key) DO UPDATE SET label=excluded.label""",
               (account["account_key"], account["provider"], account["credential_id"],
                account["label"], time.time()))


def record_account_usage(*, provider: str, model: str, usage, api_key=None,
                         credential_id: str | None = None, task: str = "main") -> None:
    """Account the physical response once; unknown attribution stays explicitly unknown."""
    from hermes_constants import get_hermes_home

    try:
        account = identify_account(provider, api_key, credential_id)
        if account is None:
            owners = {a["home"] for a in effective_accounts(provider)}
            account = {"account_key": f"{provider}:unknown", "provider": provider,
                       "credential_id": "unknown", "label": "Conta nao identificada",
                       "home": next(iter(owners)) if len(owners) == 1 else get_hermes_home()}
        now = time.time()
        profile = get_hermes_home().name
        buckets = [int(getattr(usage, field, 0) or 0) for field in (
            "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "reasoning_tokens")]
        with activity_db(account["home"]) as db:
            ensure_account(db, account)
            db.execute("""INSERT INTO account_activity VALUES(?,?,?,?,?,1,?,?,?,?,?,?)
                ON CONFLICT(hour,account_key,profile,model,task) DO UPDATE SET
                    calls=calls+1, input_tokens=input_tokens+excluded.input_tokens,
                    output_tokens=output_tokens+excluded.output_tokens,
                    cache_read_tokens=cache_read_tokens+excluded.cache_read_tokens,
                    cache_write_tokens=cache_write_tokens+excluded.cache_write_tokens,
                    reasoning_tokens=reasoning_tokens+excluded.reasoning_tokens,
                    last_at=excluded.last_at""",
                       (int(now // 3600) * 3600, account["account_key"], profile,
                        str(model or "unknown"), str(task or "main"), *buckets, now))
    except Exception:
        log.warning("Account activity could not be recorded", exc_info=True)


def record_auxiliary_response(response, client, *, provider: str, model: str,
                              api_mode: str, task: str) -> None:
    raw = getattr(response, "usage", None)
    if raw is None:
        return
    from agent.usage_pricing import normalize_usage

    try:
        record_account_usage(provider=provider, model=str(getattr(response, "model", "") or model),
                             usage=normalize_usage(raw, provider=provider, api_mode=api_mode),
                             api_key=getattr(client, "api_key", None), task=task or "auxiliary")
    except Exception:
        log.warning("Auxiliary account usage unavailable", exc_info=True)
