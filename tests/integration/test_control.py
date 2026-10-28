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
        cfg=AgentConfig('box-3','127.0.0.1',4455,'test','',10,1,agent_token='synthetic',agent_state_root=root,
                        websocket_url=f'ws://127.0.0.1:{port}',http_timeout=1)
        journal=CommandJournal(root,'box-3');journal.prepare(command);journal.mark_executed(command,now)
        control=WebSocketControl(cfg);control.open()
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
        cfg = AgentConfig('box-3', '127.0.0.1', 4455, 'synthetic', '', 10, 1,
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


@pytest.mark.parametrize('status', [401, 403, 500, 502, 503, 504])
def test_handshake_distinguishes_identity_rejection_from_server_outage(tmp_path, monkeypatch, status):
    from types import SimpleNamespace
    from websockets.exceptions import InvalidStatus
    def reject(*args, **kwargs):
        raise InvalidStatus(SimpleNamespace(status_code=status))
    monkeypatch.setattr('psycode_agent.control.connect', reject)
    cfg = AgentConfig('box-3', '127.0.0.1', 4455, 'synthetic', '', 10, 1,
                      agent_token='synthetic', agent_state_root=str(tmp_path))
    control = WebSocketControl(cfg)
    with pytest.raises(ControlRejected if status in {401, 403} else ConnectionError):
        control.open()
    assert control.connection is None


def test_successful_stop_replaces_failed_ack_durably_before_network_retry(tmp_path):
    from unittest.mock import Mock
    now = datetime.now(timezone.utc)
    command = Command(uuid4(), uuid4(), 'box-3', 'detencion', now, now)
    cfg = AgentConfig('box-3', '127.0.0.1', 4455, 'synthetic', '', 10, 1,
                      agent_token='synthetic', agent_state_root=str(tmp_path))
    journal = CommandJournal(tmp_path, 'box-3')
    journal.prepare(command)
    control = WebSocketControl(cfg)
    receipt = {'command_id': str(command.command_id), 'session': {'session_id': str(command.session_id)}}
    control._request = Mock(side_effect=TimeoutError)
    with pytest.raises(TimeoutError):
        control.acknowledge('box-3', command.command_id, success=False, error_code='AGENT_STOP_FAILED', occurred_at=now)
    journal.mark_executed(command, now, -1)
    control._request = Mock(side_effect=[receipt, TimeoutError()])
    with pytest.raises(TimeoutError):
        control.acknowledge('box-3', command.command_id, last_sequence=-1, occurred_at=now)
    pending = json.loads((control._outbox / f'{command.command_id}.json').read_text())
    assert pending['success'] is True and pending['last_sequence'] == -1
    restarted = WebSocketControl(cfg)
    restarted._request = Mock(return_value=receipt)
    restarted.replay_acknowledgements()
    assert restarted._request.call_args.args[1] == pending
    assert journal.get(command.command_id)['state'] == 'acknowledged'
