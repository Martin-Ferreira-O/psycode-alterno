from pathlib import Path
import os
from uuid import uuid4
from unittest.mock import Mock

import httpx
import pytest
from dotenv import dotenv_values
from psycode_agent.pairing import pair, PairingError
from psycode_agent.command_journal import CommandJournal


def response(box='box-18'):
    agent = str(uuid4())
    return {'success': True, 'data': {'agent_id': agent, 'box': box, 'api_key': agent + '.' + 's' * 43}}


def test_code_exchange_saves_key_without_overwriting_obs_and_other_settings(tmp_path, monkeypatch):
    target = tmp_path / 'agent.env'
    target.write_text('# Synthetic configuration\nOBSW_PASSWORD=kept\nSTREAM_URL=rtmp://localhost/test\n')
    data = response()
    post = Mock(return_value=httpx.Response(200, json=data))
    monkeypatch.setattr('psycode_agent.pairing.httpx.post', post)
    assert pair(server='https://example.test', code='abcde', env_file=target) == 'box-18'
    saved = dotenv_values(target)
    assert saved['OBSW_PASSWORD'] == 'kept'
    assert saved['PSYCODE_AGENT_TOKEN'] == data['data']['api_key']
    assert saved['BOX_ID'] == 'box-18'
    assert saved['PSYCODE_WEBSOCKET_URL'] == 'wss://example.test/ws/v1/agents'
    assert 'ABCDE' not in target.read_text()
    assert '# Synthetic configuration' in target.read_text()
    assert post.call_args.kwargs['follow_redirects'] is False
    assert 'verify' not in post.call_args.kwargs  # Mantiene verificación TLS por defecto.
    if os.name != 'nt':
        assert target.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('status', [400, 429, 500, 302])
def test_rejected_or_redirected_exchange_keeps_existing_configuration(tmp_path, monkeypatch, status):
    target = tmp_path / 'agent.env'
    original = 'OBSW_PASSWORD=kept\nPSYCODE_AGENT_TOKEN=old\n'
    target.write_text(original)
    monkeypatch.setattr('psycode_agent.pairing.httpx.post', Mock(return_value=httpx.Response(status, text='PRIVATE')))
    with pytest.raises(PairingError) as error:
        pair(server='https://example.test', code='ABCDE', env_file=target)
    assert 'PRIVATE' not in str(error.value)
    assert target.read_text() == original
    assert not list(tmp_path.glob('*.pair-*'))


def test_lost_response_preserves_progress_and_current_credentials(tmp_path, monkeypatch):
    target = tmp_path / 'agent.env'
    target.write_text('OBSW_PASSWORD=kept\n')
    post = Mock(side_effect=httpx.ConnectError('PRIVATE'))
    monkeypatch.setattr('psycode_agent.pairing.httpx.post', post)
    with pytest.raises(PairingError, match='conservó el progreso'):
        pair(server='https://example.test', code='ABCDE', env_file=target)
    assert post.call_count == 1
    assert target.read_text() == 'OBSW_PASSWORD=kept\n'


@pytest.mark.parametrize('url', ['http://example.test', 'https://u:p@example.test', 'https://example.test/path', 'https://example.test?code=x'])
def test_insecure_or_credential_urls_are_rejected_before_network(tmp_path, monkeypatch, url):
    post = Mock()
    monkeypatch.setattr('psycode_agent.pairing.httpx.post', post)
    with pytest.raises(PairingError):
        pair(server=url, code='ABCDE', env_file=tmp_path / 'agent.env')
    post.assert_not_called()


def test_existing_room_is_bound_in_exchange_and_cannot_be_silently_changed(tmp_path, monkeypatch):
    target = tmp_path / 'agent.env'
    target.write_text('BOX_ID=box-3\n')
    post = Mock(return_value=httpx.Response(200, json=response('box-18')))
    monkeypatch.setattr('psycode_agent.pairing.httpx.post', post)
    with pytest.raises(PairingError, match='otra sala'):
        pair(server='https://example.test', code='ABCDE', env_file=target)
    assert post.call_args.kwargs['json']['expected_box'] == 'box-3'
    assert target.read_text() == 'BOX_ID=box-3\n'


def test_dynamic_room_is_accepted_by_local_journal(tmp_path):
    journal = CommandJournal(tmp_path, 'box-108')
    assert journal.root == tmp_path / 'box-108'
    for bad in ('box-0', 'box-../x', 'box-01'):
        with pytest.raises(ValueError):
            CommandJournal(tmp_path, bad)


def test_cli_pairing_prompts_for_code_without_requiring_obs_configuration(tmp_path, monkeypatch, capsys):
    from psycode_agent import __main__ as cli
    monkeypatch.setattr('sys.argv', ['psycode-agent', 'vincular', '--server', 'https://example.test', '--env-file', str(tmp_path / 'agent.env')])
    fake = Mock(return_value='box-18')
    monkeypatch.setattr('psycode_agent.pairing.pair_interactive', fake)
    cli.main()
    assert 'box-18' in capsys.readouterr().out
    fake.assert_called_once()
