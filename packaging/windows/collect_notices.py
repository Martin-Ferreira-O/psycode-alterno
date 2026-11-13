"""Reunir avisos de los componentes incluidos en el ejecutable Windows."""

from importlib.metadata import distribution
from pathlib import Path
import shutil
import sys
from urllib.request import urlopen

# Paquetes importados en ejecución, incluidos los datos TLS y de husos horarios.
RUNTIME_PACKAGES = (
    "anyio", "av", "certifi", "cffi", "h11", "httpcore", "httpx", "idna", "pycparser",
    "python-dotenv", "sounddevice", "typing-extensions", "tzdata", "websockets",
    "pyinstaller",  # Bootloader con excepción de distribución.
)


def collect(output):
    output.mkdir(parents=True, exist_ok=True)
    for obsolete in ("tcl-license.terms", "tk-license.terms"):
        (output / obsolete).unlink(missing_ok=True)
    manifest = [f"CPython {sys.version.split()[0]}"]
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

    manifest.extend(collect_qt(output))
    (output / "componentes.txt").write_text("\n".join(manifest) + "\n", encoding="utf-8")


def collect_qt(output):
    from PySide6.QtCore import qVersion

    qt = qVersion()
    pyside = distribution("PySide6-Essentials").version
    shiboken = distribution("shiboken6").version
    notices = output / "Qt"
    notices.mkdir(exist_ok=True)
    for license_file in ("GPL-3.0-only.txt", "LGPL-3.0-only.txt"):
        url = f"https://raw.githubusercontent.com/qt/qtbase/v{qt}/LICENSES/{license_file}"
        with urlopen(url, timeout=30) as response:
            (notices / license_file).write_bytes(response.read())
    minor = ".".join(qt.split(".")[:2])
    (notices / "FUENTES.txt").write_text(
        f"Qt {qt}, PySide6 Essentials {pyside} y Shiboken6 {shiboken} (LGPL v3).\n"
        "Las bibliotecas dinámicas se instalan por separado en _internal y admiten "
        "reemplazo por versiones compatibles.\n\n"
        f"Código fuente de Qt {qt}:\n"
        f"https://download.qt.io/official_releases/qt/{minor}/{qt}/submodules/\n\n"
        f"Código fuente de PySide6 y Shiboken6 {pyside}:\n"
        f"https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-{pyside}-src/\n\n"
        f"Avisos de terceros de Qt:\nhttps://doc.qt.io/qt-{minor}/licenses-used-in-qt.html\n",
        encoding="utf-8",
    )
    return [f"Qt {qt}", f"PySide6 Essentials {pyside}", f"Shiboken6 {shiboken}"]


if __name__ == "__main__":
    collect(Path(sys.argv[1]))
