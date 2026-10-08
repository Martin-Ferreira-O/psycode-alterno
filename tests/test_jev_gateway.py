"""Both credentials reach the real typed Decisions contract via HTTP doubles."""
import asyncio
import json

import httpx
import pytest

from whisper_compare.analysis import AnalysisPool
from whisper_compare.providers.http import ProviderError
from whisper_compare.providers.jev import JevAnalizador, questions, validate_response
from whisper_compare.providers.settings import Settings
from test_remote_providers import job, jev_response


@pytest.mark.parametrize('typesafe_key,router_key,selection,expected', [
    ('synthetic-direct', '', 'auto', 'typesafe'),
    ('', 'synthetic-router', 'auto', 'openrouter'),
    ('synthetic-direct', 'synthetic-router', 'auto', 'typesafe'),
    ('synthetic-direct', 'synthetic-router', 'openrouter', 'openrouter'),
    ('synthetic-direct', 'synthetic-router', 'typesafe', 'typesafe'),
])
def test_gateway_selection_and_secret_free_metadata(typesafe_key, router_key, selection, expected):
    config = Settings(jev_key=typesafe_key, openrouter_key=router_key,
                      jev_provider=selection, external_enabled=True)
    config.validate('jev')
    assert config.analysis_provider == expected
    assert config.analysis_key == (router_key if expected == 'openrouter' else typesafe_key)
    public = json.dumps(config.public())
    assert config.public()['jev_provider'] == expected
    for key in (typesafe_key, router_key):
        if key:
            assert key not in public and key not in repr(config)


@pytest.mark.parametrize('config,reason', [
    (Settings(external_enabled=True), 'TYPESAFE_API_KEY u OPENROUTER_API_KEY'),
    (Settings(jev_provider='openrouter', jev_key='synthetic-direct', external_enabled=True), 'Falta OPENROUTER_API_KEY'),
    (Settings(jev_provider='typesafe', openrouter_key='synthetic-router', external_enabled=True), 'Falta TYPESAFE_API_KEY'),
    (Settings(jev_provider='invalid', jev_key='synthetic-direct', external_enabled=True), 'JEV_PROVIDER'),
])
def test_explicit_selection_never_uses_other_credential(config, reason):
    with pytest.raises(ProviderError, match=reason): config.validate('jev')


@pytest.mark.parametrize('gateway', ['typesafe', 'openrouter'])
def test_selected_gateway_auth_endpoint_model_and_same_questions(monkeypatch, gateway):
    calls = []
    config = Settings(jev_key='synthetic-direct' if gateway == 'typesafe' else '',
                      openrouter_key='synthetic-router' if gateway == 'openrouter' else '',
                      external_enabled=True, redact_terms=('Nombre Sintético',))
    def handler(req):
        calls.append(req)
        assert str(req.url) == config.analysis_endpoint
        assert req.headers['authorization'] == f'Bearer {config.analysis_key}'
        payload = json.loads(req.content)
        assert payload['model'] == config.analysis_model
        assert payload['questions'] == questions()
        assert 'Nombre Sintético' not in json.dumps(payload)
        assert 'session-a' not in json.dumps(payload)
        response = jev_response()
        response['model'] = config.analysis_model
        if gateway == 'openrouter': response['usage']['cost'] = .00002
        return httpx.Response(200, json=response)
    client_constructor = httpx.Client
    monkeypatch.setattr('whisper_compare.providers.jev.httpx.Client',
                        lambda **kwargs: client_constructor(transport=httpx.MockTransport(handler), **kwargs))
    analyzer = JevAnalizador(config)
    prepared = analyzer.prepare('text')
    assert prepared['provider'] == gateway
    assert prepared['model'] == config.analysis_model
    assert calls == []  # Preparation never validates credentials against a live API.
    output = analyzer.analyze(job(text='Nombre Sintético: He pensado en suicidarme'))
    assert len(calls) == 1
    item = output['items'][0]
    assert item['gateway'] == gateway
    assert item['model'] == config.analysis_model
    assert item['text_state'] == 'evaluated'
    assert item['candidates'][0]['matrix_level'] == 2
    if gateway == 'openrouter': assert output['usage']['cost'] == .00002


def test_openrouter_wrong_model_response_is_unavailable_without_fallback():
    calls = []
    def handler(req):
        calls.append(req)
        return httpx.Response(200, json=jev_response())  # Direct model ID, not the OpenRouter ID.
    config = Settings(jev_key='synthetic-direct', openrouter_key='synthetic-router',
                      jev_provider='openrouter', external_enabled=True)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        output = JevAnalizador(config, client).analyze(job())
    assert len(calls) == 1 and calls[0].url.host == 'openrouter.ai'
    assert output['items'][0]['text_state'] == 'unavailable'
    assert output['errors']['text'] == 'Modelo JEV inesperado'


@pytest.mark.parametrize('cost', [float('nan'), float('inf'), -1., True, '0.01'])
def test_invalid_openrouter_cost_is_rejected(cost):
    response = jev_response()
    response['model'] = 'typesafe/jev-1.13'
    response['usage']['cost'] = cost
    with pytest.raises(ProviderError, match='Costo JEV'): validate_response(response, 'typesafe/jev-1.13')


def test_environment_only_openrouter_key_is_enough(monkeypatch):
    monkeypatch.delenv('TYPESAFE_API_KEY', raising=False)
    monkeypatch.setenv('OPENROUTER_API_KEY', 'synthetic-router')
    monkeypatch.setenv('JEV_PROVIDER', 'auto')
    monkeypatch.setenv('HABLA_EXTERNAL_PROCESSING_ENABLED', '1')
    config = Settings.from_env()
    config.validate('jev')
    assert config.analysis_provider == 'openrouter'
    assert config.analysis_model == 'typesafe/jev-1.13'


def test_real_remote_worker_prepares_with_only_openrouter_key(monkeypatch):
    monkeypatch.delenv('TYPESAFE_API_KEY', raising=False)
    monkeypatch.setenv('OPENROUTER_API_KEY', 'synthetic-router')
    monkeypatch.setenv('JEV_PROVIDER', 'auto')
    monkeypatch.setenv('HABLA_EXTERNAL_PROCESSING_ENABLED', '1')
    async def run():
        pool = AnalysisPool(remote=True)
        try:
            await pool.prepare()
            assert pool.available
            assert pool.status['text']['provider'] == 'openrouter'
            assert pool.status['text']['model'] == 'typesafe/jev-1.13'
            empty = job()
            empty['result'].update(words=[], text='')
            output = await pool.request({'op': 'analyze', **empty})
            assert output['items'] == []
        finally:
            await pool.close()
    asyncio.run(run())


@pytest.mark.parametrize('returned,valid', [
    ('typesafe/jev-1.13', True), ('typesafe/jev-1.13-20260917', True),
    ('typesafe/jev-1.13-20260230', False), ('typesafe/jev-1.14-20260917', False),
    ('typesafe/jev-1.13-latest', False), ('jev-1.13', False),
    ('other/jev-1.13-20260917', False), (None, False),
])
def test_openrouter_version_alias_is_strict(returned, valid):
    data = jev_response()
    data['model'] = returned
    if valid:
        assert validate_response(data, 'typesafe/jev-1.13', 'openrouter')[2]['input_tokens'] >= 0
    else:
        with pytest.raises(ProviderError, match='Modelo JEV'):
            validate_response(data, 'typesafe/jev-1.13', 'openrouter')


def test_explicit_model_pin_and_direct_gateway_remain_exact():
    data = jev_response()
    data['model'] = 'typesafe/jev-1.13-20260917'
    with pytest.raises(ProviderError):
        validate_response(data, 'typesafe/jev-1.13-20260916', 'openrouter')
    with pytest.raises(ProviderError):
        validate_response(data, 'typesafe/jev-1.13', 'typesafe')


def test_openrouter_optional_choice_metrics_and_invalid_present_metric():
    data = jev_response()
    data['model'] = 'typesafe/jev-1.13-20260917'
    del data['answers']['context']['confidence']
    del data['answers']['context']['probabilities']
    validate_response(data, 'typesafe/jev-1.13', 'openrouter')
    data['answers']['context']['confidence'] = float('nan')
    with pytest.raises(ProviderError):
        validate_response(data, 'typesafe/jev-1.13', 'openrouter')


def test_actual_dated_identifier_reaches_classification_without_fallback():
    config = Settings(openrouter_key='synthetic-router', external_enabled=True)
    def handler(req):
        data = jev_response()
        data['model'] = 'typesafe/jev-1.13-20260917'
        return httpx.Response(200, json=data)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        output = JevAnalizador(config, client).analyze(job())
    assert output['errors'] == {}
    assert output['items'][0]['text_state'] == 'evaluated'
    assert output['items'][0]['model'] == 'typesafe/jev-1.13-20260917'
    assert output['items'][0]['requested_model'] == 'typesafe/jev-1.13'
