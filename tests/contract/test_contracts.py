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
