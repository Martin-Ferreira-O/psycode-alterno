import hashlib
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from psycode_agent.smile import SmileCollector


def test_collection_and_report_remain_stable_after_lost_receipt():
    raw=(Path(__file__).parents[2]/'contracts/smile-synthetic.xlsx').read_bytes()
    operation={'collection_id':'11111111-1111-4111-8111-111111111111','generation':8,'boxes':['box-3']}
    reports=[]
    downloads=[]
    with tempfile.TemporaryDirectory() as root:
        cfg=SimpleNamespace(agent_state_root=root,box_id='box-3',smile_source='smile',
            smile_command='synthetic-downloader',smile_timeout=1)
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
            with pytest.raises(ConnectionError):collector.collect_once()
            assert (collector.root/'report.xlsx').exists()
            collector.collect_once()
        assert len(downloads)==1
        assert reports[0]==reports[1]
        assert not (collector.root/'report.xlsx').exists()
        assert collector.last_sync==reports[0]['obtained_at']


def test_download_failure_cannot_publish_empty_agenda():
    with tempfile.TemporaryDirectory() as root:
        cfg=SimpleNamespace(agent_state_root=root,box_id='box-3',smile_source='smile',
            smile_command='synthetic-downloader',smile_timeout=1)
        collector=SmileCollector(cfg);calls=[]
        def http(endpoint,**kwargs):
            calls.append(endpoint);return {'collection_id':'synthetic','generation':1,'boxes':['box-3']}
        collector._http=http
        with patch('psycode_agent.smile.subprocess.run',side_effect=TimeoutError):
            with pytest.raises(TimeoutError):collector.collect_once()
        assert calls==['agenda-collections']
        assert not (collector.root/'pending.json').exists()


def test_restart_after_update_replays_pending_excel_with_same_identity(tmp_path):
    raw=(Path(__file__).parents[2]/'contracts/smile-synthetic.xlsx').read_bytes()
    operation={'collection_id':'11111111-1111-4111-8111-111111111111','boxes':['box-3']}
    cfg=SimpleNamespace(agent_state_root=str(tmp_path),box_id='box-3',smile_source='smile',
                        smile_command='synthetic-downloader',smile_timeout=1,smile_format='smile.excel.v1')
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
        with pytest.raises(TimeoutError):collector.collect_once()
    # La actualización cambia al HTTP/JSON predeterminado, pero no el pendiente.
    cfg.smile_command=''
    cfg.smile_format='smile.json.v1'
    restarted=SmileCollector(cfg)
    def receipt(endpoint,**kwargs):
        assert endpoint=='agenda-reports'
        assert json.loads(kwargs['data']['metadata'])==reports[0]
        assert kwargs['files']['archivo'][0]=='report.xlsx'
        assert kwargs['files']['archivo'][1].read()==raw
        return {**operation,'outcome':'valid'}
    restarted._http=receipt
    with patch('psycode_agent.smile.subprocess.run') as downloader:
        restarted.collect_once()
        downloader.assert_not_called()
    assert not (restarted.root/'pending.json').exists()
    assert not (restarted.root/'report.xlsx').exists()


def test_bundled_scraper_cli_keeps_native_contract_and_central_scope():
    native=(Path(__file__).parents[2]/'contracts/smile-native-synthetic.json').read_bytes()
    operation={'collection_id':'11111111-1111-4111-8111-111111111111','generation':8,'boxes':['box-3'],
               'formats':['smile.json.v1']}
    with tempfile.TemporaryDirectory() as root:
        cfg=SimpleNamespace(agent_state_root=root,box_id='box-3',smile_source='smile',
                            smile_command='',smile_timeout=1,smile_format='smile.json.v1')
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
        with patch('psycode_agent.smile.subprocess.run',side_effect=download):collector.collect_once()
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
