
import hashlib
import io
import re
import time
from pathlib import Path
from datetime import datetime
from uuid import UUID

import httpx

from .config import AgentConfig
from .pairing import _validate_server


class FragmentUploadError(Exception):
    """Error al enviar o confirmar un fragmento."""
    def __init__(self, message, *, retryable=True):
        super().__init__(message)
        self.retryable = retryable


class BackendClient:
    ENDPOINT = "/api/v1/internal/fragments"
    AUDIO_TEST_ENDPOINT = "/api/v1/internal/audio-tests"

    def __init__(self, config: AgentConfig):
        if not config.backend_url:
            raise ValueError("Backend no configurado")

        if not config.agent_token:
            raise ValueError("Token del agente no configurado")

        self.config = config
        self.url = config.backend_url.rstrip("/") + self.ENDPOINT

    def session_fragment_counts(self, session_id):
        """Devuelve los fragmentos aceptados y con análisis completado, si están disponibles."""
        try:
            session_id = str(UUID(str(session_id)))
            base_url = self.config.backend_url.rstrip("/")
            _validate_server(base_url)
            response = httpx.get(
                f"{base_url}/api/v1/internal/sessions/{session_id}",
                headers={"Authorization": f"Agent {self.config.agent_token}"},
                timeout=min(self.config.http_timeout, 5), follow_redirects=False,
            )
            response.raise_for_status()
            payload = response.json()
            data = payload["data"]
            sent = data["next_sequence"]
            analyzed = data["job_counts"]["completado"]
            if (payload.get("success") is True and data["session_id"] == session_id
                    and data["box"] == self.config.box_id and type(sent) is int
                    and type(analyzed) is int and 0 <= analyzed <= sent):
                return sent, analyzed
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError):
            pass
        return None

    def confirm_capture_ended(self, session_id, occurred_at, last_sequence=None, reason_code="", *, fault_code=None):
        session_id = str(UUID(str(session_id)))
        stamp = occurred_at.isoformat() if hasattr(occurred_at, "isoformat") else occurred_at
        url = self.config.backend_url.rstrip("/") + "/api/v1/internal/sessions/" + session_id + "/capture-ended"
        options = {"headers": {"Authorization": "Agent " + self.config.agent_token},
                   "timeout": self.config.http_timeout}
        payload = {"occurred_at": stamp, "last_sequence": last_sequence, "reason_code": reason_code}
        if fault_code is not None:
            payload["fault_code"] = fault_code
        response = httpx.post(url, **options, json=payload)
        if fault_code is not None and response.status_code == 400:
            try:
                legacy = response.json()["error"]["code"] == "VALIDATION_ERROR"
            except (ValueError, TypeError, KeyError):
                legacy = False
            if legacy:
                # El servidor anterior rechaza el campo adicional antes de guardar.
                payload = {key: value for key, value in payload.items() if key != "fault_code"}
                response = httpx.post(url, **options, json=payload)
        if response.status_code in (404, 405):
            return None
        if response.status_code not in (200, 201):
            raise FragmentUploadError("CAPTURE_END_UNCONFIRMED", retryable=response.status_code >= 500)
        try:
            result = response.json()
            receipt = result["data"]
            if (result.get("success") is not True or receipt["session_id"] != session_id
                    or receipt["box"] != self.config.box_id
                    or datetime.fromisoformat(receipt["actual_end"].replace("Z", "+00:00")) != datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                    or receipt["capture_end_reason"] != reason_code
                    or ("fault_code" in payload and receipt.get("capture_fault_code") != fault_code)
                    or (last_sequence is not None and receipt["final_sequence"] != last_sequence)):
                raise ValueError()
        except (ValueError, TypeError, KeyError):
            raise FragmentUploadError("CAPTURE_END_INVALID_RECEIPT") from None
        return receipt

    def upload_fragment(
        self,
        file_path: str | Path,
        session_id: str,
        sequence: int,
        captured_at: str,
        checksum: str,
        temporal: dict | None = None,
    ) -> dict:
        path = Path(file_path)

        if not path.is_file():
            raise FragmentUploadError("El fragmento no existe")

        size_bytes = path.stat().st_size

        if size_bytes == 0:
            raise FragmentUploadError("El fragmento está vacío")

        try:
            session_id = str(UUID(session_id))
        except (ValueError, AttributeError, TypeError) as exc:
            raise FragmentUploadError("session_id inválido") from exc

        if type(sequence) is not int or not 0 <= sequence <= 9223372036854775806:
            raise FragmentUploadError("Secuencia inválida")

        if not re.fullmatch(r"[0-9a-f]{64}", checksum):
            raise FragmentUploadError("Checksum inválido")

        if not captured_at:
            raise FragmentUploadError("captured_at es obligatorio")

        # Verificar los bytes antes de enviar.
        sha256 = hashlib.sha256()

        with path.open("rb") as audio:
            for block in iter(lambda: audio.read(1024 * 1024), b""):
                sha256.update(block)

        if sha256.hexdigest() != checksum:
            raise FragmentUploadError(
                "El checksum no corresponde al archivo"
            )

        url = self.url
        if temporal is not None:
            if not self.config.audio_v2:
                raise FragmentUploadError("AUDIO_V2_NOT_NEGOTIATED")
            url = self.config.backend_url.rstrip("/") + "/api/v2/internal/fragments"

        return self._send_fragment(
            url, httpx.post, path.name, lambda: path.open("rb"), size_bytes,
            session_id, sequence, captured_at, checksum, temporal,
        )

    def upload_test_fragment(self, client, wav_bytes, test_id: UUID, sequence, captured_at, temporal):
        session_id = str(test_id)
        url = f"{self.config.backend_url.rstrip('/')}{self.AUDIO_TEST_ENDPOINT}/{session_id}/fragments"
        return self._send_fragment(
            url, client.post, f"{sequence:06d}.wav", lambda: io.BytesIO(wav_bytes), len(wav_bytes),
            session_id, sequence, captured_at, hashlib.sha256(wav_bytes).hexdigest(), temporal,
        )

    def _send_fragment(self, url, post, filename, open_audio, size_bytes, session_id, sequence, captured_at,
                       checksum, temporal):
        headers = {
            "Authorization": f"Agent {self.config.agent_token}"
        }

        data = {
            "box": self.config.box_id,
            "session_id": session_id,
            "secuencia": str(sequence),
            "formato": "wav",
            "checksum": checksum,
            "captured_at": captured_at,
        }

        if temporal is not None:
            data.update({k: str(v) for k, v in temporal.items()})

        last_error = None

        for attempt in range(1, self.config.max_retries + 1):
            try:
                # Se abre nuevamente el MISMO WAV en cada intento.
                with open_audio() as audio:
                    response = post(
                        url,
                        headers=headers,
                        data=data,
                        files={
                            "archivo": (
                                filename,
                                audio,
                                "audio/wav",
                            )
                        },
                        timeout=self.config.http_timeout,
                    )


                if response.status_code in (200, 201):
                    try:
                        payload = response.json()
                    except ValueError:
                        payload = None

                    receipt = (
                        payload.get("data")
                        if isinstance(payload, dict)
                        else None
                    )

                    if (
                        isinstance(receipt, dict)
                        and payload.get("success") is True
                        and receipt.get("estado") == "aceptado"
                        and receipt.get("box") == self.config.box_id
                        and receipt.get("session_id") == session_id
                        and receipt.get("secuencia") == sequence
                        and receipt.get("formato") == "wav"
                        and receipt.get("checksum") == checksum
                        and receipt.get("size_bytes") == size_bytes
                    ):
                        return receipt

                    last_error = "Confirmación inválida o incompleta"

                    if attempt < self.config.max_retries:
                        delay = self.config.retry_backoff * (
                            2 ** (attempt - 1)
                        )
                        time.sleep(delay)
                        continue

                    break


                if response.status_code < 500 and response.status_code != 429:
                    error_code = "UNKNOWN"

                    try:
                        error_code = response.json().get(
                            "error", {}
                        ).get("code", "UNKNOWN")
                    except (ValueError, AttributeError):
                        pass

                    if not isinstance(error_code, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", error_code):
                        error_code = "UNKNOWN"
                    raise FragmentUploadError(
                        f"Backend rechazó fragmento: "
                        f"HTTP {response.status_code}, {error_code}", retryable=False
                    )

                last_error = f"HTTP {response.status_code}"

            except httpx.RequestError:
                last_error = "Error de conexión o timeout"

            if attempt < self.config.max_retries:
                delay = self.config.retry_backoff * (
                    2 ** (attempt - 1)
                )
                time.sleep(delay)

        raise FragmentUploadError(
            f"No se confirmó la recepción tras "
            f"{self.config.max_retries} intentos: {last_error}"
        )
