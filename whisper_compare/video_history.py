"""Explicit local test registry: hashes and diarized text, never video/audio/keys."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3


class VideoHistory:
    def __init__(self, path: Path):
        self.path = path

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Each operation owns its connection and transaction, including in threads.
        connection = sqlite3.connect(self.path, timeout=10)
        self.path.chmod(0o600)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA secure_delete=ON")
        connection.execute("""CREATE TABLE IF NOT EXISTS videos (
            sha256 TEXT PRIMARY KEY, name TEXT NOT NULL, size_bytes INTEGER NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            duration REAL NOT NULL, transcription_state TEXT NOT NULL,
            payload TEXT NOT NULL)""")
        return connection

    @staticmethod
    def validate_hash(sha256):
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise ValueError("Hash de video inválido")

    def save(self, sha256, name, size, duration, state, configuration, results, roles):
        self.validate_hash(sha256)
        payload = json.dumps({"configuration": configuration, "results": results, "roles": roles},
                             ensure_ascii=False, allow_nan=False)
        now = datetime.now(timezone.utc).isoformat()
        with closing(self.connect()) as connection, connection:
            connection.execute("""INSERT INTO videos VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sha256) DO UPDATE SET name=excluded.name,
                updated_at=excluded.updated_at, duration=excluded.duration,
                transcription_state=excluded.transcription_state, payload=excluded.payload
                WHERE excluded.transcription_state='complete' OR videos.transcription_state!='complete'""",
                (sha256, name, size, now, now, duration, state, payload))

    def list(self):
        if not self.path.exists():
            return []
        with closing(self.connect()) as connection:
            return [dict(row) for row in connection.execute(
                "SELECT sha256, name, size_bytes, created_at, updated_at, duration, transcription_state FROM videos ORDER BY updated_at DESC")]

    def get(self, sha256):
        self.validate_hash(sha256)
        if not self.path.exists():
            return None
        with closing(self.connect()) as connection:
            row = connection.execute("SELECT * FROM videos WHERE sha256=?", (sha256,)).fetchone()
        if row is None:
            return None
        record = dict(row)
        record.update(json.loads(record.pop("payload")))
        return record

    def assign_role(self, sha256, speaker, role):
        self.validate_hash(sha256)
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT payload FROM videos WHERE sha256=?", (sha256,)).fetchone()
            if row is None:
                return False
            payload = json.loads(row["payload"])
            if speaker not in payload["roles"]:
                return False
            payload["roles"][speaker] = role
            connection.execute("UPDATE videos SET payload=?, updated_at=? WHERE sha256=?",
                (json.dumps(payload, ensure_ascii=False, allow_nan=False), datetime.now(timezone.utc).isoformat(), sha256))
            return True

    def delete(self, sha256):
        self.validate_hash(sha256)
        if not self.path.exists():
            return False
        with closing(self.connect()) as connection, connection:
            return connection.execute("DELETE FROM videos WHERE sha256=?", (sha256,)).rowcount > 0
