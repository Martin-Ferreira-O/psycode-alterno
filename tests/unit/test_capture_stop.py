
import threading
import tempfile
import subprocess
import unittest
import time

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from psycode_agent.audio_chunker import capture_audio
from psycode_agent.microphone import PCM_HEADER, BLOCK_FRAMES


class FakeStdout:
    """Simula audio y luego una lectura bloqueada."""

    def __init__(self):
        self.read_count = 0
        self.terminated = threading.Event()
        self.closed = False

    def read(self, size):
        if self.read_count < 400:
            self.read_count += 1
            if self.read_count % 2:
                return PCM_HEADER.pack(time.monotonic(), BLOCK_FRAMES * 2)
            return b"\x00" * size

        self.terminated.wait(timeout=3)
        return b""

    def close(self):
        self.closed = True


class FakeProcess:
    """Simula un proceso de micrófono controlable."""

    def __init__(self):
        self.stdout = FakeStdout()
        self.returncode = None
        self.stdin = Mock()
        self.stdin.close.side_effect = self.terminate

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0
        self.stdout.terminated.set()

    def wait(self, timeout=None):
        if not self.stdout.terminated.wait(timeout=timeout or 3):
            raise subprocess.TimeoutExpired("microfono", timeout)
        return self.returncode


class CaptureStopTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # Estas pruebas inyectan PCM a máxima velocidad. La persistencia de
        # checkpoints se verifica por separado con archivos reales.
        checkpoint = patch("psycode_agent.recovery.CaptureCheckpoint", autospec=True)
        checkpoint.start()
        self.addCleanup(checkpoint.stop)
        self.config = SimpleNamespace(
            box_id="box-5",
            agent_state_root=temporary.name,

            chunk_duration=10,
            chunk_overlap=1,
        )

    def test_stop_event_detiene_microfono(self):
        stop_event = threading.Event()
        fragment_created = threading.Event()

        process = FakeProcess()
        sequences = []
        errors = []

        def fake_save_fragment(**kwargs):
            sequence = kwargs["sequence"]
            sequences.append(sequence)
            fragment_created.set()

            return {
                "sequence": sequence,
                "box": kwargs["box"],
                "session_id": str(kwargs["session_id"]),
            }

        def run_capture():
            try:
                capture_audio(
                    config=self.config,
                    seconds=60,
                    session_id=uuid4(),
                    captured_at_start=datetime.now(
                        timezone.utc
                    ),
                    stop_event=stop_event,
                )
            except Exception as exc:
                errors.append(exc)

        with (
            patch(
                "psycode_agent.audio_chunker.open_worker",
                return_value=process,
            ),
            patch(
                "psycode_agent.audio_chunker.save_fragment",
                side_effect=fake_save_fragment,
            ),
        ):
            capture_thread = threading.Thread(
                target=run_capture,
                daemon=True,
            )

            capture_thread.start()

            try:
                self.assertTrue(
                    fragment_created.wait(timeout=3),
                    "No se generó el primer fragmento",
                )
            finally:
                stop_event.set()
                capture_thread.join(timeout=5)

        self.assertFalse(
            capture_thread.is_alive(),
            "La captura no terminó",
        )

        self.assertEqual(errors, [])
        self.assertEqual(sequences, [0])
        self.assertEqual(process.returncode, 0)
        self.assertTrue(process.stdout.closed)

    def test_captura_continua_hasta_stop_event(self):
        """El modo continuo no fija duración."""

        stop_event = threading.Event()
        fragment_created = threading.Event()

        process = FakeProcess()
        sequences = []
        errors = []

        def fake_save_fragment(**kwargs):
            sequence = kwargs["sequence"]
            sequences.append(sequence)
            fragment_created.set()

            return {
                "sequence": sequence,
                "box": kwargs["box"],
                "session_id": str(kwargs["session_id"]),
            }

        def run_capture():
            try:
                capture_audio(
                    config=self.config,
                    seconds=None,
                    session_id=uuid4(),
                    captured_at_start=datetime.now(
                        timezone.utc
                    ),
                    stop_event=stop_event,
                )
            except Exception as exc:
                errors.append(exc)

        with (
            patch(
                "psycode_agent.audio_chunker.open_worker",
                return_value=process,
            ) as mocked_popen,
            patch(
                "psycode_agent.audio_chunker.save_fragment",
                side_effect=fake_save_fragment,
            ),
        ):
            capture_thread = threading.Thread(
                target=run_capture,
                daemon=True,
            )

            capture_thread.start()

            try:
                self.assertTrue(
                    fragment_created.wait(timeout=3),
                    "No se generó ningún fragmento",
                )
            finally:
                stop_event.set()
                capture_thread.join(timeout=5)

        self.assertFalse(capture_thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(sequences, [0])

        mocked_popen.assert_called_once()

        self.assertEqual(process.returncode, 0)
        self.assertTrue(process.stdout.closed)

    def test_callback_notifica_fragmento_guardado(self):
        """Notifica el fragmento después de guardarlo."""

        stop_event = threading.Event()
        fragment_created = threading.Event()

        process = FakeProcess()

        saved_sequences = []
        notifications = []
        errors = []

        def fake_save_fragment(**kwargs):
            sequence = kwargs["sequence"]
            saved_sequences.append(sequence)

            return {
                "sequence": sequence,
                "box": kwargs["box"],
                "session_id": str(kwargs["session_id"]),
            }

        def on_fragment_saved(metadata):
            notifications.append(metadata)
            fragment_created.set()

        def run_capture():
            try:
                capture_audio(
                    config=self.config,
                    seconds=None,
                    session_id=uuid4(),
                    captured_at_start=datetime.now(
                        timezone.utc
                    ),
                    stop_event=stop_event,
                    on_fragment_saved=on_fragment_saved,
                )
            except Exception as exc:
                errors.append(exc)

        with (
            patch(
                "psycode_agent.audio_chunker.open_worker",
                return_value=process,
            ),
            patch(
                "psycode_agent.audio_chunker.save_fragment",
                side_effect=fake_save_fragment,
            ),
        ):
            capture_thread = threading.Thread(
                target=run_capture,
                daemon=True,
            )

            capture_thread.start()

            try:
                self.assertTrue(
                    fragment_created.wait(timeout=3),
                    "No se recibió la notificación",
                )
            finally:
                stop_event.set()
                capture_thread.join(timeout=5)

        self.assertFalse(capture_thread.is_alive())
        self.assertEqual(errors, [])

        # El fragmento se guarda una sola vez.
        self.assertEqual(saved_sequences, [0])

        # El callback recibe sus metadatos.
        self.assertEqual(len(notifications), 1)
        self.assertEqual(
            notifications[0]["sequence"],
            0,
        )
        self.assertEqual(
            notifications[0]["box"],
            "box-5",
        )

    def test_stop_mata_microfono_si_ignora_terminate(self):
        class StubbornProcess(FakeProcess):
            def terminate(self):
                pass

            def kill(self):
                self.returncode = -9
                self.stdout.terminated.set()

        process = StubbornProcess()
        stopped = threading.Event()
        with (
            patch("psycode_agent.audio_chunker.open_worker", return_value=process),
            patch("psycode_agent.microphone.CLOSE_TIMEOUT", 0.01),
            patch("psycode_agent.audio_chunker.save_fragment", return_value={}),
        ):
            capture_audio(
                self.config, None, uuid4(), datetime.now(timezone.utc),
                stop_event=stopped,
                on_fragment_saved=lambda metadata: stopped.set(),
            )

        self.assertEqual(process.returncode, -9)
        self.assertTrue(process.stdout.closed)


if __name__ == "__main__":
    unittest.main()
