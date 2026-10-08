"""Dedicated JEV process using the existing bounded NDJSON bridge."""
import json
import sys

from .providers.jev import JevAnalizador
from .providers.settings import Settings
from .ports import AnalizadorDeSenales


def main():
    models: AnalizadorDeSenales = JevAnalizador(Settings.from_env())
    for line in sys.stdin:
        try:
            command = json.loads(line)
            if command["op"] == "prepare":
                result = models.prepare(command["key"])
            elif command["op"] == "analyze":
                result = models.analyze(command)
            elif command["op"] == "reset":
                result = models.reset()
            else:
                raise ValueError
            response = {"ok": True, "result": result}
        except Exception as exc:
            # Never emit exceptions containing request text, headers or bodies.
            response = {"ok": False, "error": type(exc).__name__}
        sys.stdout.write(json.dumps(response, ensure_ascii=False, allow_nan=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
