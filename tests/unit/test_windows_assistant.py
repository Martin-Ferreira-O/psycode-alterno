from time import monotonic, sleep
from unittest.mock import Mock

import pytest

from psycode_agent import windows_assistant


def test_assistant_only_shows_pairing_fields_after_unlinking(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    from tkinter import messagebox, ttk

    try:
        window = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk requiere una sesión gráfica: {exc}")
    env_file = tmp_path / "agent.dpapi"
    server = "https://psycode.example.test"
    settings = {"BOX_ID": "box-3", "PSYCODE_INTERNAL_BASE_URL": server, "PSYCODE_AGENT_TOKEN": "old-token"}

    def disconnect(path):
        assert path == env_file
        settings["PSYCODE_AGENT_TOKEN"] = ""
        return "Equipo desvinculado."

    def apply(path, address="", code=""):
        assert path == env_file
        if code:
            assert address == server and code == "ABCDE"
            settings["PSYCODE_AGENT_TOKEN"] = "new-token"
        return "Agente iniciado."

    monkeypatch.setattr(tk, "Tk", lambda: window)
    monkeypatch.setattr(messagebox, "askokcancel", lambda *_, **__: True)
    monkeypatch.setattr(windows_assistant, "read_settings", lambda _: settings.copy())
    monkeypatch.setattr(windows_assistant, "unlink", disconnect)
    start = Mock(side_effect=apply)
    monkeypatch.setattr(windows_assistant, "apply", start)

    def visible(kind):
        widgets = [window]
        for widget in widgets:
            widgets.extend(widget.winfo_children())
        return [widget for widget in widgets if isinstance(widget, kind) and widget.winfo_viewable()]

    def buttons():
        return {widget.cget("text"): widget for widget in visible(ttk.Button)}

    def wait_for(condition):
        deadline = monotonic() + 3
        while monotonic() < deadline:
            window.update()
            if condition():
                return
            sleep(0.01)
        pytest.fail("El asistente no mostró el estado esperado.")

    try:
        windows_assistant.create_window(env_file)
        window.update()
        assert not visible(ttk.Entry)
        assert set(buttons()) == {"Guardar e iniciar", "Desvincular"}
        buttons()["Guardar e iniciar"].invoke()
        wait_for(lambda: buttons()["Desvincular"].instate(["!disabled"]))
        start.assert_called_once_with(env_file)

        buttons()["Desvincular"].invoke()
        wait_for(lambda: "Vincular e iniciar" in buttons())
        assert set(buttons()) == {"Vincular e iniciar"}
        server_entry, code_entry = visible(ttk.Entry)
        assert server_entry.get() == server and server_entry.instate(["readonly"])
        assert code_entry.get() == ""
        code_entry.insert(0, "ABCDE")
        buttons()["Vincular e iniciar"].invoke()
        wait_for(lambda: "Desvincular" in buttons())
        start.assert_called_with(env_file, server, "ABCDE")
        assert not visible(ttk.Entry)
    finally:
        window.destroy()
