"""Decisiones de seguridad para el supervisor independiente."""

import time
from datetime import datetime, timezone


class SupervisorPolicy:
    def __init__(
        self,
        authorized_end,
        heartbeat_timeout=5.0,
        monotonic_clock=None,
        utc_clock=None,
    ):
        if authorized_end.tzinfo is None:
            raise ValueError("La autorización requiere zona horaria")
        if heartbeat_timeout <= 0:
            raise ValueError("heartbeat_timeout debe ser positivo")

        self.monotonic_clock = monotonic_clock or time.monotonic
        self.utc_clock = utc_clock or (lambda: datetime.now(timezone.utc))
        self.authorized_end = authorized_end.astimezone(timezone.utc)
        self.heartbeat_timeout = heartbeat_timeout

        self.started_at = self.monotonic_clock()
        self.last_agent_heartbeat = self.started_at
        self.monotonic_deadline = self.started_at + max(
            0.0,
            (self.authorized_end - self.utc_clock()).total_seconds(),
        )

        self.stop_reason = None
        self.stop_state = "watching"
        self.stop_requested_at = None
        self.stop_completed_seconds = None

    def heartbeat(self):
        if self.stop_state != "watching":
            return False

        now = self.monotonic_clock()
        if now < self.last_agent_heartbeat:
            self.request_stop("MONOTONIC_CLOCK_RESET")
            return False

        self.last_agent_heartbeat = now
        return True

    def request_stop(self, reason):
        if self.stop_state != "watching":
            return False
        self.stop_reason = reason
        self.stop_requested_at = self.monotonic_clock()
        self.stop_state = "requested"
        return True

    def evaluate(self, capture_fault=None):
        if self.stop_state != "watching":
            return self.stop_reason

        now = self.monotonic_clock()
        if now < self.started_at or now < self.last_agent_heartbeat:
            self.request_stop("MONOTONIC_CLOCK_RESET")
        elif (
            now >= self.monotonic_deadline
            or self.utc_clock() >= self.authorized_end
        ):
            self.request_stop("AUTHORIZATION_ENDED")
        elif capture_fault:
            self.request_stop("CAPTURE_FAULT")
        elif now - self.last_agent_heartbeat >= self.heartbeat_timeout:
            self.request_stop("AGENT_UNRESPONSIVE")

        return self.stop_reason

    def executing(self):
        if self.stop_state not in {"requested", "failed"}:
            return False
        self.stop_state = "executing"
        return True

    def confirmed(self):
        if self.stop_state != "executing":
            return False
        self.stop_state = "confirmed"
        self.stop_completed_seconds = max(
            0.0, self.monotonic_clock() - self.stop_requested_at
        )
        return True

    def failed(self):
        if self.stop_state != "executing":
            return False
        self.stop_state = "failed"
        return True

    def snapshot(self):
        return {
            "stop_state": self.stop_state,
            "stop_reason": self.stop_reason,
            "stop_elapsed_seconds": (
                self.stop_completed_seconds if self.stop_state == "confirmed"
                else max(0.0, self.monotonic_clock() - self.stop_requested_at)
                if self.stop_requested_at is not None else None
            ),
            "authorized_end": self.authorized_end.isoformat(),
            "heartbeat_age_seconds": max(
                0.0,
                self.monotonic_clock() - self.last_agent_heartbeat,
            ),
        }
