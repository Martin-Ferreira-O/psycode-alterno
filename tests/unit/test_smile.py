import hashlib
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from psycode_agent.smile import SmileCollector, scraper_environment
from psycode_agent.smile_profile import SmileProfile

JSON = SmileProfile(1, "smile", "https://smile.example.test/index.php/", 300, 60, 30, "smile.json.v1", "America/Santiago")
EXCEL = SmileProfile(**{**JSON.__dict__, "format": "smile.excel.v1"})


@pytest.fixture(autouse=True)
def private_credentials(monkeypatch, tmp_path):
    # Las pruebas de persistencia/cifrado están en test_smile_credentials.py.
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("PSYCODE_ENV_FILE", str(env_file))
    monkeypatch.setattr("psycode_agent.smile.load_credentials", lambda config, profile: ("synthetic", "fixture"))


def test_windows_executable_uses_provisioned_credentials(monkeypatch):
    monkeypatch.setattr("sys.frozen", True, raising=False)
    env = scraper_environment(JSON, SimpleNamespace())
    assert (env["SMILE_USER"], env["SMILE_PASSWORD"]) == ("synthetic", "fixture")


def test_collection_and_report_remain_stable_after_lost_receipt():
    raw=(Path(__file__).parents[2]/'contracts/smile-synthetic.xlsx').read_bytes()
    operation={'collection_id':'11111111-1111-4111-8111-111111111111','generation':8,'boxes':['box-3']}
    reports=[]
    downloads=[]
    with tempfile.TemporaryDirectory() as root:
        cfg=SimpleNamespace(agent_state_root=root,box_id='box-3')
        collector=SmileCollector(cfg)
        def download(argv,**kwargs):
            downloads.append(argv);Path(argv[-1]).write_bytes(raw)
        def http(endpoint,**kwargs):
            if endpoint=='agenda-collections':return operation
            m=json.loads(kwargs['data']['metadata']);reports.append(m)
            assert kwargs['files']['archivo'][1].read()==raw
            assert m['checksum']==hashlib.sha256(raw).hexdigest()
            if len(reports)==1:raise ConnectionError('synthetic lost response')
            return {**operation,'outcome':'valid'}
        collector._http=http
        with patch('psycode_agent.smile.subprocess.run',side_effect=download):
            with pytest.raises(ConnectionError):collector.collect_once(EXCEL)
            assert (collector.root/'report.xlsx').exists()
            collector.collect_once(EXCEL)
        assert len(downloads)==1
        assert reports[0]==reports[1]
        assert not (collector.root/'report.xlsx').exists()
        assert collector.last_sync==reports[0]['obtained_at']


def test_download_failure_cannot_publish_empty_agenda():
    with tempfile.TemporaryDirectory() as root:
        cfg=SimpleNamespace(agent_state_root=root,box_id='box-3')
        collector=SmileCollector(cfg);calls=[]
        def http(endpoint,**kwargs):
            calls.append(endpoint);return {'collection_id':'synthetic','generation':1,'boxes':['box-3']}
        collector._http=http
        with patch('psycode_agent.smile.subprocess.run',side_effect=TimeoutError):
            with pytest.raises(TimeoutError):collector.collect_once(JSON)
        assert calls==['agenda-collections']
        assert not (collector.root/'pending.json').exists()


def test_restart_after_update_replays_pending_excel_with_same_identity(tmp_path):
    raw=(Path(__file__).parents[2]/'contracts/smile-synthetic.xlsx').read_bytes()
    operation={'collection_id':'11111111-1111-4111-8111-111111111111','boxes':['box-3']}
    cfg=SimpleNamespace(agent_state_root=str(tmp_path),box_id='box-3')
    collector=SmileCollector(cfg)
    reports=[]
    def http(endpoint,**kwargs):
        if endpoint=='agenda-collections':return operation
        reports.append(json.loads(kwargs['data']['metadata']))
        assert kwargs['files']['archivo'][1].read()==raw
        raise TimeoutError('synthetic lost receipt')
    collector._http=http
    def download(argv,**kwargs):Path(argv[-1]).write_bytes(raw)
    with patch('psycode_agent.smile.subprocess.run',side_effect=download):
        with pytest.raises(TimeoutError):collector.collect_once(EXCEL)
    # La actualización cambia al HTTP/JSON predeterminado, pero no el pendiente.
    restarted=SmileCollector(cfg)
    (tmp_path / ".env").unlink()
    def receipt(endpoint,**kwargs):
        assert endpoint=='agenda-reports'
        assert json.loads(kwargs['data']['metadata'])==reports[0]
        assert kwargs['files']['archivo'][0]=='report.xlsx'
        assert kwargs['files']['archivo'][1].read()==raw
        return {**operation,'outcome':'valid'}
    restarted._http=receipt
    with patch('psycode_agent.smile.subprocess.run') as downloader:
        restarted.collect_once(JSON)
        downloader.assert_not_called()
    assert not (restarted.root/'pending.json').exists()
    assert not (restarted.root/'report.xlsx').exists()


def test_missing_local_credentials_do_not_start_a_collection(monkeypatch, tmp_path):
    (tmp_path / ".env").unlink()
    def missing(*args):
        raise ValueError("SMILE_CREDENTIALS_MISSING_OR_INVALID")
    monkeypatch.setattr("psycode_agent.smile.load_credentials", missing)
    monkeypatch.setenv("USUARIO", "ambient-user")
    monkeypatch.setenv("PASSWORD", "ambient-password")
    collector = SmileCollector(SimpleNamespace(agent_state_root=str(tmp_path), box_id="box-3"))
    monkeypatch.setattr(collector, "_http", lambda *a, **kw: pytest.fail("Recolección solicitada"))
    with pytest.raises(ValueError, match="SMILE_CREDENTIALS_MISSING_OR_INVALID"):
        collector.collect_once(JSON)


def test_bundled_scraper_cli_keeps_native_contract_and_central_scope():
    native=(Path(__file__).parents[2]/'contracts/smile-native-synthetic.json').read_bytes()
    operation={'collection_id':'11111111-1111-4111-8111-111111111111','generation':8,'boxes':['box-3'],
               'formats':['smile.json.v1']}
    with tempfile.TemporaryDirectory() as root:
        cfg=SimpleNamespace(agent_state_root=root,box_id='box-3')
        collector=SmileCollector(cfg);seen=[]
        def download(argv,**kwargs):
            seen.append(argv)
            Path(argv[argv.index('--salida')+1]).write_bytes(native)
        def http(endpoint,**kwargs):
            if endpoint=='agenda-collections':return operation
            metadata=json.loads(kwargs['data']['metadata'])
            assert metadata['format_version']=='smile.json.v1'
            assert kwargs['files']['archivo'][1].read()==native
            return {**operation,'outcome':'valid'}
        collector._http=http
        with patch('psycode_agent.smile.subprocess.run',side_effect=download):collector.collect_once(JSON)
        assert seen[0][1:3]==['-m','psycode_agent.smile_scraper']
        assert seen[0][seen[0].index('--boxes')+1]=='3'
        assert '--headless' not in seen[0]
        assert not (collector.root/'report.json').exists()


def test_delivered_normalizer_keeps_ids_and_rejects_duplicate_or_foreign_rows():
    from datetime import date
    from psycode_agent.smile_scraper import normalize_rows,ScraperError
    row=dict(smile_cita_id='synthetic',smile_box_id='8',fecha='27/10/2026',hora_inicio='09:00',
             duracion_minutos=60,estado='CONFIRMADA',codigo_estado='synthetic')
    day=date(2026,10,27)
    result=normalize_rows([row],3,day,day)
    assert result[0]['box']==3 and result[0]['smile_cita_id']=='synthetic'
    with pytest.raises(ScraperError):normalize_rows([row,row],3,day,day)
    with pytest.raises(ScraperError):normalize_rows([{**row,'smile_box_id':'9'}],3,day,day)


def test_http_sources_match_documented_provenance():
    from psycode_agent import smile_scraper, smile_http
    provenance=json.loads((Path(__file__).parents[2]/'docs/SMILE-PROVENANCE.json').read_text())
    assert hashlib.sha256(Path(smile_scraper.__file__).read_bytes()).hexdigest()==provenance['sha256']
    assert hashlib.sha256(Path(smile_http.__file__).read_bytes()).hexdigest()==provenance['http_sha256']


def test_bundled_collector_publishes_catalogue_and_pins_authorized_real_ids(monkeypatch,tmp_path):
    cfg=SimpleNamespace(agent_state_root=str(tmp_path),box_id='box-3')
    collector=SmileCollector(cfg);calls=[];commands=[]
    rooms=[{'box':'box-18','name':'BOX DE ATENCIÓN 18','smile_box_id':'91'}]
    operation={'collection_id':'11111111-1111-4111-8111-111111111111','boxes':['box-18'],
        'catalogue_supported':True,'room_mapping':{'box-18':'91'}}
    def http(endpoint,**kwargs):
        calls.append(endpoint)
        if endpoint=='agenda-collections':return operation
        if endpoint=='smile-room-catalogues':
            assert kwargs['json']['rooms']==rooms
            return operation
        assert json.loads(kwargs['data']['metadata'])['boxes']==['box-18']
        return {**operation,'outcome':'valid'}
    def download(argv,**kwargs):
        commands.append(argv)
        if '--catalogo' in argv:
            Path(argv[argv.index('--salida')+1]).write_text(json.dumps(rooms))
        else:
            assert argv[argv.index('--boxes')+1]=='18'
            assert json.loads(Path(argv[argv.index('--room-map')+1]).read_text())=={'box-18':'91'}
            Path(argv[argv.index('--salida')+1]).write_text('[]')
    collector._http=http
    monkeypatch.setattr('psycode_agent.smile.subprocess.run',download)
    collector.collect_once(JSON)
    assert calls==['agenda-collections','smile-room-catalogues','agenda-reports']
    assert len(commands)==2
    operation['boxes']=[];operation['room_mapping']={};calls.clear();commands.clear()
    collector.collect_once(JSON)
    assert calls==['agenda-collections','smile-room-catalogues'] and len(commands)==1


def test_failed_catalogue_does_not_publish_empty_snapshot(monkeypatch,tmp_path):
    cfg=SimpleNamespace(agent_state_root=str(tmp_path),box_id='box-3')
    collector=SmileCollector(cfg);calls=[]
    def http(endpoint,**kwargs):
        calls.append(endpoint);return {'collection_id':'synthetic','boxes':['box-3'],'catalogue_supported':True}
    collector._http=http
    monkeypatch.setattr('psycode_agent.smile.subprocess.run',lambda *a,**k: (_ for _ in ()).throw(TimeoutError()))
    with pytest.raises(TimeoutError):collector.collect_once(JSON)
    assert calls==['agenda-collections']
    assert not (collector.root/'pending.json').exists()


def test_catalogue_schema_preserves_explicit_real_id_correspondence():
    from jsonschema import Draft202012Validator, FormatChecker
    root=Path(__file__).parents[2]
    schema=json.loads((root/'contracts/smile-room-catalogue-v1.schema.json').read_text())
    payload={'version':'1.0','source':'smile','collection_id':'11111111-1111-4111-8111-111111111111',
        'rooms':[{'box':'box-18','name':'BOX DE ATENCIÓN 18','smile_box_id':'91'}]}
    Draft202012Validator(schema,format_checker=FormatChecker()).validate(payload)


def test_polling_enables_updates_and_disables_collection_without_restart(monkeypatch, tmp_path):
    from dataclasses import replace

    changed = replace(JSON, revision=2, interval=600, url="https://other.example.test/index.php/")
    replies = iter([None, JSON, JSON, changed, None, None])
    collector = SmileCollector(SimpleNamespace(box_id="box-3", agent_state_root=str(tmp_path)))
    calls = []
    polls = []

    def profile(_):
        polls.append(1)
        value = next(replies)
        if len(polls) == 6:
            collector.stop.set()
        return value

    monkeypatch.setattr("psycode_agent.smile.fetch_profile", profile)
    monkeypatch.setattr(collector.stop, "wait", lambda _: None)
    monkeypatch.setattr(collector, "collect_once", calls.append)
    collector.run()
    assert calls == [JSON, changed]


def test_agent_ignores_local_smile_operational_variables():
    from psycode_agent.config import AgentConfig

    config = AgentConfig.from_values({
        "BOX_ID": "box-3", "SMILE_SOURCE": "legacy", "SMILE_COMMAND": "example",
        "SMILE_INTERVAL": "invalid", "SMILE_TIMEOUT": "invalid",
    })
    assert not any(hasattr(config, key) for key in ("smile_source", "smile_command", "smile_interval", "smile_timeout"))
