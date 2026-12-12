import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.account_activity import activity_db, record_account_usage, record_auxiliary_response
from hermes_cli.account_monitor import build_account_monitor
from hermes_constants import set_hermes_home_override, reset_hermes_home_override


@pytest.fixture
def homes(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    root = tmp_path / 'monitor-root'
    root.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(root))
    monkeypatch.setattr('hermes_cli.account_monitor._REFRESH_SECONDS', 10**12)
    entries = [dict(id='one',label='ChatGPT | one@example.com',access_token='token-one',priority=0),
               dict(id='two',label='ChatGPT | two@example.com',access_token='token-two',priority=1)]
    (root/'auth.json').write_text(json.dumps({'version':1,'credential_pool':{'openai-codex':entries}}))
    return root


def test_account_activity_follows_actual_key_across_profiles(homes):
    profile = homes/'profiles'/'team'
    profile.mkdir(parents=True)
    usage = SimpleNamespace(input_tokens=7,output_tokens=3)
    record_account_usage(provider='openai-codex',model='model-a',usage=usage,api_key='token-one')
    token = set_hermes_home_override(profile)
    try:
        record_account_usage(provider='openai-codex',model='model-b',usage=usage,api_key='token-two')
        rows = build_account_monitor(7)['accounts']
        assert [r['activity']['calls'] for r in rows] == [1,1]
    finally:
        reset_hermes_home_override(token)
    rows = build_account_monitor(7)['accounts']
    assert rows[0]['models'][0]['model'] == 'model-a'
    assert rows[1]['models'][0]['model'] == 'model-b'
    assert rows[1]['profiles'] == ['team']
    with activity_db(homes) as db:
        stored = '\n'.join(str(tuple(row)) for row in db.execute('SELECT * FROM monitored_accounts'))
    assert 'token-one' not in stored and 'token-two' not in stored


def test_unknown_key_is_not_assigned_to_first_account(homes):
    record_account_usage(provider='openai-codex',model='model-a',
                         usage=SimpleNamespace(input_tokens=5,output_tokens=2),api_key='different-key')
    rows = build_account_monitor(30)['accounts']
    assert all(r['activity']['calls'] == 0 for r in rows)
    assert all(r['unattributed_calls'] == 1 for r in rows)


def test_auxiliary_activity_uses_its_own_client(homes):
    response = SimpleNamespace(model='aux-model',usage=SimpleNamespace(prompt_tokens=11,completion_tokens=4,total_tokens=15))
    record_auxiliary_response(response,SimpleNamespace(api_key='token-two'),provider='openai-codex',
                              model='aux-model',api_mode='chat_completions',task='compression')
    rows = build_account_monitor(30)['accounts']
    assert rows[0]['activity']['calls'] == 0
    assert rows[1]['activity']['input_tokens'] == 11
    assert rows[1]['activity']['output_tokens'] == 4


def test_missing_quota_is_not_zero_percent(homes):
    rows = build_account_monitor(30)['accounts']
    assert all(r['windows'] == [] and r['quota_stale'] for r in rows)
    assert all(r['quota_observed_at'] is None for r in rows)


def test_profile_own_credentials_do_not_expose_other_accounts(homes):
    profile = homes/'profiles'/'private'
    profile.mkdir(parents=True)
    (profile/'auth.json').write_text(json.dumps({'version':1,'credential_pool':{'openai-codex':[
        dict(id='private',label='private@example.com',access_token='private-key',priority=0)]}}))
    token = set_hermes_home_override(profile)
    try:
        rows = build_account_monitor(7)['accounts']
        assert [r['label'] for r in rows] == ['private@example.com']
    finally:
        reset_hermes_home_override(token)
    assert [r['label'] for r in build_account_monitor(7)['accounts']] == ['one@example.com','two@example.com']


def test_quotas_are_fetched_and_stored_for_each_account(homes, monkeypatch):
    from hermes_cli.account_monitor import _refresh_one
    from agent.account_activity import effective_accounts
    monkeypatch.setattr('agent.account_usage_cache.has_account_usage', lambda provider: True)
    def fetch(provider, **kwargs):
        percent = 17 if kwargs['api_key'] == 'token-one' else 63
        return SimpleNamespace(plan='Pro', windows=[SimpleNamespace(label='Weekly', used_percent=percent,
            reset_at=None, scope='account')])
    monkeypatch.setattr('agent.account_usage.fetch_account_usage', fetch)
    for account in effective_accounts():
        _refresh_one(account)
    result = build_account_monitor(30)
    assert [r['windows'][0]['used_percent'] for r in result['accounts']] == [17,63]
    assert 'token-one' not in json.dumps(result) and 'token-two' not in json.dumps(result)
