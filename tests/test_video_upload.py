"""Real video decoding with synthetic media and isolated provider doubles."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import time

import av
import numpy as np
import pytest
from fastapi.testclient import TestClient

import whisper_compare.app as service
from whisper_compare.audio import RATE
from whisper_compare.video import VideoError, pcm_packets


def synthetic_video(path, seconds=31, audio=True, audio_offset=0):
    with av.open(str(path), 'w', format='matroska') as container:
        video = container.add_stream('ffv1', rate=1)
        video.width = video.height = 16
        video.pix_fmt = 'yuv420p'
        sound = container.add_stream('pcm_s16le', rate=RATE) if audio else None
        if sound:
            sound.layout = 'mono'
        for second in range(seconds):
            frame = av.VideoFrame.from_ndarray(np.full((16, 16, 3), 80, dtype=np.uint8), format='rgb24')
            frame.pts, frame.time_base = second, Fraction(1, 1)
            for packet in video.encode(frame):
                container.mux(packet)
            if sound:
                frame = av.AudioFrame.from_ndarray(np.full((1, RATE), 1000, dtype=np.int16), format='s16', layout='mono')
                frame.sample_rate = RATE
                frame.pts, frame.time_base = (second + audio_offset) * RATE, Fraction(1, RATE)
                for packet in sound.encode(frame):
                    container.mux(packet)
        for stream in (video, sound):
            if stream:
                for packet in stream.encode(None):
                    container.mux(packet)
    return path.read_bytes()


class TranscriptionDouble:
    def __init__(self):
        self.status = {'large': {'state':'ready', 'message':'Synthetic test only'}}
        self.executors = {'large': ThreadPoolExecutor(max_workers=1)}
        self.chunks = []
        self.fail = False

    def transcribe(self, key, path, chunk):
        with path.open('rb') as source:
            source.seek(chunk.context_start * 2)
            assert len(source.read((chunk.end - chunk.context_start) * 2)) == (chunk.end - chunk.context_start) * 2
        self.chunks.append(chunk)
        if self.fail:
            raise ValueError('private decoder/provider detail must never appear')
        start, end = chunk.start / RATE, chunk.end / RATE
        return {'id':chunk.id, 'start':start, 'end':end, 'text':'Muestra sintética.',
                'words':[{'start':start + .1, 'end':start + .3, 'text':' Muestra sintética.', 'speaker':f'batch-{chunk.id}-S1'}],
                'inference_seconds':.01}

    def close(self):
        self.executors['large'].shutdown()


class AnalysisDouble:
    remote = True
    status = {'text':{'state':'ready', 'message':'Synthetic test only'}, 'diarization':{'state':'ready', 'message':'Synthetic test only'}}
    available, preparing = True, False

    def __init__(self):
        self.calls, self.resets = [], 0

    async def request(self, job, timeout=0):
        await asyncio.sleep(.005)
        result = job['result']
        self.calls.append((job['session'], result['id']))
        voice = result['words'][0]['speaker']
        item = {'id':f"{result['id']}:0", 'chunk_id':result['id'], 'start':result['start'], 'end':result['end'],
                'speaker':voice, 'attribution':'assigned', 'context_flags':[], 'candidates':[],
                'text_state':'evaluated', 'emotion':{'state':'disabled'}, 'irony':{'state':'disabled'}}
        return {'items':[item], 'speakers':[voice], 'errors':{}, 'processed_seconds':result['end'], 'inference_seconds':.005}

    async def reset(self):
        self.resets += 1

    async def close(self):
        pass


@pytest.fixture
def backend(tmp_path, monkeypatch):
    pool, analysis = TranscriptionDouble(), AnalysisDouble()
    monkeypatch.setattr(service, 'POOL', pool)
    monkeypatch.setattr(service, 'ANALYSIS', analysis)
    monkeypatch.setattr(service, 'RUNTIME', tmp_path / 'runtime')
    service.sessions.clear()
    with TestClient(service.app, base_url='http://localhost') as client:
        yield client, pool, analysis, tmp_path
    service.sessions.clear()


def create(client, data, suffix='.mkv'):
    response = client.post('/api/sessions', json={'source':'video', 'analysis_enabled':True, 'video_suffix':suffix, 'video_size':len(data)})
    assert response.status_code == 201, response.text
    return response.json()['id']


def wait_finished(client, id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        data = client.get(f'/api/sessions/{id}').json()
        if data['state'] in {'complete', 'partial'} and data['analysis']['state'] in {'complete', 'partial'}:
            return data
        time.sleep(.01)
    raise AssertionError('Video pipeline did not finish')


def test_real_decode_resampling_and_video_timeline(tmp_path):
    path = tmp_path / 'synthetic.mkv'
    synthetic_video(path, seconds=2, audio_offset=2)
    packets = list(pcm_packets(path, '.mkv', 90 * 60))
    assert all(len(packet) <= RATE * 2 and len(packet) % 2 == 0 for packet in packets)
    pcm = b''.join(packets)
    assert len(pcm) == 4 * RATE * 2
    assert pcm[:2 * RATE * 2] == b'\0\0' * (2 * RATE)
    assert np.frombuffer(pcm[2 * RATE * 2:], dtype='<i2').mean() == 1000
    with pytest.raises(VideoError, match='90 minutos'):
        list(pcm_packets(path, '.mkv', 1))


def test_mp4_aac_stereo_resampled_to_mono(tmp_path):
    path = tmp_path / 'synthetic.mp4'
    with av.open(str(path), 'w', format='mp4') as container:
        stream = container.add_stream('aac', rate=48000)
        stream.layout = 'stereo'
        for second in range(2):
            frame = av.AudioFrame.from_ndarray(np.full((2, 48000), .05, dtype=np.float32), format='fltp', layout='stereo')
            frame.sample_rate = 48000
            frame.pts, frame.time_base = second * 48000, Fraction(1, 48000)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    pcm = b''.join(pcm_packets(path, '.mp4', 90 * 60))
    assert abs(len(pcm) / (RATE * 2) - 2) < .1
    assert np.frombuffer(pcm, dtype='<i2').mean() > 1000


def test_upload_progress_results_roles_exports_and_next_video(backend):
    client, pool, analysis, tmp_path = backend
    data = synthetic_video(tmp_path / 'synthetic.mkv')
    ids = []
    for _ in range(2):
        id = create(client, data)
        ids.append(id)
        state = client.get(f'/api/sessions/{id}').json()
        assert state['state'] == 'uploading' and state['analysis']['state'] == 'waiting'
        assert client.get(f'/api/sessions/{id}/audio.wav').status_code == 409
        with client.websocket_connect(f'ws://localhost/api/sessions/{id}/live', headers={'origin':'http://localhost'}) as ws:
            assert ws.receive_json()['state'] == 'uploading'
            uploaded = client.put(f'/api/sessions/{id}/video', content=data, headers={'content-type':'application/octet-stream'})
            assert uploaded.status_code == 202
            events = []
            while len([event for event in events if event['type'] == 'result']) < 2:
                events.append(ws.receive_json())
            assert any(event['type'] == 'status' and event['video']['uploaded_bytes'] == len(data) for event in events)
        state = wait_finished(client, id)
        assert state['state'] == state['analysis']['state'] == 'complete'
        assert state['duration'] == 31
        exported = client.get(f'/api/sessions/{id}/export/json').json()
        assert [r['id'] for r in exported['results']['large']] == [0, 1]
        assert [r['start'] for r in exported['results']['large']] == [0, 30]
        assert exported['analysis']['processed_seconds'] == 31
        speaker = next(iter(exported['analysis']['roles']))
        assert client.put(f'/api/sessions/{id}/speakers/{speaker}', json={'role':'patient'}).status_code == 200
        assert client.put(f'/api/sessions/{id}/video', content=data, headers={'content-type':'application/octet-stream'}).status_code == 409
        assert not (service.RUNTIME / id / 'video.upload').exists()
        assert client.delete(f'/api/sessions/{id}').status_code == 200
        assert not (service.RUNTIME / id).exists()
    assert ids[0] != ids[1]
    assert analysis.calls == [(ids[0], 0), (ids[0], 1), (ids[1], 0), (ids[1], 1)]
    assert analysis.resets == 2


@pytest.mark.parametrize('kind', ['no_audio', 'corrupt'])
def test_invalid_video_visible_not_absence_of_signals(backend, kind):
    client, pool, analysis, tmp_path = backend
    data = synthetic_video(tmp_path / 'silent.mkv', seconds=1, audio=False) if kind == 'no_audio' else b'private invalid bytes'
    id = create(client, data)
    assert client.put(f'/api/sessions/{id}/video', content=data, headers={'content-type':'application/octet-stream'}).status_code == 202
    state = wait_finished(client, id)
    assert state['state'] == state['analysis']['state'] == 'partial'
    assert 'video' in state['errors']
    assert 'private' not in str(state) and str(tmp_path) not in str(state)
    assert not pool.chunks and not analysis.calls
    assert client.get(f'/api/sessions/{id}/export/json').json()['results']['large'] == []


@pytest.mark.parametrize('difference,status', [(-1, 422), (1, 413)])
def test_size_mismatch_never_analyzes_incomplete_upload(backend, difference, status):
    client, pool, analysis, tmp_path = backend
    id = create(client, b'abcd')
    response = client.put(f'/api/sessions/{id}/video', content=b'x' * (4 + difference), headers={'content-type':'application/octet-stream'})
    assert response.status_code == status
    state = wait_finished(client, id)
    assert state['state'] == 'partial' and not pool.chunks and not analysis.calls
    assert not (service.RUNTIME / id / 'video.upload').exists()


def test_upload_validation_origin_and_video_socket_is_read_only(backend):
    client, pool, analysis, tmp_path = backend
    assert client.post('/api/sessions', json={'source':'video', 'video_suffix':'.txt', 'video_size':10}).status_code == 422
    assert client.post('/api/sessions', json={'source':'video', 'video_suffix':'.mp4', 'video_size':0}).status_code == 422
    id = create(client, b'abcd')
    assert client.put(f'/api/sessions/{id}/video', content=b'abcd', headers={'content-type':'video/mp4'}).status_code == 415
    assert client.put(f'/api/sessions/{id}/video', content=b'abcd', headers={'origin':'https://evil.example', 'content-type':'application/octet-stream'}).status_code == 403
    from starlette.websockets import WebSocketDisconnect
    with client.websocket_connect(f'ws://localhost/api/sessions/{id}/live', headers={'origin':'http://localhost'}) as ws:
        ws.receive_json()
        ws.send_bytes(b'\0\0' * RATE)
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    assert client.get(f'/api/sessions/{id}').json()['state'] == 'uploading'
    assert client.delete(f'/api/sessions/{id}').status_code == 200


def test_disconnected_upload_removes_partial_file(backend):
    client, pool, analysis, tmp_path = backend
    from starlette.requests import ClientDisconnect
    from fastapi import HTTPException
    class InterruptedRequest:
        headers = {'content-type':'application/octet-stream'}
        async def stream(self):
            yield b'ab'
            raise ClientDisconnect()
    async def run():
        session = service.Session(True, source='video', video_suffix='.mkv', video_size=4)
        service.sessions[session.id] = session
        with pytest.raises(HTTPException) as raised:
            await service.upload_video(session.id, InterruptedRequest())
        assert raised.value.status_code == 400
        assert session.state == 'partial' and session.analysis.snapshot()['state'] == 'partial'
        assert not (session.directory / 'video.upload').exists()
        assert not pool.chunks and not analysis.calls
        await session.dispose()
        service.sessions.pop(session.id)
    asyncio.run(run())


def test_video_backpressure_keeps_every_fragment_and_cancels_cleanly(backend, monkeypatch):
    client, pool, analysis, tmp_path = backend
    def synthetic_packets(path, suffix, limit):
        for _ in range(160):
            yield b'\0\0' * RATE
    monkeypatch.setattr(service, 'pcm_packets', synthetic_packets)
    async def run():
        session = service.Session(True, source='video', video_suffix='.mkv', video_size=1)
        session.analysis.queue = asyncio.Queue(maxsize=1)
        path = session.directory / 'video.upload'
        path.write_bytes(b'x')
        session.video_task = asyncio.create_task(session.process_video(path))
        await session.video_task
        await session.queues['large'].join()
        await session.analysis.queue.join()
        assert session.state == 'complete' and not session.errors and not session.analysis.errors
        assert [result['id'] for result in session.results['large']] == list(range(11))
        assert session.analysis.processed == 160
        await session.dispose()
        session = service.Session(True, source='video', video_suffix='.mkv', video_size=1)
        path = session.directory / 'video.upload'
        path.write_bytes(b'x')
        session.video_task = asyncio.create_task(session.process_video(path))
        await asyncio.sleep(.01)
        await session.dispose()
        assert session.video_task.done()
        assert not session.directory.exists()
    asyncio.run(run())


def test_provider_failure_keeps_partial_state(backend):
    client, pool, analysis, tmp_path = backend
    pool.fail = True
    data = synthetic_video(tmp_path / 'synthetic.mkv', seconds=1)
    id = create(client, data)
    client.put(f'/api/sessions/{id}/video', content=data, headers={'content-type':'application/octet-stream'})
    state = wait_finished(client, id)
    assert state['state'] == state['analysis']['state'] == 'partial'
    assert 'large' in state['errors'] and 'private' not in str(state)
