import hashlib
import json
from pathlib import Path
from jsonschema import Draft202012Validator, FormatChecker
from psycode_agent import protocol

ROOT=Path(__file__).resolve().parents[2]/'contracts'

def test_pinned_contracts_and_synthetic_examples():
    manifest=json.loads((ROOT/'manifest.json').read_text())
    for name,digest in manifest['sha256'].items():
        assert hashlib.sha256((ROOT/name).read_bytes()).hexdigest()==digest
    validator=Draft202012Validator(json.loads((ROOT/'control-v1.schema.json').read_text()),format_checker=FormatChecker())
    valid=json.loads((ROOT/'control-valid.json').read_text())
    validator.validate(valid)
    assert protocol.decode(json.dumps(valid))==valid
    assert list(validator.iter_errors(json.loads((ROOT/'control-invalid.json').read_text())))
    Draft202012Validator(json.loads((ROOT/'smile-native-v1.schema.json').read_text()),format_checker=FormatChecker()).validate(
        json.loads((ROOT/'smile-native-synthetic.json').read_text()))
    smile_check = Draft202012Validator(json.loads((ROOT/'smile-collector-check-v1.schema.json').read_text()))
    for sample in json.loads((ROOT/'smile-collector-check-valid.json').read_text()):
        smile_check.validate(sample)
    assert not smile_check.is_valid({"action": "claim", "password": "synthetic"})


def test_no_forbidden_runtime_imports():
    import ast
    import psycode_agent
    for path in Path(psycode_agent.__file__).parent.rglob('*.py'):
        for n in ast.walk(ast.parse(path.read_text())):
            names=([a.name for a in n.names] if isinstance(n,ast.Import) else [n.module or ''] if isinstance(n,ast.ImportFrom) else [])
            assert not any(name.split('.')[0] in {'backend','django','pymongo','speechmatics'} for name in names)


def test_smile_credentials_are_a_separate_versioned_contract():
    validator = Draft202012Validator(json.loads((ROOT/'smile-credentials-v1.schema.json').read_text()),
                                     format_checker=FormatChecker())
    data = dict(version='1', revision=2, source='smile', url='https://smile.example.test/index.php/',
                username='synthetic', password='fixture-${literal}')
    validator.validate(None)
    validator.validate(data)
    for change in ({'password': ''}, {'password': 'fixture\x00'}, {'password': 'fixture\n'},
                   {'username': ' '}, {'version': '2'}, {'revision': -1},
                   {'url': 'http://smile.example.test/index.php/'}, {'token': 'synthetic'}):
        assert not validator.is_valid({**data, **change})
    profile = Draft202012Validator(json.loads((ROOT/'smile-configuration-v1.schema.json').read_text()))
    assert not profile.is_valid(data)
    installation = Draft202012Validator(json.loads((ROOT/'pc-installation-v2.schema.json').read_text()),
                                        format_checker=FormatChecker())
    confirmed = dict(agent_id='11111111-1111-4111-8111-111111111111', box='box-3')
    installation.validate(confirmed)
    installation.validate({**confirmed, 'smile_credentials_version': '1'})


def test_audio_test_profile_negotiation_contract():
    schema = json.loads((ROOT / 'audio-test-profile-v1.schema.json').read_text())
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    validator.validate({'fragment_profile_version': '1'})
    data = dict(test_id='11111111-1111-4111-8111-111111111111', box='box-3',
                scenario='neutral', samples=9600000, started_at='2026-11-11T00:00:00Z',
                state='receiving', expected=1, accepted=0, analyzed=0, indeterminate=0,
                alerts=[], fragment_profile_version=1, audio_chunk_duration=600)
    validator.validate(data)
    assert not validator.is_valid({**data, 'audio_chunk_duration': 9})
    assert not validator.is_valid({**data, 'fragment_profile_version': '1'})
    assert not validator.is_valid({k: v for k, v in data.items() if k != 'audio_chunk_duration'})


def test_v2_audio_test_profile_requires_zero_overlap_without_changing_v1():
    validator = Draft202012Validator(json.loads((ROOT / 'audio-test-profile-v2.schema.json').read_text()))
    validator.validate({'fragment_profile_version': '2'})
    data = dict(test_id='11111111-1111-4111-8111-111111111111', box='box-3',
                scenario='neutral', samples=9600000, started_at='2026-11-11T00:00:00Z',
                state='receiving', expected=10, accepted=0, analyzed=0, indeterminate=0,
                alerts=[], fragment_profile_version=2, audio_chunk_duration=60, audio_chunk_overlap=0)
    validator.validate(data)
    for bad in (1, None, False):
        assert not validator.is_valid({**data, 'audio_chunk_overlap': bad})
    assert not validator.is_valid({k: v for k, v in data.items() if k != 'audio_chunk_overlap'})
    v1 = Draft202012Validator(json.loads((ROOT / 'audio-test-profile-v1.schema.json').read_text()))
    assert not v1.is_valid(data)


def test_control_overlap_requires_start_and_duration():
    from psycode_agent.protocol import envelope
    validator = Draft202012Validator(json.loads((ROOT / 'control-v1.schema.json').read_text()))
    data = dict(command_id='11111111-1111-4111-8111-111111111111',
                session_id='22222222-2222-4222-8222-222222222222', box='box-3', kind='inicio',
                scheduled_start='2026-11-11T00:00:00Z', scheduled_end='2026-11-11T01:00:00Z',
                audio_chunk_duration=600, audio_chunk_overlap=0)
    validator.validate(envelope('command', data))
    assert not validator.is_valid(envelope('command', {**data, 'kind': 'detencion'}))
    assert not validator.is_valid(envelope('command', {**data, 'audio_chunk_overlap': 1}))
    assert not validator.is_valid(envelope('command', {k: v for k, v in data.items() if k != 'audio_chunk_duration'}))


def test_remote_configuration_contract_and_legacy_reports():
    from uuid import uuid4
    validator=Draft202012Validator(json.loads((ROOT/'control-v1.schema.json').read_text()),format_checker=FormatChecker())
    cid=str(uuid4())
    effective={'audio_chunk_duration':60,'audio_chunk_overlap':1,'heartbeat_interval':.5}
    messages={
        'config_sync':dict(config_id=cid,version=1,base_local_revision=0,desired_config={'heartbeat_interval':15}),
        'config_received':dict(config_id=cid),
        'config_ack':dict(config_id=cid,success=True,local_revision=0,effective_config=effective),
        'config_local':dict(base_version=0,local_revision=0,effective_config=effective),
        'config_receipt':dict(config_id=cid,state='recibido')}
    for kind,payload in messages.items():
        message=protocol.envelope(kind,payload)
        validator.validate(message)
        assert protocol.decode(json.dumps(message))==message
    validator.validate(protocol.envelope('config_receipt',dict(version=0,local_revision=0)))
    validator.validate(protocol.envelope('config_ack',dict(config_id=cid,state='received')))
    for desired in ({'audio_chunk_duration':True},{'audio_chunk_duration':60},{'audio_chunk_overlap':0},{'heartbeat_interval':.5},
                    {'audio_chunk_duration':30,'audio_chunk_overlap':1},{'agent_token':'synthetic'}):
        assert not validator.is_valid(protocol.envelope('config_sync',{**messages['config_sync'],'desired_config':desired}))
    assert not validator.is_valid(protocol.envelope('config_ack',dict(config_id=cid)))
    assert not validator.is_valid(protocol.envelope('config_local',dict(base_version=0,local_revision=0,effective_config={})))
