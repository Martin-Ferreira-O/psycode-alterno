"""Punto de entrada del ejecutable Windows y sus subprocesos internos."""

import argparse
import ctypes
import os
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path


MAINTENANCE_ACTIONS = {"maintenance-stop-idle", "maintenance-stop", "maintenance-resume", "maintenance-remove"}
ELEVATED_ASSISTANT = "--elevated-assistant"


def operating_account_sid():
    from psycode_agent.windows_install import _powershell

    return _powershell("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")


def open_assistant(arguments):
    from ctypes import wintypes

    shell = ctypes.windll.shell32
    if not shell.IsUserAnAdmin():
        if arguments:
            return 1
        # Pedir UAC antes de crear la ventana o cargar el perfil local.
        execute = shell.ShellExecuteW
        execute.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                            wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int)
        execute.restype = ctypes.c_ssize_t
        parameters = subprocess.list2cmdline([ELEVATED_ASSISTANT, operating_account_sid()])
        result = execute(None, "runas", sys.executable, parameters, str(Path(sys.executable).parent), 1)
        return 0 if result > 32 else 1
    if arguments and arguments != [ELEVATED_ASSISTANT, operating_account_sid()]:
        ctypes.windll.user32.MessageBoxW(
            None, "Autoriza Psycode Agent con la misma cuenta de Windows desde la que lo abriste.",
            "Psycode Agent", 0x10,
        )
        return 1

    from psycode_agent.windows_assistant import launch
    from psycode_agent.windows_install import installed_config

    launch(installed_config())
    return 0


def run_maintenance(env_file, action):
    from psycode_agent.filesystem import durable_unlink
    from psycode_agent.process_supervision import record_background_failure
    from psycode_agent.windows_install import maintenance, stop_for_update

    try:
        if action == "maintenance-stop-idle":
            result = 0 if stop_for_update(env_file) else 2
        else:
            maintenance(env_file, action)
            result = 0
    except Exception as exc:
        try:
            record_background_failure(env_file, action, exc)
        except OSError:
            pass
        raise
    try:
        durable_unlink(env_file.with_name(f"{action}-failure.json"))
    except OSError:
        pass
    return result


def main():
    arguments = sys.argv[1:]
    if arguments[:2] == ["-m", "psycode_agent.microphone"]:
        from psycode_agent.microphone import main as microphone_main

        sys.argv = [arguments[1], *arguments[2:]]
        return microphone_main()
    if sys.stdin is None:
        sys.stdin = open(os.devnull, "r")
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")

    # Restaurar la búsqueda de DLL de Windows para PowerShell.
    if not ctypes.windll.kernel32.SetDllDirectoryW(None):
        raise ctypes.WinError()
    if not arguments or arguments[0] == ELEVATED_ASSISTANT:
        return open_assistant(arguments)
    if arguments[0] in {"run", "supervise"} and not ctypes.windll.shell32.IsUserAnAdmin():
        return 1

    from psycode_agent.__main__ import main as cli_main
    from psycode_agent.settings_file import protected_config, read_settings
    from psycode_agent.smile_scraper import main as smile_main
    from psycode_agent.windows_install import installed_config, stage_profile

    if arguments == ["maintenance-close-assistant"]:
        from psycode_agent.windows_install import request_assistant_exit

        return 0 if request_assistant_exit() else 2
    elif arguments == ["self-check-ui"]:
        check_ui()
    elif arguments == ["self-check"]:
        from zoneinfo import ZoneInfo
        from importlib.util import find_spec

        from psycode_agent.audio_test import SCENARIOS, load_demo_audio
        from psycode_agent.microphone import microphone_status

        assert find_spec("_psycode_update_token") is None, "Se empaquetó el módulo de credenciales antiguo."
        version("psycode-agent")
        ZoneInfo("America/Santiago")
        for scenario in SCENARIOS:
            assert load_demo_audio(scenario)
        assert microphone_status()["state"] != "MICROPHONE_UNAVAILABLE"
    elif arguments[0] == "provision":
        parser = argparse.ArgumentParser(prog="PsycodeAgent.exe provision")
        parser.add_argument("--box", required=True)
        parser.add_argument("--audio-input")
        parser.add_argument("--env-file", type=Path)
        args = parser.parse_args(arguments[1:])
        stage_profile(installed_config(), box=args.box, audio_input=args.audio_input,
                      source=args.env_file)
    elif len(arguments) == 1 and arguments[0] in MAINTENANCE_ACTIONS:
        return run_maintenance(installed_config(), arguments[0])
    elif arguments[:2] == ["-m", "psycode_agent.smile_scraper"]:
        sys.argv = [arguments[1], *arguments[2:]]
        if sys.argv[1:2] == ["--env-file"] and protected_config(sys.argv[2]):
            # Solo el extractor recibe variables Smile. El .env que espera su
            # CLI histórica apunta al dispositivo nulo en Windows.
            values = read_settings(sys.argv[2])
            for key in ("SMILE_USER", "SMILE_PASSWORD", "SMILE_CA_FILE"):
                if values.get(key) is not None:
                    os.environ[key] = values[key]
            sys.argv[2] = os.devnull
        return smile_main()
    else:
        cli_main()
    return 0


def check_ui():
    from tempfile import TemporaryDirectory
    from PySide6.QtWidgets import QLabel, QPushButton

    from psycode_agent.windows_assistant import create_window
    from psycode_agent.windows_ui import application

    app = application()
    with TemporaryDirectory() as directory:
        config = Path(directory) / "synthetic.env"
        config.write_text("BOX_ID=box-3\nPSYCODE_AGENT_TOKEN=synthetic\n", encoding="utf-8")
        window = create_window(config)
        try:
            window.show()
            app.processEvents()
            assert window.isVisible() and window.windowTitle().endswith(version("psycode-agent"))
            assert window.pairing_nav.isChecked() and app.platformName() == "windows"
            logo = window.findChild(QLabel, "universityLogo")
            assert logo.isVisible() and not logo.pixmap().isNull()
            window.support_nav.click()
            assert window.support_nav.isChecked() and logo.isVisible()
            audio = window.findChild(QPushButton, "audioMenu")
            assert audio.isVisible() and audio.isEnabled()
            assert [action.text() for action in audio.menu().actions()] == [
                "Sin alerta esperada", "Con alerta esperada",
            ]
        finally:
            window.close()


if __name__ == "__main__":
    arguments = sys.argv[1:]
    try:
        sys.exit(main())
    except Exception as exc:
        if (len(arguments) == 3 and arguments[0] in {"supervise", "run"}
                and arguments[1] == "--env-file"):
            try:
                from psycode_agent.process_supervision import record_background_failure

                record_background_failure(Path(arguments[2]), arguments[0], exc)
            except Exception:
                # Si el diagnóstico falla, conservar el resultado original de la tarea.
                pass
        # Registrar únicamente la comprobación sintética pedida al empaquetar.
        build_log = os.environ.get("PSYCODE_BUILD_CHECK_LOG")
        if build_log and sys.argv[1:] in (["self-check"], ["self-check-ui"]):
            import traceback
            with open(build_log, "w", encoding="utf-8") as stream:
                traceback.print_exc(file=stream)
        if not arguments or arguments[0] == ELEVATED_ASSISTANT:
            ctypes.windll.user32.MessageBoxW(None, "No se pudo abrir el asistente de Psycode Agent.",
                                            "Psycode Agent", 0x10)
        sys.exit(1)
