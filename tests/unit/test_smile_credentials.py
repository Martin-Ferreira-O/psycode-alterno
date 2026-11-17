"""Aprovisionamiento sintético y límites del almacén privado de Smile."""
import json
import os
from types import SimpleNamespace

import httpx
import pytest

from psycode_agent import smile_credentials as vault
from psycode_agent.smile import scraper_environment
from psycode_agent.smile_profile import SmileProfile, fetch_profile

PROFILE = SmileProfile(2, "smile", "https://smile.example.test/index.php/", 300, 60, 30,
                       "smile.json.v1", "America/Santiago")
DATA = dict(version="1", revision=2, source=PROFILE.source, url=PROFILE.url,
            username="synthetic-vps", password="fixture-${literal}'\\password")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("PSYCODE_ENV_FILE", str(tmp_path / "agent.env"))
    config = SimpleNamespace(backend_url="https://psycode.example.test", box_id="box-3",
                             agent_token="synthetic-machine", http_timeout=15)
    def get(url, **kwargs):
        assert kwargs["headers"] == {"Authorization": "Agent " + config.agent_token}
        assert kwargs["timeout"] <= 5
        assert kwargs["follow_redirects"] is False and "verify" not in kwargs
        return httpx.Response(200, json={"success": True, "data": DATA})
    monkeypatch.setattr(vault.httpx, "get", get)
    return config


@pytest.mark.skipif(os.name == "nt", reason="Permisos POSIX; DPAPI se comprueba por separado.")
def test_remote_credentials_persist_with_scope_and_private_permissions(setup, monkeypatch):
    vault.sync_credentials(setup, PROFILE)
    path, protected = vault._location()
    assert not protected  # Este caso se ejecuta en POSIX.
    assert path.stat().st_mode & 0o777 == 0o600
    assert vault.load_credentials(setup, PROFILE) == (DATA["username"], DATA["password"])
    previous = path.stat().st_mtime_ns
    vault.sync_credentials(setup, PROFILE)
    assert path.stat().st_mtime_ns == previous
    for key, value in (("box_id", "box-4"), ("backend_url", "https://other.example.test"),
                       ("agent_token", "rotated-machine")):
        other = SimpleNamespace(**{**vars(setup), key: value})
        with pytest.raises(ValueError, match="MISSING_OR_INVALID"):
            vault.load_credentials(other, PROFILE)
    changed = SmileProfile(**{**vars(PROFILE), "url": "https://other.example.test/index.php/"})
    with pytest.raises(ValueError, match="MISSING_OR_INVALID"):
        vault.load_credentials(setup, changed)


def test_windows_store_is_dpapi_and_never_reads_legacy_plaintext(setup, monkeypatch, tmp_path):
    monkeypatch.setenv("PSYCODE_ENV_FILE", str(tmp_path / "agent.dpapi"))
    (tmp_path / ".env").write_text("USUARIO=legacy\nPASSWORD=legacy-secret\n")
    # Verifica la integración con DPAPI sin afirmar ejecución nativa de Windows.
    def crypto(data, *, encrypt):
        return b"encrypted:" + data.hex().encode() if encrypt else bytes.fromhex(data.removeprefix(b"encrypted:").decode())
    monkeypatch.setattr("psycode_agent.settings_file._dpapi", crypto)
    vault.sync_credentials(setup, PROFILE)
    path, protected = vault._location()
    assert protected and path.suffix == ".dpapi"
    assert DATA["username"].encode() not in path.read_bytes()
    assert DATA["password"].encode() not in path.read_bytes()
    monkeypatch.setattr("sys.frozen", True, raising=False)
    env = scraper_environment(PROFILE, setup)
    assert env["SMILE_USER"] == DATA["username"]
    assert env["SMILE_PASSWORD"] == DATA["password"]
    vault.clear_credentials()
    with pytest.raises(ValueError, match="MISSING_OR_INVALID"):
        scraper_environment(PROFILE, setup)


@pytest.mark.parametrize("change", [
    {"password": ""}, {"password": "x\x00y"}, {"password": "x\ny"}, {"username": " "},
    {"version": "2"}, {"revision": True}, {"revision": 1}, {"source": "other"},
    {"url": "http://smile.example.test/index.php/"}, {"extra": "synthetic"},
])
def test_invalid_or_changed_profile_never_overwrites_existing_secret(setup, monkeypatch, change):
    vault.sync_credentials(setup, PROFILE)
    path, _ = vault._location()
    before = path.read_bytes()
    monkeypatch.setattr(vault.httpx, "get", lambda *a, **kw: httpx.Response(200, json={"success": True, "data": {**DATA, **change}}))
    with pytest.raises(ValueError) as error:
        vault.sync_credentials(setup, PROFILE)
    assert DATA["password"] not in str(error.value)
    assert path.read_bytes() == before


def test_rotation_and_removal_do_not_use_stale_credentials(setup, monkeypatch):
    vault.sync_credentials(setup, PROFILE)
    monkeypatch.setattr(vault.httpx, "get", lambda *a, **kw: httpx.Response(200, json={"success": True, "data": {**DATA, "password": "rotated-fixture"}}))
    vault.sync_credentials(setup, PROFILE)
    assert vault.load_credentials(setup, PROFILE)[1] == "rotated-fixture"
    monkeypatch.setattr(vault.httpx, "get", lambda *a, **kw: httpx.Response(200, json={"success": True, "data": None}))
    with pytest.raises(ValueError, match="PROFILE_CHANGED"):
        vault.sync_credentials(setup, PROFILE)
    assert not vault._location()[0].exists()


def test_disk_failure_preserves_previous_store_and_can_retry(setup, monkeypatch):
    vault.sync_credentials(setup, PROFILE)
    path, _ = vault._location()
    before = path.read_bytes()
    monkeypatch.setattr(vault.httpx, "get", lambda *a, **kw: httpx.Response(200, json={"success": True, "data": {**DATA, "password": "rotated"}}))
    with monkeypatch.context() as blocked:
        blocked.setattr("psycode_agent.settings_file.durable_replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError):
            vault.sync_credentials(setup, PROFILE)
    assert path.read_bytes() == before
    vault.sync_credentials(setup, PROFILE)
    assert vault.load_credentials(setup, PROFILE)[1] == "rotated"


@pytest.mark.parametrize("status", [302, 401, 403, 404, 503])
def test_failed_refresh_blocks_profile_even_if_local_secret_exists(setup, monkeypatch, status):
    vault.sync_credentials(setup, PROFILE)
    def get(url, **kwargs):
        return httpx.Response(200 if url.endswith("/smile-configuration") else status,
                             request=httpx.Request("GET", url), json={"data": vars(PROFILE)})
    monkeypatch.setattr(vault.httpx, "get", get)
    with pytest.raises(ValueError, match="UNAVAILABLE"):
        fetch_profile(setup)


def test_no_assignment_removes_saved_secret_and_http_never_sends_token(setup, monkeypatch):
    vault.sync_credentials(setup, PROFILE)
    monkeypatch.setattr(vault.httpx, "get", lambda url, **kw: httpx.Response(200, request=httpx.Request("GET", url), json={"data": None}))
    assert fetch_profile(setup) is None
    assert not vault._location()[0].exists()
    setup.backend_url = "http://insecure.example.test"
    monkeypatch.setattr(vault.httpx, "get", lambda *a, **kw: pytest.fail("Se envió la credencial por HTTP"))
    with pytest.raises(ValueError, match="HTTPS_REQUIRED"):
        vault.sync_credentials(setup)
