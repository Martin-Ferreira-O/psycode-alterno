import json
import tempfile
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4
import pytest
from websockets.sync.server import serve
from psycode_agent.config import AgentConfig
from psycode_agent.control import WebSocketControl, ControlRejected
from psycode_agent.protocol import decode, envelope
from psycode_agent.command_journal import CommandJournal
from psycode_agent.domain import Command


def test_remote_configuration_messages_are_recognised():
    for kind in ("config_sync", "config_received", "config_ack", "config_receipt", "config_local"):
        message = envelope(kind, {})
        assert decode(json.dumps(message)) == message


def test_newer_effective_web_configuration_reconciles_conflict_after_capture(tmp_path):
    from types import SimpleNamespace
    from psycode_agent.config import configuration_journal, restore_configuration

    cfg = AgentConfig("box-3", 60, 1, agent_token="synthetic", agent_state_root=str(tmp_path))
    control = WebSocketControl(cfg)
    control._active = SimpleNamespace(usable=True, ready={"capabilities": ["agent.config.v1"]}, configuration=None)
    calls = []

    def request(kind, payload, expected):
        assert kind == "config_local"
        raise ControlRejected("CONFIG_VERSION_CONFLICT", correlated=True, configuration={
            "version": 2, "local_revision": 0, "effective_config": {"heartbeat_interval": 15}, "source": "remote",
        })

    control._request = request
    with pytest.raises(ControlRejected):
        control.configure(cfg, calls.append, capturing=True)
    assert control.configuration_pending and not calls
    configured = control.configure(cfg, calls.append)
    assert not control.configuration_pending
    assert configured.heartbeat_interval == 15
    assert restore_configuration(cfg) == configured
    with configuration_journal(cfg) as state:
        assert (state["remote_version"], state["local_revision"]) == (2, 0)


def test_failed_configuration_receipt_rolls_back_before_reporting_after_capture(tmp_path):
    from types import SimpleNamespace
    from psycode_agent.config import stage_configuration,apply_configuration,configuration_journal
    cfg=AgentConfig('box-3',60,1,agent_token='synthetic',agent_state_root=str(tmp_path))
    cid=str(uuid4());calls=[]
    stage_configuration(cfg,dict(config_id=cid,version=1,base_local_revision=0,
        desired_config={'heartbeat_interval': 15}))
    changed=apply_configuration(cfg,calls.append)
    control=WebSocketControl(changed)
    control._active=SimpleNamespace(usable=True,ready={'capabilities':['agent.config.v1']},configuration=None)
    def request(kind,payload,expected):
        if kind=='config_ack':return {'config_id':cid,'state':'fallido'}
        assert kind=='config_local'
        assert payload['effective_config']=={'heartbeat_interval':30}
        return {'version':1,'local_revision':0}
    control._request=request
    assert control.configure(changed,calls.append,capturing=True).heartbeat_interval==15
    with configuration_journal(changed) as state:assert state['phase']=='rollback'
    restored=control.configure(changed,calls.append,capturing=False)
    assert restored.heartbeat_interval==30 and calls[-1].chunk_overlap==1


def test_remote_configuration_lost_receipt_replays_without_reapplying(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from psycode_agent.config import restore_configuration
    cfg = AgentConfig('box-3', 60, 1, agent_token='synthetic.' + 'x' * 43, agent_state_root=str(tmp_path))
    message = dict(config_id=str(uuid4()), version=1, base_local_revision=0,
        desired_config={'heartbeat_interval': 15})
    applied = []
    calls = []
    def request(kind, payload, expected):
        calls.append((kind, payload))
        if kind == 'config_local': return {'version': 0, 'local_revision': 0}
        if kind == 'config_received': return {'config_id': message['config_id'], 'state': 'recibido'}
        raise TimeoutError('synthetic lost receipt')
    control = WebSocketControl(cfg)
    control._active = SimpleNamespace(usable=True, ready={'capabilities':['agent.config.v1']}, configuration=message)
    control._request = request
    with pytest.raises(TimeoutError): control.configure(cfg, applied.append)
    assert len(applied) == 1 and applied[0].heartbeat_interval == 15
    first_ack = calls[-1][1]
    restarted = WebSocketControl(cfg)
    restarted._active = SimpleNamespace(usable=True, ready={'capabilities':['agent.config.v1']}, configuration=message)
    restarted._request = Mock(return_value={'config_id':message['config_id'], 'state':'aplicado'})
    restored = restore_configuration(cfg)
    restarted.configure(restored, applied.append)
    assert len(applied) == 1
    assert restarted._request.call_args.args[1] == first_ack


def test_lost_receipt_replays_durable_ack_after_connection_replacement():
    committed=[]
    received=threading.Event()
    now=datetime.now(timezone.utc)
    command=Command(uuid4(),uuid4(),'box-3','inicio',now-timedelta(seconds=1),now+timedelta(minutes=1))
    def handler(ws):
        hello=decode(ws.recv());ws.send(json.dumps(envelope('ready',dict(box='box-3',server_time=now.isoformat(),capabilities=['audio.v2'],heartbeat_interval=30),hello['message_id'])))
        for raw in ws:
            m=decode(raw)
            if m['type']=='sync':ws.send(json.dumps(envelope('state',dict(sessions=[],commands=[]),m['message_id'])))
            elif m['type']=='command_ack':
                committed.append(m['payload'])
                if len(committed)==1:
                    received.set();ws.close();return
                ws.send(json.dumps(envelope('command_receipt',{'command_id':str(command.command_id),'session':{'session_id':str(command.session_id)}},m['message_id'])))
    with tempfile.TemporaryDirectory() as root,serve(handler,'127.0.0.1',0) as server:
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        port=server.socket.getsockname()[1]
        cfg=AgentConfig('box-3', 10,1,agent_token='synthetic',agent_state_root=root,
                        websocket_url=f'ws://127.0.0.1:{port}',http_timeout=1)
        journal=CommandJournal(root,'box-3');journal.prepare(command)
        control=WebSocketControl(cfg);control.open()
        journal.mark_executed(command,now)
        with pytest.raises((ConnectionError,TimeoutError)):
            control.acknowledge('box-3',command.command_id,occurred_at=now)
        assert received.wait(1)
        control.close()
        restarted=WebSocketControl(cfg);restarted.open()
        assert len(committed)==2 and committed[0]==committed[1]
        assert journal.get(command.command_id)['state']=='acknowledged'
        assert not list((Path(root)/'box-3/ack-outbox').glob('*.json'))
        restarted.close();server.shutdown()


def test_connection_closed_before_ready_is_retryable_and_closed(tmp_path):
    def handler(ws):
        ws.recv()
        ws.close()
    with serve(handler, '127.0.0.1', 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cfg = AgentConfig('box-3', 10, 1,
            agent_token='synthetic', agent_state_root=str(tmp_path), http_timeout=1,
            websocket_url=f'ws://127.0.0.1:{server.socket.getsockname()[1]}')
        control = WebSocketControl(cfg)
        try:
            with pytest.raises(ConnectionError, match='CONTROL_DISCONNECTED'):
                control.open()
            assert control.connection is None
        finally:
            control.close()
            server.shutdown()


@pytest.mark.parametrize('status', [401, 403, 404, 429, 500, 502, 503, 504])
def test_handshake_distinguishes_identity_rejection_from_server_outage(tmp_path, monkeypatch, status):
    from types import SimpleNamespace
    from websockets.exceptions import InvalidStatus
    async def reject(*args, **kwargs):
        raise InvalidStatus(SimpleNamespace(status_code=status, headers={
            "X-Psycode-Control-Error": "CREDENTIAL_INVALID" if status == 401 else "",
            "Retry-After": "45" if status == 429 else "",
        }))
    monkeypatch.setattr('psycode_agent.control_transport.connect', reject)
    cfg = AgentConfig('box-3', 10, 1,
                      agent_token='synthetic', agent_state_root=str(tmp_path))
    control = WebSocketControl(cfg)
    with pytest.raises(ControlRejected if status in {401, 404} else ConnectionError) as raised:
        control.open()
    if status == 429:
        assert raised.value.retry_after == 45
    assert control.connection is None


def test_successful_stop_replaces_failed_ack_durably_before_network_retry(tmp_path):
    from unittest.mock import Mock
    now = datetime.now(timezone.utc)
    command = Command(uuid4(), uuid4(), 'box-3', 'detencion', now, now)
    cfg = AgentConfig('box-3', 10, 1,
                      agent_token='synthetic', agent_state_root=str(tmp_path))
    journal = CommandJournal(tmp_path, 'box-3')
    journal.prepare(command)
    control = WebSocketControl(cfg)
    receipt = {'command_id': str(command.command_id), 'session': {'session_id': str(command.session_id)}}
    control._request = Mock(side_effect=TimeoutError)
    with pytest.raises(TimeoutError):
        control.acknowledge('box-3', command.command_id, success=False, error_code='AGENT_STOP_FAILED', occurred_at=now)
    journal.mark_executed(command, now, -1)
    control._request = Mock(side_effect=TimeoutError())
    with pytest.raises(TimeoutError):
        control.acknowledge('box-3', command.command_id, last_sequence=-1, occurred_at=now)
    pending = json.loads((control._outbox / f'{command.command_id}.json').read_text())
    assert pending['success'] is True and pending['last_sequence'] == -1
    restarted = WebSocketControl(cfg)
    restarted._request = Mock(return_value=receipt)
    restarted.replay_acknowledgements()
    assert restarted._request.call_args.args[1] == pending
    assert journal.get(command.command_id)['state'] == 'acknowledged'


def test_status_deadline_retires_socket_and_late_error_cannot_reach_replacement(tmp_path):
    connections = []
    def handler(ws):
        connections.append(ws)
        first = len(connections) == 1
        hello = decode(ws.recv())
        ready = dict(box="box-3", server_time=datetime.now(timezone.utc).isoformat(),
                     capabilities=["audio.v2"], heartbeat_interval=1)
        ws.send(json.dumps(envelope("ready", ready, hello["message_id"])))
        for raw in ws:
            request = decode(raw)
            if request["type"] == "sync":
                ws.send(json.dumps(envelope("state", {"sessions": [], "commands": []}, request["message_id"])))
            if request["type"] == "status" and not first:
                ws.send(json.dumps(envelope("error", {"code": "INVALID_MESSAGE", "recoverable": False}, uuid4())))
                ws.send(json.dumps(envelope("state", {"status_persisted": True}, request["message_id"])))
    with serve(handler, "127.0.0.1", 0) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        config = AgentConfig("box-3", 10, 1, agent_token="synthetic", http_timeout=.3,
                            agent_state_root=str(tmp_path),
                            websocket_url=f"ws://127.0.0.1:{server.socket.getsockname()[1]}")
        control = WebSocketControl(config)
        try:
            control.open()
            with pytest.raises(TimeoutError):
                control.status()
            assert control.connection is None
            control.open()
            assert control.status() == {"status_persisted": True}
            assert len(connections) == 2
        finally:
            control.close()
            server.shutdown()


def test_push_after_snapshot_survives_sync_and_permanent_ack_does_not_block_another(tmp_path):
    from psycode_agent.control import AckRejected
    from unittest.mock import Mock

    now = datetime.now(timezone.utc)
    push = dict(command_id=str(uuid4()), session_id=str(uuid4()), box="box-3", kind="detencion",
                scheduled_start=now.isoformat(), scheduled_end=now.isoformat())
    def handler(ws):
        hello = decode(ws.recv())
        ws.send(json.dumps(envelope("ready", dict(box="box-3", server_time=now.isoformat(),
            capabilities=[], heartbeat_interval=30), hello["message_id"])))
        request = decode(ws.recv())
        ws.send(json.dumps(envelope("state", {"commands": [], "sessions": []}, request["message_id"])))
        ws.send(json.dumps(envelope("command", push)))
        for _ in ws:
            pass
    with serve(handler, "127.0.0.1", 0) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        config = AgentConfig("box-3", 10, 1, agent_token="synthetic", http_timeout=1,
                            agent_state_root=str(tmp_path),
                            websocket_url=f"ws://127.0.0.1:{server.socket.getsockname()[1]}")
        control = WebSocketControl(config)
        delivered = threading.Event()
        control.on_stop = lambda command: delivered.set()
        try:
            control.open()
            assert delivered.wait(1)
            assert str(control.commands("box-3")[0].command_id) == push["command_id"]
        finally:
            control.close()
            server.shutdown()

    rejected = Command(uuid4(), uuid4(), "box-3", "inicio", now, now + timedelta(seconds=30))
    accepted = Command(uuid4(), uuid4(), "box-3", "inicio", now, now + timedelta(seconds=30))
    journal = CommandJournal(tmp_path, "box-3")
    for command in (rejected, accepted):
        journal.prepare(command)
        journal.mark_executed(command, now)
    def receipt(kind, data, expected):
        if data["command_id"] == str(rejected.command_id):
            raise ControlRejected("INVALID_TIMESTAMP", correlated=True)
        return {"command_id": data["command_id"], "session": {"session_id": data["session_id"]}}
    control._request = Mock(side_effect=receipt)
    control.replay_acknowledgements()
    assert journal.start_confirmed(accepted.session_id)
    assert not journal.start_confirmed(rejected.session_id)
    path = control._outbox / "intervention" / f"{rejected.command_id}.json"
    assert json.loads(path.read_text())["occurred_at"] == now.isoformat()
    with pytest.raises(AckRejected):
        control.acknowledge("box-3", rejected.command_id, occurred_at=now)
    assert control._request.call_count == 2


def test_closing_during_dns_cancels_open_without_waiting_for_resolver(tmp_path, monkeypatch):
    import asyncio
    import time
    entered = threading.Event()
    cancelled = threading.Event()
    async def connect(*args, **kwargs):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
    monkeypatch.setattr("psycode_agent.control_transport.connect", connect)
    control = WebSocketControl(AgentConfig("box-3", 10, 1, agent_state_root=str(tmp_path), http_timeout=10))
    control.stop_event = threading.Event()
    errors = []
    def open_control():
        try:
            control.open()
        except TimeoutError as error:
            errors.append(error)
    thread = threading.Thread(target=open_control)
    thread.start()
    assert entered.wait(1)
    before = time.monotonic()
    control.stop_event.set()
    thread.join(1)
    assert not thread.is_alive() and time.monotonic() - before < 1
    assert cancelled.wait(1)
    assert errors and control.connection is None


def test_repeated_abort_does_not_interrupt_transport_cleanup():
    import asyncio

    from psycode_agent.control_transport import ControlTransport

    transport = ControlTransport()
    started = threading.Event()

    async def pending():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            transport.abort()
            await asyncio.sleep(0)

    try:
        future = transport.submit(pending())
        assert started.wait(1)
    finally:
        transport.abort()
        transport.thread.join(1)

    assert not transport.thread.is_alive()
    assert transport.loop.is_closed()
    assert future.cancelled()
