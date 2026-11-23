
import hashlib
import json
import tempfile
import unittest
import wave

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from psycode_agent.audio_chunker import save_fragment
from psycode_agent.backend_client import FragmentUploadError
from psycode_agent.fragment_store import FragmentStore, FragmentStoreError
from psycode_agent.upload_queue import UploadQueue


class UploadQueueTests(unittest.TestCase):
    """Pruebas de integración local de la cola de envío."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        self.root = Path(self.temp_dir.name) / "fragments"
        self.session_id = "11111111-1111-4111-8111-111111111111"

        self.folder = self.root / self.session_id
        self.folder.mkdir(parents=True)

        self.wav_path = self.folder / "000000.wav"
        self.metadata_path = self.folder / "000000.json"

        # WAV sintético de 1 segundo, sin audio clínico.
        with wave.open(str(self.wav_path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b"\x00\x00" * 16000)

        self.original_bytes = self.wav_path.read_bytes()
        self.checksum = hashlib.sha256(
            self.original_bytes
        ).hexdigest()

        self.metadata = {
            "box": "box-5",
            "session_id": self.session_id,
            "sequence": 0,
            "filename": "000000.wav",
            "checksum_sha256": self.checksum,
            "captured_at": "2026-10-24T15:00:10Z",
            "duration_seconds": 1.0,
            "temporal": dict(session_start_sample=0, session_end_sample=16000, new_audio_start_sample=0,
                 sample_rate=16000, chunk_samples=160000, overlap_samples=16000),
            "status": "pending",
            "attempts": 0,
        }

        self.metadata_path.write_text(
            json.dumps(self.metadata),
            encoding="utf-8",
        )

        self.store = FragmentStore(self.root)

        # Simulación del backend: no realiza solicitudes HTTP.
        self.client = Mock()
        self.client.config.box_id = "box-5"

        self.receipt = {
            "job_id": "22222222-2222-4222-8222-222222222222",
            "session_id": self.session_id,
            "box": "box-5",
            "secuencia": 0,
            "formato": "wav",
            "checksum": self.checksum,
            "size_bytes": len(self.original_bytes),
            "estado": "aceptado",
        }

        self.queue = UploadQueue(self.store, self.client)

    def leer_metadata(self):
        return json.loads(
            self.metadata_path.read_text(encoding="utf-8")
        )

    def test_envio_exitoso_elimina_wav(self):
        """La confirmación válida permite eliminar el WAV."""
        self.client.upload_fragment.return_value = self.receipt

        uploaded = self.queue.process_pending()

        self.assertEqual(uploaded, 1)
        self.client.upload_fragment.assert_called_once_with(
            file_path=self.wav_path,
            session_id=self.session_id,
            sequence=0,
            captured_at="2026-10-24T15:00:10Z",
            checksum=self.checksum,
            temporal=self.metadata["temporal"],
        )

        self.assertFalse(self.wav_path.exists())
        self.assertTrue(self.metadata_path.exists())

        metadata = self.leer_metadata()
        self.assertEqual(metadata["status"], "accepted")
        self.assertEqual(metadata["attempts"], 1)
        self.assertEqual(self.store.pending(), [])

    def test_error_backend_conserva_wav(self):
        """Un fallo de envío conserva el archivo pendiente."""
        self.client.upload_fragment.side_effect = (
            FragmentUploadError("Error HTTP simulado")
        )

        self.assertEqual(self.queue.process_pending(), 0)
        self.assertTrue(self.queue.transient_failure)

        self.assertTrue(self.wav_path.exists())
        self.assertEqual(
            self.wav_path.read_bytes(),
            self.original_bytes,
        )

        metadata = self.leer_metadata()
        self.assertEqual(metadata["status"], "pending")
        self.assertEqual(metadata["attempts"], 1)

        # Simular un reinicio: crear un almacén nuevo.
        recovered_store = FragmentStore(self.root)

        pendientes = recovered_store.pending()
        self.assertEqual(len(pendientes), 1)
        self.assertEqual(
            pendientes[0]["metadata"]["sequence"],
            0,
        )

    def test_audio_v2_espera_el_fin_sin_bloquear_otras_sesiones(self):
        captured_at = datetime.fromisoformat(self.metadata["captured_at"])
        temporal = self.metadata["temporal"]
        other_session = "33333333-3333-4333-8333-333333333333"
        save_fragment(self.root / other_session, "box-5", other_session, 0,
                      b"\0\0" * 16000, captured_at - timedelta(seconds=5), temporal)
        self.client.upload_fragment.side_effect = [
            dict(self.receipt, session_id=other_session), self.receipt,
        ]

        with patch("psycode_agent.upload_queue.datetime", wraps=datetime) as clock:
            clock.now.return_value = captured_at + timedelta(milliseconds=950)
            self.assertEqual(self.queue.process_pending(), 1)
            self.assertEqual(self.client.upload_fragment.call_args.kwargs["session_id"], other_session)
            self.assertEqual(self.leer_metadata(), self.metadata)
            self.assertEqual(self.wav_path.read_bytes(), self.original_bytes)
            self.assertFalse(self.queue.transient_failure)

            clock.now.return_value = captured_at + timedelta(milliseconds=1200)
            self.assertEqual(self.queue.process_pending(), 1)
            self.client.upload_fragment.assert_called_with(
                file_path=self.wav_path, session_id=self.session_id, sequence=0,
                captured_at=self.metadata["captured_at"], checksum=self.checksum,
                temporal=temporal,
            )
        self.assertEqual(self.leer_metadata()["attempts"], 1)
        self.assertFalse(self.wav_path.exists())

    def test_fragmento_antiguo_sin_intervalo_se_conserva_para_intervencion(self):
        del self.metadata["temporal"]
        self.store._write_metadata(self.metadata_path, self.metadata)

        self.assertEqual(self.queue.process_pending(), 0)
        self.client.upload_fragment.assert_not_called()
        self.assertEqual(self.queue.intervention_sessions, {self.session_id})
        self.assertEqual(self.leer_metadata()["operational_status"], "intervention")
        self.assertEqual(self.wav_path.read_bytes(), self.original_bytes)

    def test_rechaza_fragmento_de_otro_box(self):
        """Un agente no debe enviar fragmentos de otro box."""
        self.metadata["box"] = "box-3"

        self.metadata_path.write_text(
            json.dumps(self.metadata),
            encoding="utf-8",
        )

        with self.assertRaises(FragmentStoreError):
            self.queue.process_pending()

        self.client.upload_fragment.assert_not_called()
        self.assertTrue(self.wav_path.exists())

        metadata = self.leer_metadata()
        self.assertEqual(metadata["attempts"], 0)


if __name__ == "__main__":
    unittest.main()
