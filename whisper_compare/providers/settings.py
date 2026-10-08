"""Explicit external-processing configuration, never serialized with secrets."""
from dataclasses import dataclass, field
import json
import os

from .http import ProviderError


@dataclass(frozen=True)
class Settings:
    speechmatics_key: str = field(default="", repr=False)
    jev_key: str = field(default="", repr=False)
    openrouter_key: str = field(default="", repr=False)
    jev_provider: str = "auto"
    openrouter_jev_model: str = "typesafe/jev-1.13"
    region: str = "eu1"
    model: str = "enhanced"
    jev_model: str = "jev-1.13.0"
    external_enabled: bool = False
    timeout: float = 300.
    poll_interval: float = 2.
    redact_terms: tuple[str, ...] = field(default=(), repr=False)

    @classmethod
    def from_env(cls):
        terms = json.loads(os.environ.get("HABLA_REDACT_TERMS", "[]"))
        if not isinstance(terms, list):
            raise ProviderError("HABLA_REDACT_TERMS debe ser una lista JSON")
        return cls(
            speechmatics_key=os.environ.get("SPEECHMATICS_API_KEY", ""),
            jev_key=os.environ.get("TYPESAFE_API_KEY", ""),
            openrouter_key=os.environ.get("OPENROUTER_API_KEY", ""),
            jev_provider=os.environ.get("JEV_PROVIDER", "auto").lower(),
            openrouter_jev_model=os.environ.get("OPENROUTER_JEV_MODEL", "typesafe/jev-1.13"),
            region=os.environ.get("SPEECHMATICS_REGION", "eu1").lower(),
            model=os.environ.get("SPEECHMATICS_MODEL", "enhanced"),
            jev_model=os.environ.get("JEV_MODEL", "jev-1.13.0"),
            external_enabled=os.environ.get("HABLA_EXTERNAL_PROCESSING_ENABLED") == "1",
            timeout=float(os.environ.get("HABLA_PROVIDER_TIMEOUT", "300")),
            poll_interval=float(os.environ.get("SPEECHMATICS_POLL_INTERVAL", "2")),
            redact_terms=tuple(terms),
        )

    def validate(self, provider):
        if not self.external_enabled:
            raise ProviderError("Procesamiento externo deshabilitado; configura HABLA_EXTERNAL_PROCESSING_ENABLED=1")
        if self.region not in {"eu1", "us1", "au1"} or self.model not in {"standard", "enhanced"}:
            raise ProviderError("Región o modelo de Speechmatics inválido")
        if not 1 <= self.timeout <= 540 or not .1 <= self.poll_interval <= 30:
            raise ProviderError("Plazos de proveedor inválidos")
        if not all(isinstance(t, str) and t.strip() for t in self.redact_terms):
            raise ProviderError("HABLA_REDACT_TERMS debe contener textos no vacíos")
        if provider == "speechmatics":
            if not self.speechmatics_key:
                raise ProviderError("Falta SPEECHMATICS_API_KEY")
        else:
            if self.jev_provider not in {"auto", "typesafe", "openrouter"}:
                raise ProviderError("JEV_PROVIDER debe ser auto, typesafe u openrouter")
            if not self.analysis_key:
                if self.jev_provider == "auto":
                    raise ProviderError("Configura TYPESAFE_API_KEY u OPENROUTER_API_KEY")
                raise ProviderError("Falta OPENROUTER_API_KEY" if self.analysis_provider == "openrouter" else "Falta TYPESAFE_API_KEY")
            if not self.analysis_model.strip():
                raise ProviderError("Falta el identificador del modelo JEV")

    @property
    def analysis_provider(self):
        if self.jev_provider == "auto":
            return "typesafe" if self.jev_key or not self.openrouter_key else "openrouter"
        return self.jev_provider

    @property
    def analysis_key(self):
        return self.openrouter_key if self.analysis_provider == "openrouter" else self.jev_key

    @property
    def analysis_model(self):
        return self.openrouter_jev_model if self.analysis_provider == "openrouter" else self.jev_model

    @property
    def analysis_endpoint(self):
        return ("https://openrouter.ai/api/alpha/decisions" if self.analysis_provider == "openrouter"
                else "https://api.typesafe.ai/v1/systemone")

    def public(self):
        return {"provider": "speechmatics", "region": self.region, "model": self.model,
                "language": "es", "diarization": "speaker", "sample_rate": 16000,
                "jev_model": self.analysis_model, "jev_provider": self.analysis_provider,
                "external_processing": True,
                "timeout_seconds": self.timeout}
