from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4
import json
import os

from dotenv import dotenv_values
import httpx
import pytest
from psycode_agent import pairing
from psycode_agent.process_supervision import application_command


def prepared(payload):
    agent = 'a3c3ec51-77c7-4d53-aaf9-ea64e54ddf99'
    return {'success': True, 'data': {'agent_id': agent, 'box': 'box-3',
            'api_key': agent + '.' + 's' * 43, 'installation_id': payload['installation_id'], 'confirmation_required': True}}


def confirmed():
    return httpx.Response(200, json={'success': True, 'data': {'agent_id': 'a3c3ec51-77c7-4d53-aaf9-ea64e54ddf99', 'box': 'box-3'}})


def test_lost_prepare_response_reuses_same_installation_without_new_code(tmp_path, monkeypatch):
    env = tmp_path / 'agent.env'
    env.write_text('BOX_ID=box-3\nOBSW_PASSWORD=kept\nPSYCODE_AGENT_TOKEN=old\n')
    attempts = []
    def post(url, **kwargs):
        if url.endswith('/vincular'):
            attempts.append(kwargs['json'])
            if len(attempts) == 1:
                raise httpx.ReadTimeout('PRIVATE')
            return httpx.Response(200, json=prepared(kwargs['json']))
        return confirmed()
    monkeypatch.setattr(pairing.httpx, 'post', post)
    with pytest.raises(pairing.PairingError, match='conservó el progreso'):
        pairing.pair(server='https://example.test', code='ABCDE', env_file=env)
    assert dotenv_values(env)['PSYCODE_AGENT_TOKEN'] == 'old'
    assert pairing.resume_pairing(env_file=env) == 'box-3'
    assert attempts[0] == attempts[1]
    assert dotenv_values(env)['OBSW_PASSWORD'] == 'kept'
    assert not list(tmp_path.glob('*.installation.json'))


def test_lost_activation_response_recovers_after_restart_from_durable_candidate(tmp_path, monkeypatch):
    env = tmp_path / 'agent.env'
    env.write_text('BOX_ID=box-3\nPSYCODE_AGENT_TOKEN=old\nOBSW_PASSWORD=kept\n')
    confirmations = []
    def post(url, **kwargs):
        if url.endswith('/vincular'):
            return httpx.Response(200, json=prepared(kwargs['json']))
        candidate = tmp_path / '.agent.env.candidate'
        assert dotenv_values(candidate)['PSYCODE_AGENT_TOKEN'].endswith('s' * 43)
        assert dotenv_values(env)['PSYCODE_AGENT_TOKEN'] == 'old'
        confirmations.append(kwargs)
        if len(confirmations) == 1:
            raise httpx.ReadTimeout('PRIVATE')
        return confirmed()
    monkeypatch.setattr(pairing.httpx, 'post', post)
    with pytest.raises(pairing.PairingError):
        pairing.pair(server='https://example.test', code='ABCDE', env_file=env)
    # No se entrega otro código: un proceso nuevo retoma el mismo secreto.
    assert pairing.resume_pairing(env_file=env) == 'box-3'
    assert confirmations[0] == confirmations[1]
    assert dotenv_values(env)['PSYCODE_AGENT_TOKEN'].endswith('s' * 43)
    assert 'ABCDE' not in env.read_text()
    if os.name != 'nt':
        assert env.stat().st_mode & 0o777 == 0o600


def test_failed_local_publish_after_activation_does_not_lose_new_credential(tmp_path, monkeypatch):
    env = tmp_path / 'agent.env'
    env.write_text('BOX_ID=box-3\nPSYCODE_AGENT_TOKEN=old\n')
    def post(url, **kwargs):
        return httpx.Response(200, json=prepared(kwargs['json'])) if url.endswith('/vincular') else confirmed()
    monkeypatch.setattr(pairing.httpx, 'post', post)
    replace = pairing.durable_replace
    monkeypatch.setattr(pairing, 'durable_replace', Mock(side_effect=OSError('synthetic disk interruption')))
    with pytest.raises(OSError):
        pairing.pair(server='https://example.test', code='ABCDE', env_file=env)
    assert dotenv_values(env)['PSYCODE_AGENT_TOKEN'] == 'old'
    monkeypatch.setattr(pairing, 'durable_replace', replace)
    assert pairing.resume_pairing(env_file=env) == 'box-3'
    assert dotenv_values(env)['PSYCODE_AGENT_TOKEN'].endswith('s' * 43)


def test_expired_or_revoked_preparation_preserves_current_configuration(tmp_path, monkeypatch):
    env = tmp_path / 'agent.env'
    original = 'BOX_ID=box-3\nPSYCODE_AGENT_TOKEN=old\n'
    env.write_text(original)
    def post(url, **kwargs):
        return httpx.Response(200, json=prepared(kwargs['json'])) if url.endswith('/vincular') else httpx.Response(400, text='PRIVATE')
    monkeypatch.setattr(pairing.httpx, 'post', post)
    with pytest.raises(pairing.PairingError):
        pairing.pair(server='https://example.test', code='ABCDE', env_file=env)
    assert env.read_text() == original
    assert pairing.resume_pairing(env_file=env) is None
    assert not (tmp_path / '.agent.env.candidate').exists()


def test_frozen_launcher_never_uses_python_module_flag_for_main_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr('sys.frozen', True, raising=False)
    monkeypatch.setattr('sys.executable', 'C:/Program Files/Psycode/PsycodeAgent.exe')
    command = application_command('run', tmp_path / 'agent.env')
    assert command[:2] == ['C:/Program Files/Psycode/PsycodeAgent.exe', 'run']
    assert '-m' not in command


@pytest.mark.parametrize('interruption', ['response', 'disk', 'publish'])
def test_smile_provisioning_recovers_after_activation_without_losing_machine_key(tmp_path, monkeypatch, interruption):
    from types import SimpleNamespace
    from psycode_agent import smile_credentials as vault
    from psycode_agent.smile_profile import SmileProfile
    env = tmp_path / 'agent.env'
    original = 'BOX_ID=box-3\nPSYCODE_AGENT_TOKEN=old\n'
    env.write_text(original)
    monkeypatch.setenv('PSYCODE_ENV_FILE', str(env))
    profile = SmileProfile(2, 'smile', 'https://smile.example.test/index.php/', 300, 60, 30,
                           'smile.json.v1', 'America/Santiago')
    secret = dict(version='1', revision=2, source=profile.source, url=profile.url,
                  username='synthetic-vps', password='fixture-${literal}')
    confirmations = []
    def post(url, **kwargs):
        if url.endswith('/vincular'):
            return httpx.Response(200, json=prepared(kwargs['json']))
        confirmations.append(kwargs)
        response = confirmed()
        data = response.json()
        data['data']['smile_credentials_version'] = '1'
        return httpx.Response(200, json=data)
    attempts = []
    def get(url, **kwargs):
        attempts.append(kwargs)
        assert url == 'https://example.test/api/v1/internal/smile-credentials'
        if interruption == 'response' and len(attempts) == 1:
            raise httpx.ReadTimeout('private-response')
        return httpx.Response(200, json={'success': True, 'data': secret})
    monkeypatch.setattr(pairing.httpx, 'post', post)
    monkeypatch.setattr(vault.httpx, 'get', get)
    with monkeypatch.context() as failing:
        if interruption == 'disk':
            failing.setattr(vault, 'write_private_text', Mock(side_effect=OSError('disk full')))
        if interruption == 'publish':
            failing.setattr(pairing, 'durable_replace', Mock(side_effect=OSError('publish interrupted')))
        with pytest.raises((pairing.PairingError, OSError)):
            pairing.pair(server='https://example.test', code='ABCDE', env_file=env)
    assert env.read_text() == original
    intent = tmp_path / '.agent.env.installation.json'
    assert secret['username'] not in intent.read_text()
    assert secret['password'] not in intent.read_text()
    assert pairing.resume_pairing(env_file=env) == 'box-3'
    assert len(confirmations) == 2 and confirmations[0] == confirmations[1]
    token = dotenv_values(env)['PSYCODE_AGENT_TOKEN']
    config = SimpleNamespace(backend_url='https://example.test', box_id='box-3', agent_token=token)
    assert vault.load_credentials(config, profile) == (secret['username'], secret['password'])
    assert secret['username'] not in env.read_text()
    assert not intent.exists()
