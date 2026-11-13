"""TLS real en loopback y CA efímeras: sin DPAPI, VPS ni credenciales reales."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import ssl
import threading
from unittest.mock import AsyncMock

import certifi
import pytest
import trustme
from websockets.exceptions import InvalidHandshake
from websockets.sync.server import serve

from psycode_agent.config import AgentConfig
from psycode_agent.control import ControlUnavailable, WebSocketControl
from psycode_agent.protocol import decode, envelope


@pytest.fixture(autouse=True)
def isolated_ca_environment(monkeypatch):
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)


@pytest.fixture
def config(tmp_path):
    return AgentConfig("box-3", 10, 1, agent_token="synthetic",
                       agent_state_root=str(tmp_path), http_timeout=3,
                       websocket_url="wss://control.example.invalid/ws/v1/agents")


@pytest.mark.parametrize("kind,code", [
    (ssl.SSLCertVerificationError, "CONTROL_TLS_CERTIFICATE_INVALID"),
    (ssl.SSLError, "CONTROL_TLS_ERROR"),
    (ssl.SSLEOFError, "CONTROL_TLS_ERROR"),
    (ssl.SSLZeroReturnError, "CONTROL_TLS_ERROR"),
])
def test_tls_exception_crosses_transport_future_without_becoming_handshake_error(config, monkeypatch, kind, code):
    # SSLCertVerificationError también es ValueError: esta era la regresión.
    assert issubclass(ssl.SSLCertVerificationError, ValueError)
    original = kind(1, "synthetic TLS failure")
    connect = AsyncMock(side_effect=original)
    monkeypatch.setattr("psycode_agent.control_transport.connect", connect)
    control = WebSocketControl(config)
    try:
        with pytest.raises(ControlUnavailable, match="^" + code + "$") as raised:
            control.open()
        assert raised.value.__cause__ is original
        assert "synthetic TLS failure" not in str(raised.value)
        assert control.phase == "connecting"
        assert control.connection is None
        connect.assert_awaited_once()
    finally:
        control.close()


@pytest.mark.parametrize("original", [InvalidHandshake("synthetic"), ValueError("synthetic")])
def test_non_tls_handshake_errors_keep_existing_code(config, monkeypatch, original):
    monkeypatch.setattr("psycode_agent.control_transport.connect", AsyncMock(side_effect=original))
    control = WebSocketControl(config)
    try:
        with pytest.raises(ControlUnavailable, match="^CONTROL_INVALID_HANDSHAKE$"):
            control.open()
        assert control.connection is None
    finally:
        control.close()


def test_default_certifi_context_does_not_import_windows_intermediates(config, monkeypatch):
    def stale_windows_store(*args, **kwargs):
        pytest.fail("No debe importarse el almacén CA/ROOT implícito")
    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", stale_windows_store)
    control = WebSocketControl(config)
    context = control._tls_context()
    reference = ssl.create_default_context(cafile=certifi.where())
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert context.get_ca_certs(binary_form=True) == reference.get_ca_certs(binary_form=True)


@pytest.mark.parametrize("source", ["control", "environment"])
def test_custom_ca_bundle_is_trusted_without_implicit_system_import(config, tmp_path, monkeypatch, source):
    ca = trustme.CA()
    path = tmp_path / "institution-ca.pem"
    ca.cert_pem.write_to_path(path)
    if source == "control":
        config = replace(config, control_ca_file=str(path))
        monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "must-not-be-read.pem"))
        monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path / "must-not-be-read-dir"))
    else:
        monkeypatch.setenv("SSL_CERT_FILE", str(path))
    context = WebSocketControl(config)._tls_context()
    der = ssl.PEM_cert_to_DER_cert(ca.cert_pem.bytes().decode("ascii"))
    assert context.get_ca_certs(binary_form=True) == [der]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_explicit_openssl_ca_directory_is_preserved(config, tmp_path, monkeypatch):
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path))
    create = ssl.create_default_context
    calls = []
    def capture(**kwargs):
        calls.append(kwargs)
        return create(**kwargs)
    monkeypatch.setattr(ssl, "create_default_context", capture)
    context = WebSocketControl(config)._tls_context()
    assert calls == [{"cafile": certifi.where(), "capath": str(tmp_path)}]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


@pytest.mark.parametrize("source", ["control", "environment", "certifi"])
@pytest.mark.parametrize("invalid", ["missing", "malformed"])
def test_bad_ca_fails_before_network_without_fallback(config, tmp_path, monkeypatch, source, invalid):
    path = tmp_path / "invalid-ca.pem"
    if invalid == "malformed":
        path.write_text("synthetic: not a PEM certificate", encoding="ascii")
    if source == "control":
        config = replace(config, control_ca_file=str(path))
    elif source == "environment":
        monkeypatch.setenv("SSL_CERT_FILE", str(path))
    else:
        monkeypatch.setattr(certifi, "where", lambda: str(path))
    connect = AsyncMock()
    monkeypatch.setattr("psycode_agent.control_transport.connect", connect)
    control = WebSocketControl(config)
    try:
        with pytest.raises(ControlUnavailable, match="^CONTROL_CA_INVALID$") as raised:
            control.open()
        assert isinstance(raised.value.__cause__, OSError)
        assert control.connection is None
        connect.assert_not_awaited()
    finally:
        control.close()


@contextmanager
def tls_server(certificate):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    certificate.configure_cert(context)
    messages = []
    def handler(socket):
        hello = decode(socket.recv())
        messages.append(hello["type"])
        ready = dict(box="box-3", server_time=datetime.now(timezone.utc).isoformat(),
                     capabilities=[], heartbeat_interval=30)
        socket.send(json.dumps(envelope("ready", ready, hello["message_id"])))
        for raw in socket:
            request = decode(raw)
            messages.append(request["type"])
            if request["type"] == "sync":
                socket.send(json.dumps(envelope("state", {"sessions": [], "commands": []}, request["message_id"])))
    with serve(handler, "127.0.0.1", 0, ssl=context, open_timeout=3) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"wss://127.0.0.1:{server.socket.getsockname()[1]}/ws/v1/agents", messages
        finally:
            server.shutdown()
            thread.join(timeout=3)


@pytest.mark.parametrize("trust_source", ["control", "environment", "certifi"])
def test_local_wss_reaches_ready_with_verified_custom_ca(config, tmp_path, monkeypatch, trust_source):
    ca = trustme.CA()
    ca_file = tmp_path / "test-ca.pem"
    ca.cert_pem.write_to_path(ca_file)
    if trust_source == "control":
        config = replace(config, control_ca_file=str(ca_file))
    elif trust_source == "environment":
        monkeypatch.setenv("SSL_CERT_FILE", str(ca_file))
    else:
        monkeypatch.setattr(certifi, "where", lambda: str(ca_file))
        def implicit_windows_store(*args, **kwargs):
            pytest.fail("El contexto predeterminado no debe cargar CA/ROOT de Windows")
        monkeypatch.setattr(ssl.SSLContext, "load_default_certs", implicit_windows_store)
    with tls_server(ca.issue_cert("127.0.0.1")) as (url, messages):
        control = WebSocketControl(replace(config, websocket_url=url))
        try:
            assert control.open()["box"] == "box-3"
            assert control.phase == "ready"
            assert messages == ["hello", "sync"]
        finally:
            control.close()


@pytest.mark.parametrize("failure", ["expired", "hostname", "untrusted"])
def test_local_tls_rejection_happens_before_hello_and_preserves_verification_error(config, tmp_path, failure):
    ca = trustme.CA()
    ca_file = tmp_path / "test-ca.pem"
    (trustme.CA() if failure == "untrusted" else ca).cert_pem.write_to_path(ca_file)
    now = datetime.now(timezone.utc)
    options = {"not_before": now - timedelta(days=2), "not_after": now - timedelta(days=1)} if failure == "expired" else {}
    certificate = ca.issue_cert("wrong.example.invalid" if failure == "hostname" else "127.0.0.1", **options)
    with tls_server(certificate) as (url, messages):
        control = WebSocketControl(replace(config, websocket_url=url, control_ca_file=str(ca_file)))
        try:
            with pytest.raises(ControlUnavailable, match="^CONTROL_TLS_CERTIFICATE_INVALID$") as raised:
                control.open()
            original = raised.value.__cause__
            assert isinstance(original, ssl.SSLCertVerificationError)
            if failure == "expired":
                assert original.verify_code == 10
            assert control.phase == "connecting"
            assert control.connection is None
            assert messages == []
        finally:
            control.close()


def test_certifi_resource_failure_has_ca_code_before_network(config, monkeypatch):
    original = FileNotFoundError("synthetic missing packaged CA resource")
    def missing_resource():
        raise original
    monkeypatch.setattr(certifi, "where", missing_resource)
    connect = AsyncMock()
    monkeypatch.setattr("psycode_agent.control_transport.connect", connect)
    control = WebSocketControl(config)
    try:
        with pytest.raises(ControlUnavailable, match="^CONTROL_CA_INVALID$") as raised:
            control.open()
        assert raised.value.__cause__ is original
        connect.assert_not_awaited()
        assert control.connection is None
    finally:
        control.close()
