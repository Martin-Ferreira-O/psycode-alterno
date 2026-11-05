"""ACK durable + borrado bloqueado/disco lleno: nunca reenviar ni aislar sesión."""
import errno
import json
from unittest.mock import patch

from test_upload_queue import UploadQueueTests
from psycode_agent.fragment_store import FragmentStore
from psycode_agent.upload_queue import UploadQueue


class AcceptedCleanupTests(UploadQueueTests):
    def test_locked_wav_is_retried_after_restart_without_network(self):
        self.client.upload_fragment.return_value = self.receipt
        with patch('psycode_agent.fragment_store.durable_unlink', side_effect=PermissionError(errno.EACCES, 'private')):
            self.assertEqual(self.queue.process_pending(), 1)
            self.assertTrue(self.wav_path.exists())
            self.assertEqual(self.leer_metadata()['status'], 'accepted')
        restarted = FragmentStore(self.root)
        queue = UploadQueue(restarted, self.client)
        with patch('psycode_agent.fragment_store.time.time', return_value=9999999999):
            self.assertEqual(queue.process_pending(), 0)
        self.client.upload_fragment.assert_called_once()
        self.assertFalse(self.wav_path.exists())
        self.assertFalse((self.folder / '.quarantined').exists())
        self.assertEqual(restarted.last_sequence(self.session_id), 0)
        self.assertEqual(self.leer_metadata()['cleanup']['state'], 'deleted')

    def test_failed_ack_persistence_keeps_pending_bytes(self):
        self.client.upload_fragment.return_value = self.receipt
        original = self.store._write_metadata
        def fail_ack(path, data):
            if data.get('status') == 'accepted':
                raise OSError(errno.ENOSPC, 'private')
            return original(path, data)
        with patch.object(self.store, '_write_metadata', side_effect=fail_ack):
            with self.assertRaises(OSError):
                self.queue.process_pending()
        self.assertTrue(self.wav_path.exists())
        self.assertEqual(self.leer_metadata()['status'], 'pending')
        self.assertEqual(len(FragmentStore(self.root).pending()), 1)

    def test_cleanup_state_write_failure_keeps_durable_receipt(self):
        self.client.upload_fragment.return_value = self.receipt
        original = self.store._write_metadata
        def fail_cleanup(path, data):
            if data.get('cleanup', {}).get('attempts', 0):
                raise OSError(errno.ENOSPC, 'private')
            return original(path, data)
        with patch.object(self.store, '_write_metadata', side_effect=fail_cleanup):
            self.assertEqual(self.queue.process_pending(), 1)
        self.assertEqual(self.leer_metadata()['status'], 'accepted')
        self.assertEqual(FragmentStore(self.root).pending(), [])
        self.client.upload_fragment.assert_called_once()

    def test_accepted_scan_failure_does_not_quarantine_or_block_other_pending(self):
        self.client.upload_fragment.return_value = self.receipt
        self.queue.process_pending()
        self.wav_path.write_bytes(self.original_bytes)
        other = dict(self.metadata, sequence=1, filename='000001.wav')
        (self.folder / '000001.wav').write_bytes(self.original_bytes)
        (self.folder / '000001.json').write_text(json.dumps(other))
        with patch('psycode_agent.fragment_store.durable_unlink', side_effect=OSError(errno.EBUSY, 'private')):
            pending = FragmentStore(self.root).pending()
        self.assertEqual([x['metadata']['sequence'] for x in pending], [1])
        self.assertFalse((self.folder / '.quarantined').exists())

    def test_read_lock_on_accepted_wav_defers_without_quarantining(self):
        self.client.upload_fragment.return_value = self.receipt
        self.queue.process_pending()
        self.wav_path.write_bytes(self.original_bytes)
        with patch.object(self.store, '_validate_receipt', side_effect=PermissionError(errno.EACCES, 'private')):
            self.assertEqual(self.store.pending(), [])
        self.assertTrue(self.wav_path.exists())
        self.assertFalse((self.folder / '.quarantined').exists())
        self.assertEqual(self.leer_metadata()['status'], 'accepted')
        self.assertEqual(self.leer_metadata()['cleanup']['state'], 'failed')
        self.client.upload_fragment.assert_called_once()

    def test_backoff_does_not_reread_accepted_wav_until_retry(self):
        self.client.upload_fragment.return_value = self.receipt
        self.queue.process_pending()
        self.wav_path.write_bytes(self.original_bytes)
        now = 1_700_000_000
        with patch('psycode_agent.fragment_store.time.time', return_value=now):
            with patch.object(self.store, '_validate_receipt', side_effect=PermissionError(errno.EACCES, 'private')) as validate:
                self.assertEqual(self.store.pending(), [])
                self.assertEqual(self.store.pending(), [])
                self.assertEqual(validate.call_count, 1)
            self.assertEqual(self.leer_metadata()['cleanup']['attempts'], 2)
            self.assertGreater(self.leer_metadata()['cleanup']['retry_at'], now + 3)
        # El segundo fallo usa 2 ** intentos: con 2 intentos la espera es 4 s.
        with patch('psycode_agent.fragment_store.time.time', return_value=now + 4):
            with patch.object(self.store, '_validate_receipt', side_effect=PermissionError(errno.EACCES, 'private')) as validate_later:
                self.assertEqual(self.store.pending(), [])
                self.assertEqual(validate_later.call_count, 1)
        self.assertEqual(self.leer_metadata()['cleanup']['attempts'], 3)
        self.assertEqual(self.leer_metadata()['status'], 'accepted')
        self.assertFalse((self.folder / '.quarantined').exists())
        self.client.upload_fragment.assert_called_once()

    def test_checksum_mismatch_on_accepted_wav_does_not_quarantine_siblings(self):
        self.client.upload_fragment.return_value = self.receipt
        self.queue.process_pending()
        self.wav_path.write_bytes(b'not-the-accepted-wav')
        other = dict(self.metadata, sequence=1, filename='000001.wav')
        (self.folder / '000001.wav').write_bytes(self.original_bytes)
        (self.folder / '000001.json').write_text(json.dumps(other))
        pending = FragmentStore(self.root).pending()
        self.assertEqual([item['metadata']['sequence'] for item in pending], [1])
        self.assertFalse((self.folder / '.quarantined').exists())
        self.assertEqual(self.leer_metadata()['status'], 'accepted')
        self.assertEqual(self.leer_metadata()['cleanup']['state'], 'failed')
        self.client.upload_fragment.assert_called_once()
