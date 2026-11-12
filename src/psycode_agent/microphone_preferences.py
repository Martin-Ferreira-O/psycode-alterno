"""Selección de micrófono por box en la instalación de Windows."""

import sqlite3
from contextlib import closing
from pathlib import Path

from .filesystem import durable_unlink


def _database(env_file):
    return Path(env_file).with_suffix(".microphone.sqlite3")


def microphone_preference(env_file, values):
    path = _database(env_file)
    box = values.get("BOX_ID")
    if box and path.exists():
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
            saved = db.execute("SELECT name, endpoint_id FROM microphone WHERE box = ?", (box,)).fetchone()
        if saved is not None:
            return saved
    return (values.get("AUDIO_INPUT") or "").strip(), ""


def save_microphone_preference(env_file, box, name, endpoint_id):
    path = _database(env_file)
    existed = path.exists()
    try:
        with closing(sqlite3.connect(path, autocommit=False)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS microphone ("
                       "box TEXT NOT NULL PRIMARY KEY, name TEXT NOT NULL, endpoint_id TEXT NOT NULL)")
            db.execute("INSERT INTO microphone (box, name, endpoint_id) VALUES (?, ?, ?) "
                       "ON CONFLICT(box) DO UPDATE SET name = excluded.name, endpoint_id = excluded.endpoint_id",
                       (box, name, endpoint_id))
    except sqlite3.Error:
        if not existed:
            durable_unlink(path)
        raise
