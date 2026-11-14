import hashlib
import json
import ssl
from uuid import UUID

import httpx
import pytest

from psycode_agent import windows_updates


BASE = "https://psycode.example"
ROUTE = "/api/v1/internal/agent-updates/windows-x64"
TOKEN = "pc-sintetico." + "s" * 43
DATA = b"MZ instalador sintetico"
DIGEST = hashlib.sha256(DATA).hexdigest()
METADATA = {"version": "1.3.10", "size": len(DATA), "sha256": DIGEST}


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "config" / ".env"
    path.parent.mkdir()
    path.write_text(f"PSYCODE_INTERNAL_BASE_URL={BASE}\nPSYCODE_AGENT_TOKEN={TOKEN}\n")
    return path


def client_for(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_uses_linked_identity_and_compares_versions_numerically(config):
    def reply(request):
        assert str(request.url) == BASE + ROUTE
        assert request.headers["Authorization"] == f"Agent {TOKEN}"
        return httpx.Response(200, json=METADATA)

    with client_for(reply) as client:
        assert windows_updates.check_for_update(config, "1.3.9", client) == windows_updates.Update(
            "1.3.10", len(DATA), DIGEST)
        assert windows_updates.check_for_update(config, "1.3.10", client) is None
        assert windows_updates.check_for_update(config, "1.4.0", client) is None


@pytest.mark.parametrize("address", ["http://psycode.example", "https://person@psycode.example",
                                     "https://psycode.example/other", ""])
def test_rejects_invalid_origin_without_sending_credential(config, address):
    config.write_text(f"PSYCODE_INTERNAL_BASE_URL={address}\nPSYCODE_AGENT_TOKEN={TOKEN}\n")
    with client_for(lambda _: pytest.fail("request sent")) as client, pytest.raises(windows_updates.UpdateUnavailable):
        windows_updates.check_for_update(config, "1.3.0", client)


def test_unlinked_profile_does_not_use_environment_credentials(config, monkeypatch):
    config.write_text(f"PSYCODE_INTERNAL_BASE_URL={BASE}\n")
    monkeypatch.setenv("PSYCODE_AGENT_TOKEN", TOKEN)
    with client_for(lambda _: pytest.fail("request sent")) as client, pytest.raises(windows_updates.UpdateUnavailable):
        windows_updates.check_for_update(config, "1.3.0", client)


@pytest.mark.parametrize("status", [401, 403, 404])
def test_permission_or_missing_release_is_unavailable(config, status):
    with client_for(lambda _: httpx.Response(status)) as client:
        with pytest.raises(windows_updates.UpdateUnavailable):
            windows_updates.check_for_update(config, "1.3.0", client)
        with pytest.raises(windows_updates.UpdateUnavailable):
            windows_updates.download_update(config, windows_updates.Update("1.3.10", len(DATA), DIGEST), client)
    assert not list((config.parent.parent / "updates").iterdir())


@pytest.mark.parametrize("fields", [{"version": "1.3.10-rc1"}, {"size": True}, {"size": 2**30}, {"sha256": "bad"}])
def test_malformed_metadata_is_rejected(config, fields):
    with client_for(lambda _: httpx.Response(200, json={**METADATA, **fields})) as client:
        with pytest.raises(windows_updates.UpdateError, match="datos de actualización"):
            windows_updates.check_for_update(config, "1.3.0", client)


@pytest.mark.parametrize("body", [DATA, DATA[:-1], DATA + b"x", b"x" + DATA[1:]])
def test_download_checks_integrity_and_removes_partial_files(config, body):
    def reply(request):
        assert str(request.url) == BASE + ROUTE + "/1.3.10"
        assert request.headers["Authorization"] == f"Agent {TOKEN}"
        return httpx.Response(200, content=body)

    with client_for(reply) as client:
        update = windows_updates.Update("1.3.10", len(DATA), DIGEST)
        if body == DATA:
            installer = windows_updates.download_update(config, update, client)
            assert installer.suffix == ".exe"
            assert installer.read_bytes() == DATA
        else:
            with pytest.raises(windows_updates.UpdateError, match="tamaño o SHA-256"):
                windows_updates.download_update(config, update, client)
            assert not list((config.parent.parent / "updates").iterdir())


def test_redirect_never_reaches_other_origin(config):
    def redirect(request):
        assert request.url.host == "psycode.example"
        return httpx.Response(302, headers={"Location": "https://other.example/installer"})

    with client_for(redirect) as client:
        with pytest.raises(windows_updates.UpdateError, match="consultar Psycode"):
            windows_updates.check_for_update(config, "1.3.0", client)
        with pytest.raises(windows_updates.UpdateError, match="descargar"):
            windows_updates.download_update(config, windows_updates.Update("1.3.10", len(DATA), DIGEST), client)
    assert not list((config.parent.parent / "updates").iterdir())


@pytest.mark.parametrize("status", [401, 403, 404])
def test_diagnostic_records_safe_http_status_and_request_id(config, status):
    request_ids = []

    def reply(request):
        request_ids.append(request.headers[windows_updates.REQUEST_HEADER])
        return httpx.Response(status, text="private-response")

    with client_for(reply) as client, pytest.raises(windows_updates.UpdateUnavailable) as rejected:
        windows_updates.check_for_update(config, "2.1.2", client)
    assert rejected.value.code == f"HTTP_{status}"
    diagnostic = (config.parent / "update-check.json").read_text()
    assert TOKEN not in diagnostic and "private-response" not in diagnostic
    record = json.loads(diagnostic)
    assert record["request_id"] == request_ids[0]
    assert UUID(record["request_id"]).version == 4
    assert (record["code"], record["http_status"], record["version"]) == (f"HTTP_{status}", status, "2.1.2")
    assert record["request_id"] in next(windows_updates.update_diagnostic_lines(config))


@pytest.mark.parametrize("cause, code", [(ssl.SSLCertVerificationError("private-error"), "TLS_ERROR"),
    (OSError("private-error"), "NETWORK_ERROR"), (None, "TIMEOUT")])
def test_network_errors_have_distinct_codes_without_private_details(config, cause, code):
    def fail(request):
        if cause is None:
            raise httpx.ReadTimeout("private-error")
        raise httpx.ConnectError("private-error") from cause

    with client_for(fail) as client, pytest.raises(windows_updates.UpdateError) as rejected:
        windows_updates.check_for_update(config, "2.1.2", client)
    assert rejected.value.code == code
    assert "private-error" not in str(rejected.value)
    assert json.loads((config.parent / "update-check.json").read_text())["code"] == code


def test_unreadable_profile_is_distinct_from_invalid_profile(config, monkeypatch):
    def denied(_):
        raise PermissionError("private-error")

    monkeypatch.setattr(windows_updates, "read_settings", denied)
    with client_for(lambda _: pytest.fail("request sent")) as client, pytest.raises(windows_updates.UpdateUnavailable) as rejected:
        windows_updates.check_for_update(config, "2.1.2", client)
    assert rejected.value.code == "PROFILE_UNREADABLE"
    assert "request_id" not in json.loads((config.parent / "update-check.json").read_text())
