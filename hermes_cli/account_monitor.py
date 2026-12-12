"""Account quota and local activity for the existing Usage dashboard."""
from __future__ import annotations

import json
import threading
import time
from contextvars import copy_context

from agent.account_activity import activity_db, effective_accounts, ensure_account

_lock = threading.Lock()
_inflight: set[tuple[str, str]] = set()
_REFRESH_SECONDS = 120


def _refresh_one(account: dict) -> None:
    from agent.account_usage import fetch_account_usage
    from agent.account_usage_cache import has_account_usage
    from agent.credential_pool import PooledCredential

    snapshot = None
    error = None
    try:
        if has_account_usage(account["provider"]):
            entry = PooledCredential.from_dict(account["provider"], account["entry"])
            snapshot = fetch_account_usage(account["provider"], base_url=entry.runtime_base_url,
                                           api_key=entry.runtime_api_key, read_only=True)
            if snapshot is None or not snapshot.windows:
                error = "Nao foi possivel consultar a cota. Verifique a conexao e a assinatura."
        else:
            error = "O provedor nao disponibiliza estas janelas de uso ao Hermes."
        windows = [{"label": w.label, "used_percent": w.used_percent,
                    "resets_at": w.reset_at.isoformat() if w.reset_at else None,
                    "scope": w.scope} for w in snapshot.windows] if snapshot else []
        with activity_db(account["home"]) as db:
            ensure_account(db, account)
            if windows:
                db.execute("""UPDATE monitored_accounts SET quota_checked_at=?,quota_json=?,
                              quota_error=NULL,plan=? WHERE account_key=?""",
                           (time.time(), json.dumps({"windows": windows, "observed_at": time.time()}),
                            snapshot.plan, account["account_key"]))
            else:
                db.execute("UPDATE monitored_accounts SET quota_checked_at=?,quota_error=? WHERE account_key=?",
                           (time.time(), error, account["account_key"]))
    finally:
        with _lock:
            _inflight.discard((str(account["home"]), account["account_key"]))


def _refresh_accounts(accounts: list[dict]) -> None:
    import logging
    for account in accounts:
        try:
            _refresh_one(account)
        except Exception:
            with _lock:
                _inflight.discard((str(account["home"]), account["account_key"]))
            logging.getLogger(__name__).warning("Account quota refresh failed", exc_info=True)


def build_account_monitor(days: int) -> dict:
    """Reads never select/rotate credentials; slow quota APIs run in a scoped background worker."""
    accounts = effective_accounts()
    result = []
    due = []
    started = []
    now = time.time()
    cutoff = int((now - days * 86400) // 3600) * 3600
    for account in accounts:
        with activity_db(account["home"]) as db:
            ensure_account(db, account)
            stored = dict(db.execute("SELECT * FROM monitored_accounts WHERE account_key=?",
                                     (account["account_key"],)).fetchone())
            started.append(float(db.execute("SELECT value FROM monitor_meta WHERE key='started_at'").fetchone()[0]))
            activity = dict(db.execute("""SELECT COALESCE(SUM(calls),0) AS calls,
                COALESCE(SUM(input_tokens),0) AS input_tokens,
                COALESCE(SUM(output_tokens),0) AS output_tokens,
                COALESCE(SUM(cache_read_tokens),0) AS cache_read_tokens,
                COALESCE(SUM(cache_write_tokens),0) AS cache_write_tokens,
                COALESCE(SUM(reasoning_tokens),0) AS reasoning_tokens
                FROM account_activity WHERE account_key=? AND hour>=?""",
                                       (account["account_key"], cutoff)).fetchone())
            last_used = db.execute("SELECT MAX(last_at) FROM account_activity WHERE account_key=?",
                                   (account["account_key"],)).fetchone()[0]
            models = [dict(row) for row in db.execute("""SELECT model,SUM(calls) AS calls,
                SUM(input_tokens) AS input_tokens,SUM(output_tokens) AS output_tokens
                FROM account_activity WHERE account_key=? AND hour>=? GROUP BY model
                ORDER BY SUM(calls) DESC""", (account["account_key"], cutoff))]
            profiles = [row[0] for row in db.execute("SELECT DISTINCT profile FROM account_activity WHERE account_key=? AND hour>=?",
                                                   (account["account_key"], cutoff))]
            unattributed = db.execute("SELECT COALESCE(SUM(calls),0) FROM account_activity WHERE account_key=? AND hour>=?",
                                     (account["provider"] + ":unknown", cutoff)).fetchone()[0]
        quota = json.loads(stored["quota_json"]) if stored["quota_json"] else {}
        result.append({"id": account["account_key"], "provider": account["provider"],
                       "label": account["label"], "plan": stored["plan"],
                       "windows": quota.get("windows", []), "quota_observed_at": quota.get("observed_at"),
                       "quota_checked_at": stored["quota_checked_at"], "quota_error": stored["quota_error"],
                       "quota_stale": not quota or now - quota.get("observed_at", 0) > 900,
                       "activity": activity, "last_used_at": last_used, "models": models,
                       "profiles": profiles, "unattributed_calls": unattributed})
        key = (str(account["home"]), account["account_key"])
        with _lock:
            if now - (stored["quota_checked_at"] or 0) >= _REFRESH_SECONDS and key not in _inflight:
                _inflight.add(key)
                due.append(account)
    if due:
        threading.Thread(target=copy_context().run, args=(_refresh_accounts, due),
                         name="hermes-account-monitor", daemon=True).start()
    return {"accounts": result, "tracking_started_at": min(started) if started else None,
            "period_days": days, "refresh_seconds": _REFRESH_SECONDS,
            "coverage": "Chamadas principais e auxiliares com uso informado; streaming MoA e uso fora deste Hermes nao sao atribuidos. Historico anterior ao inicio nao identifica a conta."}
