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
from psycode_agent.control import WebSocketControl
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
