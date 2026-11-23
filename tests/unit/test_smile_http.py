"""Protocolo Smile sintético; sin navegador, red ni credenciales reales."""
from datetime import date
import json
import os
from pathlib import Path
import ssl
import sys
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
from jsonschema import Draft202012Validator, FormatChecker
import pytest

from psycode_agent import smile_http, smile_scraper
from psycode_agent.smile import SmileCollector
from psycode_agent.smile_profile import SmileProfile, fetch_profile
from psycode_agent.smile_credentials import sync_credentials

BASE = 'https://smile.example.test/providencia/usmile/index.php/'
DAY = date(2030, 4, 5)
LOGIN = '<form method="post"><input name="login"><input type="password" name="password"><input type="hidden" name="token" value="synthetic"></form>'
ROOT = Path(__file__).parents[2]


def agenda(selected='8', rows='', *, table=True):
    form = '<form id="buscar" method="post"><input name="token" value="agenda-token"><select name="clinicafisica">'
    for box, internal in smile_scraper.BOX_IDS.items():
        form += f'<option value="{internal}" {"selected" if internal == selected else ""}>BOX DE ATENCIÓN {box}</option>'
    form += '</select></form>'
    if not table:
        return form
    return form + ('<table><thead><tr><th>FECHA</th><th>HORA</th><th>DUR</th>'
                   '<th>A</th><th>B</th><th>C</th><th>D</th><th>ESTATUS</th></tr></thead>'
                   f'<tbody id="citas">{rows}</tbody></table>')


def row(identifier='synthetic-id', day='05/04/2030', duration='01:30'):
    return (f'<tr class="row_table"><td>{day}</td><td>09:00</td><td>{duration}</td>'
            '<td>synthetic ignored</td><td></td><td></td><td></td><td>CONFIRMADA'
            f'<input class="n_cita" value="{identifier}"><input class="estatus" value="C"></td></tr>')


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    for name in list(os.environ):
        if name.startswith('SMILE_'):
            monkeypatch.delenv(name)
    monkeypatch.setenv('SMILE_URL', BASE)
    monkeypatch.setenv('SMILE_USER', 'synthetic-user')
    monkeypatch.setenv('SMILE_PASSWORD', 'synthetic-${literal}')


def args(tmp_path, **kwargs):
    return SimpleNamespace(url=None, boxes=[3, 4], ca_file=None, formato='json', salida=tmp_path / 'report.json',
                           env_file=tmp_path / 'missing.env', **kwargs)


def install_transport(monkeypatch, handler):
    real_client = httpx.Client
    monkeypatch.setattr(smile_http.httpx, 'Client', lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))


def test_full_http_session_preserves_scope_ids_and_contract(monkeypatch, tmp_path):
    calls = []
    def handler(req):
        calls.append(req)
        if len(calls) == 1:
            return httpx.Response(200, text=LOGIN, headers={'Set-Cookie': 'sid=synthetic; Path=/; Secure'})
        assert 'sid=synthetic' in req.headers['Cookie']
        assert 'Chrome/' in req.headers['User-Agent']
        values = parse_qs(req.content.decode())
        if len(calls) == 2:
            assert values == {'login': ['SYNTHETIC-USER'], 'password': ['SYNTHETIC-${LITERAL}'], 'token': ['synthetic']}
            return httpx.Response(302, headers={'Location': BASE + 'admin'})
        if req.method == 'GET':
            return httpx.Response(200, text=agenda(table=False))
        box_id = values['clinicafisica'][0]
        assert values == {'token': ['agenda-token'], 'excel': ['0'], 'imprimir': ['0'], 'recargar': ['1'],
                          'clinicafisica': [box_id], 'fecha1': [DAY.isoformat()], 'fecha2': [DAY.isoformat()]}
        return httpx.Response(200, text=agenda(box_id, row('id-' + box_id)))
    install_transport(monkeypatch, handler)
    result = smile_scraper.scrape(args(tmp_path), DAY, DAY)
    assert [r['box'] for r in result] == [3, 4]
    assert [r['smile_cita_id'] for r in result] == ['id-8', 'id-9']
    assert all(r['duracion_minutos'] == 90 for r in result)
    schema = json.loads((ROOT / 'contracts/smile-native-v1.schema.json').read_text())
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(result)
    assert len(calls) == 6  # Login GET/POST, redirect, selector y dos POST.


def test_collects_with_provisioned_credentials_and_server_profile_despite_legacy_settings(monkeypatch, tmp_path):
    config = SimpleNamespace(agent_state_root=str(tmp_path), box_id="box-3",
                             backend_url="https://psycode.example.test", agent_token="synthetic-machine", http_timeout=15)
    profile = dict(revision=2, source="smile", url=BASE, interval=300, timeout=60, request_timeout=30,
                   format="smile.json.v1", timezone="America/Santiago")
    monkeypatch.setenv("SMILE_URL", "https://legacy.example.test/index.php/")
    monkeypatch.setenv("SMILE_CA_FILE", "/legacy/ca.pem")
    monkeypatch.setenv("SMILE_IGNORE_HTTPS_ERRORS", "true")
    monkeypatch.setenv("USUARIO", "ambient-user")
    monkeypatch.setenv("PASSWORD", "ambient-password")
    env_file = tmp_path / "agent.env"
    env_file.write_text("USUARIO=file-user\nPASSWORD='file-${literal}'\n", encoding="utf-8")
    monkeypatch.setenv("PSYCODE_ENV_FILE", str(env_file))

    def get(url, **kwargs):
        if url.endswith("/smile-credentials"):
            assert kwargs["follow_redirects"] is False
            return httpx.Response(200, request=httpx.Request("GET", url), json={"success": True, "data": {
                "version": "1", "revision": 2, "source": "smile", "url": BASE,
                "username": "vps-user", "password": "vps-${literal}",
            }})
        assert url == config.backend_url + "/api/v2/internal/smile-configuration"
        assert kwargs["headers"]["Authorization"] == "Agent " + config.agent_token
        assert "verify" not in kwargs
        return httpx.Response(200, request=httpx.Request("GET", url), json={"data": profile})

    monkeypatch.setattr(httpx, "get", get)
    remote = fetch_profile(config)

    def handler(req):
        assert req.url.host == "smile.example.test"
        if req.url.path.endswith("/login/"):
            if req.method == "GET":
                return httpx.Response(200, text=LOGIN)
            values = parse_qs(req.content.decode())
            assert values["login"] == ["VPS-USER"]
            assert values["password"] == ["VPS-${LITERAL}"]
            return httpx.Response(200, text="<html>Inicio</html>")
        if req.method == "GET":
            return httpx.Response(200, text=agenda(table=False))
        values = parse_qs(req.content.decode())
        assert values["clinicafisica"] == ["8"]
        day = date.fromisoformat(values["fecha1"][0]).strftime("%d/%m/%Y")
        return httpx.Response(200, text=agenda("8", row(day=day)))

    install_transport(monkeypatch, handler)
    real_client = smile_http.httpx.Client
    verifications = []

    def client(**kwargs):
        verifications.append(kwargs["verify"])
        return real_client(**kwargs)

    monkeypatch.setattr(smile_http.httpx, "Client", client)
    collector = SmileCollector(config)
    requests = []

    def http(endpoint, **kwargs):
        requests.append(endpoint)
        if endpoint == "agenda-collections":
            assert kwargs["json"] == {"source": "smile", "revision": 2}
            return {"collection_id": "synthetic", "boxes": ["box-3"]}
        assert json.load(kwargs["files"]["archivo"][1])[0]["smile_cita_id"] == "synthetic-id"
        return {"collection_id": "synthetic", "outcome": "valid"}

    def download(argv, *, env, **kwargs):
        assert "--env-file" not in argv and "--sin-tls" not in argv
        assert not {"SMILE_CA_FILE", "SMILE_IGNORE_HTTPS_ERRORS", "SMILE_URL", "PSYCODE_ENV_FILE"} & env.keys()
        with monkeypatch.context() as child:
            child.setattr(os, "environ", env)
            child.setattr(sys, "argv", argv[2:])
            assert smile_scraper.main() == 0

    monkeypatch.setattr(collector, "_http", http)
    monkeypatch.setattr("psycode_agent.smile.subprocess.run", download)
    collector.collect_once(remote)
    assert requests == ["agenda-collections", "agenda-reports"]
    assert verifications == [True]
    assert collector.last_sync


def test_excel_posts_export_fields_and_returns_original_bytes(monkeypatch, tmp_path):
    raw = (ROOT / 'contracts/smile-synthetic.xlsx').read_bytes()
    calls = []
    def handler(req):
        calls.append(req)
        if len(calls) == 1:
            return httpx.Response(200, text=LOGIN)
        if len(calls) == 2:
            return httpx.Response(200, text='<html>Inicio</html>')
        if req.method == 'GET':
            return httpx.Response(200, text=agenda(table=False))
        values = parse_qs(req.content.decode())
        assert values['excel'] == ['1'] and values['clinicafisica'] == ['8']
        assert values['fecha1'] == values['fecha2'] == [DAY.isoformat()]
        return httpx.Response(200, content=raw)
    install_transport(monkeypatch, handler)
    options = args(tmp_path)
    options.boxes, options.formato, options.salida = [3], 'xlsx', tmp_path / 'report.xlsx'
    monkeypatch.setattr(smile_scraper, 'arguments', lambda: SimpleNamespace(**vars(options), fecha=DAY.isoformat(), hasta=None))
    assert smile_scraper.main() == 0
    assert options.salida.read_bytes() == raw
    assert not list(tmp_path.glob('*.part'))
    if os.name != 'nt':
        assert options.salida.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('body', [b'<html>Error</html>', b'PKtruncated', LOGIN.encode()])
def test_excel_rejects_html_corruption_and_expired_session(monkeypatch, body):
    install_transport(monkeypatch, lambda req: httpx.Response(200, content=body))
    with smile_http.SmileClient(BASE) as client, pytest.raises(smile_http.ScraperError):
        client.query(BASE, {}, '8', DAY, DAY, excel=True)


@pytest.mark.parametrize('target', ['https://other.example.test/', 'http://smile.example.test/', 'https://user:secret@smile.example.test/'])
def test_redirect_cannot_send_cookie_or_password_to_unsafe_target(monkeypatch, target):
    calls = []
    def handler(req):
        calls.append(req)
        return httpx.Response(307, headers={'Location': target, 'Set-Cookie': 'sid=synthetic'})
    install_transport(monkeypatch, handler)
    with smile_http.SmileClient(BASE) as client, pytest.raises(smile_http.ScraperError):
        client.request(BASE, {'password': 'synthetic'})
    assert len(calls) == 1


@pytest.mark.parametrize('method,action', [('get', ''), ('post', 'https://other.example.test/')])
def test_login_form_rejects_unsafe_method_or_action(monkeypatch, method, action):
    calls = []
    def handler(req):
        calls.append(req)
        return httpx.Response(200, text=LOGIN.replace('method="post"', f'method="{method}" action="{action}"'))
    install_transport(monkeypatch, handler)
    with smile_http.SmileClient(BASE) as client, pytest.raises(smile_http.ScraperError):
        client.login('synthetic', 'synthetic')
    assert len(calls) == 1


def test_login_rejection_is_not_retried(monkeypatch):
    calls = []
    def handler(req):
        calls.append(req)
        return httpx.Response(200, text=LOGIN)
    install_transport(monkeypatch, handler)
    with smile_http.SmileClient(BASE) as client, pytest.raises(smile_http.ScraperError):
        client.login('synthetic', 'synthetic')
    assert len(calls) == 2


@pytest.mark.parametrize('error', [503, httpx.ReadTimeout('synthetic')])
def test_temporary_errors_are_bounded_and_sanitized(monkeypatch, error):
    calls = []
    def handler(req):
        calls.append(req)
        if isinstance(error, Exception):
            raise error
        return httpx.Response(error, text='synthetic private response')
    install_transport(monkeypatch, handler)
    monkeypatch.setattr(smile_http.time, 'sleep', lambda seconds: None)
    with smile_http.SmileClient(BASE) as client, pytest.raises(smile_http.ScraperError) as exc:
        client.request(BASE, attempts=3)
    assert len(calls) == 3 and 'private' not in str(exc.value)


def test_response_size_is_bounded(monkeypatch):
    install_transport(monkeypatch, lambda req: httpx.Response(200, content=b'12345'))
    monkeypatch.setattr(smile_http, 'MAX_RESPONSE_BYTES', 4)
    with smile_http.SmileClient(BASE) as client, pytest.raises(smile_http.ScraperError):
        client.request(BASE)


@pytest.mark.parametrize('data', [
    agenda('9', row()), agenda('8', row(duration='01:99')), agenda('8', row(day='06/04/2030')),
    agenda('8', row() + row()), agenda('8', '<tr><td>unexpected</td></tr>'),
    agenda('8', row()).replace('<th>ESTATUS</th>', '<th>CHANGED</th>'),
    agenda('8', row()).replace('class="n_cita"', 'class="changed"'),
    '<html>Error</html>', LOGIN,
])
def test_unexpected_or_foreign_rows_cannot_become_valid_agenda(data):
    with pytest.raises(smile_http.ScraperError):
        smile_scraper.normalize_rows(smile_scraper.parse_rows(data.encode(), '8'), 3, DAY, DAY)


def test_empty_agenda_requires_correct_form_and_selected_box():
    assert smile_scraper.parse_rows(agenda(table=False).encode(), '8') == []
    with pytest.raises(smile_http.ScraperError):
        smile_scraper.parse_rows(agenda('9', table=False).encode(), '8')


def test_missing_or_reassigned_box_is_rejected_before_export(monkeypatch):
    html = agenda(table=False).replace('BOX DE ATENCIÓN 3', 'BOX TELEMATICO 3')
    install_transport(monkeypatch, lambda req: httpx.Response(200, text=html))
    with smile_http.SmileClient(BASE) as client, pytest.raises(smile_http.ScraperError):
        client.agenda({3: '8'})


def test_failed_second_box_does_not_publish_file_or_agenda(monkeypatch, tmp_path):
    calls = []
    def handler(req):
        calls.append(req)
        if len(calls) == 1:
            return httpx.Response(200, text=LOGIN)
        if len(calls) == 2:
            return httpx.Response(200, text='Inicio')
        if req.method == 'GET':
            return httpx.Response(200, text=agenda(table=False))
        values = parse_qs(req.content.decode())
        return httpx.Response(200, text=agenda('8', row()) if values['clinicafisica'] == ['8'] else LOGIN)
    install_transport(monkeypatch, handler)
    options = args(tmp_path)
    monkeypatch.setattr(smile_scraper, 'arguments', lambda: SimpleNamespace(**vars(options), fecha=DAY.isoformat(), hasta=None))
    assert smile_scraper.main() == 1
    assert not options.salida.exists()


def test_tls_bypass_and_invalid_ca_fail_before_login(monkeypatch, tmp_path):
    monkeypatch.setenv('SMILE_IGNORE_HTTPS_ERRORS', 'true')
    with pytest.raises(smile_http.ScraperError):
        smile_scraper.scrape(args(tmp_path), DAY, DAY)
    monkeypatch.delenv('SMILE_IGNORE_HTTPS_ERRORS')
    monkeypatch.setenv('SMILE_CA_FILE', str(tmp_path / 'missing.pem'))
    with pytest.raises(smile_http.ScraperError):
        smile_scraper.scrape(args(tmp_path), DAY, DAY)


def test_custom_ca_preserves_certificate_and_hostname_verification(monkeypatch, tmp_path):
    context = ssl.create_default_context()
    supplied = []
    monkeypatch.setenv('SMILE_CA_FILE', '/synthetic/ca.pem')
    monkeypatch.setattr(smile_scraper.ssl, 'create_default_context', lambda **kw: supplied.append(kw) or context)
    class Client:
        def __init__(self, base, **kwargs):
            assert kwargs['verify'] is context
            assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        def __enter__(self):
            raise smile_http.ScraperError('synthetic stop before network')
        def __exit__(self, *args):
            pass
    monkeypatch.setattr(smile_scraper, 'SmileClient', Client)
    with pytest.raises(smile_http.ScraperError):
        smile_scraper.scrape(args(tmp_path), DAY, DAY)
    assert supplied == [{'cafile': '/synthetic/ca.pem'}]


def test_bundled_excel_collection_uses_format_and_central_scope(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("USUARIO=synthetic\nPASSWORD=fixture\n", encoding="utf-8")
    monkeypatch.setenv("PSYCODE_ENV_FILE", str(env_file))
    config = SimpleNamespace(agent_state_root=str(tmp_path), box_id='box-3')
    monkeypatch.setattr('psycode_agent.smile.load_credentials', lambda config, profile: ('synthetic', 'fixture'))
    collector = SmileCollector(config)
    raw = (ROOT / 'contracts/smile-synthetic.xlsx').read_bytes()
    operation = {'collection_id': 'synthetic', 'boxes': ['box-3'], 'formats': ['smile.excel.v1']}
    def http(endpoint, **kwargs):
        if endpoint == 'agenda-collections':
            return operation
        assert kwargs['files']['archivo'][1].read() == raw
        assert json.loads(kwargs['data']['metadata'])['format_version'] == 'smile.excel.v1'
        return {**operation, 'outcome': 'valid'}
    collector._http = http
    def download(argv, **kwargs):
        assert argv[argv.index('--formato') + 1] == 'xlsx'
        Path(argv[-1]).write_bytes(raw)
    monkeypatch.setattr('psycode_agent.smile.subprocess.run', download)
    collector.collect_once(SmileProfile(1, "smile", BASE, 300, 60, 30, "smile.excel.v1", "America/Santiago"))
    assert collector.last_sync
    operation['boxes'].append('box-4')
    with pytest.raises(RuntimeError, match='SINGLE_BOX'):
        collector.collect_once(SmileProfile(1, "smile", BASE, 300, 60, 30, "smile.excel.v1", "America/Santiago"))


def test_catalogue_discovers_physical_rooms_and_real_external_ids(monkeypatch):
    html = '<form id="buscar" method="post"><select name="clinicafisica">' + ''.join(
        f'<option value="{external}">{label}</option>' for external,label in
        [('77','BOX DE ATENCIÓN 2'),('91','BOX DE ATENCIÓN 18'),('4','BOX TELEMATICO 3'),('5','ESPEJO')]) + '</select></form>'
    install_transport(monkeypatch, lambda req: httpx.Response(200,text=html))
    with smile_http.SmileClient(BASE) as client:
        rooms = client.catalogue()[2]
    assert [(r['box'],r['smile_box_id']) for r in rooms] == [('box-2','77'),('box-18','91')]


@pytest.mark.parametrize('options', [
    [('77','BOX 2'),('77','BOX 18')], [('77','BOX 2'),('91','BOX DE ATENCIÓN 2')], [('','BOX 2')], []])
def test_ambiguous_or_empty_catalogue_is_rejected(monkeypatch, options):
    html = '<form id="buscar" method="post"><select name="clinicafisica">' + ''.join(
        f'<option value="{external}">{label}</option>' for external,label in options) + '</select></form>'
    install_transport(monkeypatch, lambda req: httpx.Response(200,text=html))
    with smile_http.SmileClient(BASE) as client, pytest.raises(smile_http.ScraperError): client.catalogue()


def test_excel_header_mismatch_cannot_publish_as_another_room():
    raw = (ROOT / 'contracts/smile-synthetic.xlsx').read_bytes()
    smile_http.validate_excel_room(raw,'box-3')
    with pytest.raises(smile_http.ScraperError): smile_http.validate_excel_room(raw,'box-2')


def test_changed_selector_id_is_rejected_before_appointment_query(monkeypatch, tmp_path):
    calls=[]
    def handler(req):
        calls.append(req)
        if len(calls)==1: return httpx.Response(200,text=LOGIN)
        if len(calls)==2: return httpx.Response(200,text='Inicio')
        return httpx.Response(200,text=agenda(table=False).replace('value="8"','value="77"'))
    install_transport(monkeypatch,handler)
    mapping=tmp_path/'rooms.json';mapping.write_text(json.dumps({'box-3':'8','box-4':'9'}))
    options=args(tmp_path);options.room_map=mapping
    with pytest.raises(smile_http.ScraperError): smile_scraper.scrape(options,DAY,DAY)
    assert len(calls)==3
