import errno
import hashlib
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from psycode_agent.config import AgentConfig
from psycode_agent.events import ConnectivityJournal
from psycode_agent.storage_guard import StorageGuard
from psycode_agent.backend_client import BackendClient, FragmentUploadError


def config(root, **changes):
    return replace(AgentConfig("box-3", 10, 1,
        backend_url="http://127.0.0.1", agent_token="synthetic", agent_state_root=str(root),
        reserve_bytes=4096, min_free_bytes=1024), **changes)


def test_outage_recovers_after_restart_with_same_identity_and_no_duplicates(tmp_path):
    first = ConnectivityJournal(config(tmp_path))
    first.record("wss", False, "TIMEOUT")
    first.record("wss", False, "CONNECTION_ERROR")
    assert len(first.pending()) == 1
    restarted = ConnectivityJournal(config(tmp_path))
    restarted.record("wss", True)
    restarted.record("wss", True)
    down, up = restarted.pending()
    assert down["outage_id"] == up["outage_id"]
    assert up["cause"] == "TIMEOUT" and up["duration_ms"] >= 0


def test_event_receipt_loss_replays_identical_bytes_and_ids(tmp_path, monkeypatch):
    journal = ConnectivityJournal(config(tmp_path))
    journal.record("https", False, "CONNECTION_ERROR")
    original = journal.path.read_bytes()
    requests = []
    def post(url, **kwargs):
        requests.append(kwargs["json"])
        if len(requests) == 1:
            raise httpx.ReadTimeout("synthetic lost response")
        return httpx.Response(200, json={"success": True, "data": {
            "accepted_event_ids": [item["event_id"] for item in kwargs["json"]["events"]]}})
    monkeypatch.setattr("psycode_agent.events.httpx.post", post)
    with pytest.raises(httpx.ReadTimeout):
        journal.sync()
    assert journal.path.read_bytes() == original
    assert ConnectivityJournal(config(tmp_path)).sync() == 1
    assert requests[0] == requests[1] and journal.pending() == []


@pytest.mark.parametrize("response", [httpx.Response(404), httpx.Response(200, json={"success": True,
    "data": {"accepted_event_ids": [str(uuid4())]}})])
def test_old_server_or_bad_event_receipt_keeps_outbox(tmp_path, monkeypatch, response):
    journal = ConnectivityJournal(config(tmp_path))
    journal.record("wss", False)
    original = journal.path.read_bytes()
    monkeypatch.setattr("psycode_agent.events.httpx.post", lambda *a, **kw: response)
    assert journal.sync() == 0
    assert journal.path.read_bytes() == original


def test_physical_reserve_released_for_close_without_removing_pending(tmp_path):
    guard = StorageGuard(config(tmp_path), disk_usage=lambda p: SimpleNamespace(free=0))
    pending = tmp_path / "pending.wav"
    pending.write_bytes(b"synthetic pending")
    digest = hashlib.sha256(pending.read_bytes()).hexdigest()
    guard.prepare()
    assert guard.reserve.stat().st_size == 4096
    assert guard.reserve.read_bytes() == bytes(4096)
    assert guard.check()["must_stop"] is True
    guard.release_for_close()
    assert not guard.reserve.exists()
    assert hashlib.sha256(pending.read_bytes()).hexdigest() == digest


def test_enospc_during_reservation_keeps_audio(tmp_path, monkeypatch):
    pending = tmp_path / "pending.wav"
    pending.write_bytes(b"synthetic pending")
    monkeypatch.setattr("psycode_agent.storage_guard.open_private",
        lambda *a, **kw: (_ for _ in ()).throw(OSError(errno.ENOSPC, "synthetic disk full")))
    with pytest.raises(OSError) as error:
        StorageGuard(config(tmp_path)).prepare()
    assert error.value.errno == errno.ENOSPC
    assert pending.read_bytes() == b"synthetic pending"


def test_autonomy_accounts_for_overlap_and_pending_wav(tmp_path):
    guard = StorageGuard(config(tmp_path), disk_usage=lambda _: SimpleNamespace(free=20 * 1024**3))
    before = guard.check()
    fragments = tmp_path / "fragments"
    fragments.mkdir()
    (fragments / "synthetic.wav").write_bytes(bytes(1024 * 1024))
    after = guard.check()
    assert after["required_wav_bytes"] == 3072000000
    assert after["wav_bytes"] == 1024 * 1024
    assert after["remaining_seconds"] < before["remaining_seconds"]


def test_capture_end_receipt_is_validated_and_old_server_supported(tmp_path, monkeypatch):
    client = BackendClient(config(tmp_path))
    sid = str(uuid4())
    monkeypatch.setattr("psycode_agent.backend_client.httpx.post", lambda *a, **kw: httpx.Response(404))
    assert client.confirm_capture_ended(sid, datetime.now(timezone.utc)) is None
    monkeypatch.setattr("psycode_agent.backend_client.httpx.post", lambda *a, **kw:
        httpx.Response(200, json={"success": True, "data": {"session_id": str(uuid4()), "box": "box-3"}}))
    with pytest.raises(FragmentUploadError, match="CAPTURE_END_INVALID_RECEIPT"):
        client.confirm_capture_ended(sid, datetime.now(timezone.utc))


@pytest.mark.parametrize("field,value", [("final_sequence", 2), ("capture_end_reason", "SHUTDOWN"),
                                         ("actual_end", "2026-01-01T00:00:00+00:00")])
def test_capture_end_same_session_with_conflicting_receipt_is_rejected(tmp_path, monkeypatch, field, value):
    sid = str(uuid4())
    ended = datetime.now(timezone.utc)
    data = {"session_id": sid, "box": "box-3", "actual_end": ended.isoformat(),
            "final_sequence": 1, "capture_end_reason": "AGENT_STOPPED"}
    data[field] = value
    monkeypatch.setattr("psycode_agent.backend_client.httpx.post", lambda *a, **kw:
        httpx.Response(200, json={"success": True, "data": data}))
    with pytest.raises(FragmentUploadError, match="CAPTURE_END_INVALID_RECEIPT"):
        BackendClient(config(tmp_path)).confirm_capture_ended(sid, ended, 1, "AGENT_STOPPED")


@pytest.mark.parametrize("legacy", [False, True])
def test_capture_end_delivers_fault_and_falls_back_for_legacy_server(tmp_path, monkeypatch, legacy):
    sid = str(uuid4())
    ended = datetime.now(timezone.utc)
    sent = []
    code = "MICROPHONE_DISCONTINUITY"

    def post(_url, *, json, **kwargs):
        sent.append(json)
        if legacy and "fault_code" in json:
            return httpx.Response(400, json={"error": {"code": "VALIDATION_ERROR"}})
        data = {"session_id": sid, "box": "box-3", "actual_end": ended.isoformat(),
                "final_sequence": 1, "capture_end_reason": "RECOVERY_STOPPED"}
        if not legacy:
            data["capture_fault_code"] = code
        return httpx.Response(200, json={"success": True, "data": data})

    monkeypatch.setattr("psycode_agent.backend_client.httpx.post", post)
    receipt = BackendClient(config(tmp_path)).confirm_capture_ended(
        sid, ended, 1, "RECOVERY_STOPPED", fault_code=code)
    payload = {"occurred_at": ended.isoformat(), "last_sequence": 1, "reason_code": "RECOVERY_STOPPED"}
    assert sent == ([{**payload, "fault_code": code}, payload] if legacy else [{**payload, "fault_code": code}])
    assert receipt.get("capture_fault_code") == (None if legacy else code)


def test_local_disk_failure_is_not_logged_as_https_outage(tmp_path):
    from unittest.mock import Mock
    from psycode_agent.upload_worker import UploadWorker
    events = Mock()
    events.sync.return_value = 0
    queue = SimpleNamespace(process_pending=lambda: (_ for _ in ()).throw(
        OSError(errno.ENOSPC, "synthetic disk full")))
    worker = UploadWorker(queue, connectivity=events)
    worker._finish_requested.set()
    worker._run()
    events.record.assert_called_once_with("storage", False, cause="LOCAL_WRITE_FAILED")


def test_capture_end_transport_failure_is_logged_without_audio_pending(tmp_path):
    from unittest.mock import Mock
    from psycode_agent.upload_worker import UploadWorker
    from psycode_agent.command_journal import CommandJournal
    from psycode_agent.domain import Command
    from psycode_agent.session_state import SessionState
    from datetime import timedelta
    cfg = config(tmp_path)
    now = datetime.now(timezone.utc)
    cmd = Command(uuid4(), uuid4(), cfg.box_id, "inicio", now-timedelta(seconds=1), now+timedelta(seconds=1))
    journal = CommandJournal(tmp_path, cfg.box_id)
    journal.prepare(cmd)
    journal.mark_executed(cmd, now)
    journal.mark_acknowledged(cmd)
    SessionState(cfg).record(cmd.session_id, now, -1, "AGENT_STOPPED")
    client = SimpleNamespace(config=cfg, confirm_capture_ended=lambda *a: (_ for _ in ()).throw(
        httpx.ConnectError("synthetic HTTPS outage")))
    queue = SimpleNamespace(client=client, process_pending=lambda: 0)
    events = Mock()
    events.sync.return_value = 0
    worker = UploadWorker(queue, connectivity=events)
    worker._finish_requested.set()
    worker._run()
    events.record.assert_called_once_with("https", False, cause="CONNECTION_ERROR")
    assert SessionState(cfg).pending()
