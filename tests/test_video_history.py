"""Local registry persistence and text-only reclassification; synthetic media only."""
import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

import whisper_compare.app as service
from whisper_compare.video_history import VideoHistory
from test_video_upload import backend, create, synthetic_video, wait_finished


def saved_upload(backend, seconds=31, data=None):
    client, pool, analysis, tmp_path = backend
    data = data if data is not None else synthetic_video(tmp_path / 'synthetic.mkv', seconds=seconds)
    identifier = create(client, data)
    assert client.put(f'/api/sessions/{identifier}/video', content=data,
                      headers={'content-type':'application/octet-stream'}).status_code == 202
    wait_finished(client, identifier)
    state = client.post(f'/api/sessions/{identifier}/save').json()
    assert state['history']['saved']
    return identifier, hashlib.sha256(data).hexdigest()


def test_hash_diarized_text_roles_and_no_audio_survive_session_disposal(backend):
    client, pool, analysis, tmp_path = backend
    identifier, digest = saved_upload(backend)
    listing = client.get('/api/videos').json()
    assert listing['enabled'] and len(listing['videos']) == 1
    assert listing['videos'][0]['sha256'] == digest
    assert 'results' not in listing['videos'][0]
    speaker = next(iter(client.get(f'/api/sessions/{identifier}/analysis').json()['roles']))
    assert client.put(f'/api/sessions/{identifier}/speakers/{speaker}', json={'role':'patient'}).status_code == 200
    assert client.delete(f'/api/videos/{digest}').status_code == 409
    assert client.delete(f'/api/sessions/{identifier}').status_code == 200
    record = client.get(f'/api/videos/{digest}').json()
    assert record['roles'][speaker] == 'patient'
    assert record['transcription_state'] == 'complete'
    assert [r['id'] for r in record['results']['large']] == [0, 1]
    assert record['results']['large'][0]['words'][0]['speaker'] == speaker
    assert (service.RUNTIME / 'video-history.sqlite3').stat().st_mode & 0o777 == 0o600
    assert not list(service.RUNTIME.glob('*/audio.pcm'))
    # A freshly constructed adapter reads the persisted data independently.
    assert VideoHistory(service.RUNTIME / 'video-history.sqlite3').get(digest) == record
    with sqlite3.connect(service.RUNTIME / 'video-history.sqlite3') as connection:
        payload = json.loads(connection.execute('SELECT payload FROM videos').fetchone()[0])
    assert set(payload) == {'configuration', 'results', 'roles'}
    assert client.put(f'/api/videos/{digest}/speakers/{speaker}', json={'role':'therapist'}).status_code == 200
    assert client.get(f'/api/videos/{digest}').json()['roles'][speaker] == 'therapist'
    assert client.delete(f'/api/videos/{digest}').status_code == 200
    assert client.get(f'/api/videos/{digest}').status_code == 404


def test_reclassification_uses_only_saved_text_in_order(backend):
    client, pool, analysis, tmp_path = backend
    identifier, digest = saved_upload(backend)
    count = len(pool.chunks)
    client.delete(f'/api/sessions/{identifier}')
    response = client.post(f'/api/videos/{digest}/classify')
    assert response.status_code == 201, response.text
    state = response.json()
    assert not state['audio_available'] and state['source'] == 'history'
    identifier = state['id']
    assert client.get(f'/api/sessions/{identifier}/audio.wav').status_code == 404
    assert client.post(f'/api/videos/{digest}/classify').status_code == 409
    final = wait_finished(client, identifier)
    assert final['analysis']['state'] == 'complete'
    assert len(pool.chunks) == count
    assert analysis.calls[-2:] == [(identifier,0), (identifier,1)]
    assert client.get(f'/api/sessions/{identifier}/export/json').json()['analysis']['items'][0]['text_state'] == 'evaluated'
    client.delete(f'/api/sessions/{identifier}')
    assert client.get(f'/api/videos/{digest}').json()['transcription_state'] == 'complete'


def test_failed_reprocessing_does_not_destroy_complete_record(backend):
    client, pool, analysis, tmp_path = backend
    identifier, digest = saved_upload(backend)
    previous = client.get(f'/api/videos/{digest}').json()
    client.delete(f'/api/sessions/{identifier}')
    pool.fail = True
    identifier, repeated_hash = saved_upload(backend, data=(tmp_path / "synthetic.mkv").read_bytes())
    assert repeated_hash == digest
    assert client.get(f'/api/sessions/{identifier}').json()['state'] == 'partial'
    assert client.get(f'/api/videos/{digest}').json() == previous
    assert len(client.get('/api/videos').json()['videos']) == 1


def test_registry_can_be_disabled_without_affecting_transcription(backend, monkeypatch):
    client, pool, analysis, tmp_path = backend
    monkeypatch.setenv('HABLA_VIDEO_HISTORY_ENABLED', '0')
    data = synthetic_video(tmp_path / 'synthetic.mkv', seconds=1)
    identifier = create(client, data)
    client.put(f'/api/sessions/{identifier}/video', content=data,
               headers={'content-type':'application/octet-stream'})
    state = wait_finished(client, identifier)
    assert state['state'] == 'complete' and not state['history']['saved']
    assert client.get('/api/videos').json() == {'enabled':False, 'videos':[]}
    assert not (service.RUNTIME / 'video-history.sqlite3').exists()
    assert client.get('/api/videos/' + 'a'*64).status_code == 409


def test_registry_failure_is_visible_and_retry_saves_existing_transcript(backend, monkeypatch):
    client, pool, analysis, tmp_path = backend
    original = VideoHistory.save
    def fail(*args):
        raise sqlite3.OperationalError('sensitive path must not be exposed')
    monkeypatch.setattr(VideoHistory, 'save', fail)
    data = synthetic_video(tmp_path / 'synthetic.mkv', seconds=1)
    identifier = create(client, data)
    client.put(f'/api/sessions/{identifier}/video', content=data,
               headers={'content-type':'application/octet-stream'})
    state = wait_finished(client, identifier)
    state = client.post(f'/api/sessions/{identifier}/save').json()
    assert 'SQLite' in state['errors']['history'] and 'sensitive' not in str(state)
    assert client.get(f'/api/sessions/{identifier}').json()['results']['large']
    monkeypatch.setattr(VideoHistory, 'save', original)
    state = client.post(f'/api/sessions/{identifier}/save').json()
    assert state['history']['saved'] and 'history' not in state['errors']
    assert len(pool.chunks) == 1


def test_registry_rejects_malformed_hash_and_unknown_speaker(backend):
    client, pool, analysis, tmp_path = backend
    assert client.get('/api/videos/invalid').status_code == 422
    identifier, digest = saved_upload(backend, seconds=1)
    client.delete(f'/api/sessions/{identifier}')
    assert client.put(f'/api/videos/{digest}/speakers/no-such-voice', json={'role':'patient'}).status_code == 404
    assert client.put(f'/api/videos/{digest}/speakers/batch-0-S1', json={'role':'diagnosis'}).status_code == 422


def test_parallel_registry_writes_deduplicate_hash(tmp_path):
    registry = VideoHistory(tmp_path / 'history.sqlite3')
    def save(index):
        registry.save('b'*64, 'synthetic', 10, index, 'complete', {}, {'large':[]}, {})
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(save, range(8)))
    assert len(registry.list()) == 1


def test_long_saved_transcript_backpressure_and_single_session(backend):
    client, pool, analysis, tmp_path = backend
    results = {'large':[{'id':index, 'start':index, 'end':index+1, 'text':'Muestra sintética.',
                       'inference_seconds':0, 'words':[{'start':index, 'end':index+1,
                       'text':'Muestra sintética.', 'speaker':f'batch-{index}-S1'}]}
                      for index in range(70)]}
    digest = 'c'*64
    service.video_history().save(digest, 'Synthetic text', 10, 70, 'complete', {}, results, {})
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda _: client.post(f'/api/videos/{digest}/classify'), range(2)))
    assert sorted(response.status_code for response in responses) == [201, 409]
    identifier = next(response.json()['id'] for response in responses if response.status_code == 201)
    assert wait_finished(client, identifier)['analysis']['state'] == 'complete'
    assert analysis.calls == [(identifier, index) for index in range(70)]
    assert not pool.chunks


def test_incomplete_saved_transcript_cannot_be_classified(backend):
    client, pool, analysis, tmp_path = backend
    service.video_history().save('d'*64, 'Synthetic partial', 10, 2, 'partial', {}, {'large':[]}, {})
    assert client.post('/api/videos/' + 'd'*64 + '/classify').status_code == 409
    assert not service.sessions and not analysis.calls and not pool.chunks
