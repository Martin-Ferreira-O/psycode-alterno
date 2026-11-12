"""Reunir avisos de los componentes incluidos en el ejecutable Windows."""

from importlib.metadata import distribution
from pathlib import Path
import shutil
import sys

# Paquetes importados en ejecución, incluidos los datos TLS y de husos horarios.
RUNTIME_PACKAGES = (
    "anyio", "av", "certifi", "cffi", "h11", "httpcore", "httpx", "idna", "pycparser",
    "python-dotenv", "sounddevice", "typing-extensions", "tzdata", "websockets",
    "pyinstaller",  # Bootloader con excepción de distribución.
)


def collect(output, tcl_tk_notices=None):
    output.mkdir(parents=True, exist_ok=True)
    manifest = [f"CPython {sys.version.split()[0]}", "Tcl/Tk"]
    for name in RUNTIME_PACKAGES:
        package = distribution(name)
        manifest.append(f"{name} {package.version}")
        notices = [
            file for file in package.files or ()
            if ".dist-info" in str(file) and (
                "licenses" in file.parts or file.name.upper().startswith(("LICENSE", "COPYING", "NOTICE"))
            )
        ]
        if not notices:
            raise SystemExit(f"No se encontro el aviso de licencia de {name}.")
        for notice in notices:
            relative = Path(*notice.parts[1:])
            destination = output / name / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(package.locate_file(notice), destination)

    python_home = Path(sys.base_prefix)
    python_license = next((python_home / name for name in ("LICENSE.txt", "LICENSE")
                           if (python_home / name).is_file()), None)
    if python_license is None:
        raise SystemExit("Usa una distribucion de CPython que incluya su archivo LICENSE.")
    shutil.copyfile(python_license, output / "CPython.txt")

    for library in ("tcl", "tk"):
        if tcl_tk_notices:
            source = tcl_tk_notices / f"{library}-license.terms"
        else:
            source = next((python_home / "tcl").glob(f"{library}[0-9]*/license.terms"), None)
        if not source or not source.is_file():
            raise SystemExit("Indica -TclTkNotices con tcl-license.terms y tk-license.terms del runtime instalado.")
        shutil.copyfile(source, output / f"{library}-license.terms")
    (output / "componentes.txt").write_text("\n".join(manifest) + "\n", encoding="utf-8")


if __name__ == "__main__":
    collect(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else None)
