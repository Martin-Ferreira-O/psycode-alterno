import argparse
import json
from pathlib import Path
from .contract import normalize, compare


def main():
    parser = argparse.ArgumentParser(description="Normalizar y comparar exportaciones de videos")
    commands = parser.add_subparsers(dest="command", required=True)
    normal = commands.add_parser("normalize")
    normal.add_argument("input", type=Path)
    normal.add_argument("--output", type=Path, required=True)
    comparison = commands.add_parser("compare")
    comparison.add_argument("inputs", type=Path, nargs="+")
    comparison.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = normalize(json.loads(args.input.read_text())) if args.command == "normalize" else compare([json.loads(p.read_text()) for p in args.inputs])
        args.output.parent.mkdir(parents=True, exist_ok=True)
        if args.output.exists():
            raise ValueError("El destino ya existe; elige otro nombre")
        with args.output.open("x", encoding="utf-8") as target:
            target.write(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
        args.output.chmod(0o600)
    except (ValueError, KeyError, TypeError, OSError):
        parser.exit(1, "No se pudo generar el resultado. Revisa el contrato, los estados y las rutas; el destino debe ser nuevo.\n")
    print("Resultado generado.")


if __name__ == "__main__":
    main()
