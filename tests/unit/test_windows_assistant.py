from time import monotonic, sleep
from unittest.mock import Mock

import pytest

from psycode_agent import windows_assistant


@pytest.fixture
def window(monkeypatch):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk requiere una sesión gráfica: {exc}")
    monkeypatch.setattr(tk, "Tk", lambda: root)
    try:
        yield root
    finally:
        root.destroy()


def wait_for(window, condition):
    deadline = monotonic() + 3
    while monotonic() < deadline:
        window.update()
        if condition():
            return
        sleep(0.01)
    pytest.fail("El asistente no mostró el estado esperado.")


def widgets_in(window):
    widgets = [window]
    for widget in widgets:
        widgets.extend(widget.winfo_children())
    return widgets


def test_assistant_only_shows_pairing_fields_after_unlinking(tmp_path, monkeypatch, window):
    from tkinter import messagebox, ttk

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

    monkeypatch.setattr(messagebox, "askokcancel", lambda *_, **__: True)
    monkeypatch.setattr(windows_assistant, "read_settings", lambda _: settings.copy())
    monkeypatch.setattr(windows_assistant, "unlink", disconnect)
    start = Mock(side_effect=apply)
    monkeypatch.setattr(windows_assistant, "apply", start)

    def visible(kind):
        return [widget for widget in widgets_in(window) if isinstance(widget, kind) and widget.winfo_viewable()]

    def buttons():
        return {widget.cget("text"): widget for widget in visible(ttk.Button)}

    windows_assistant.create_window(env_file)
    window.update()
    assert not visible(ttk.Entry)
    assert set(buttons()) == {"Guardar e iniciar", "Desvincular"}
    buttons()["Guardar e iniciar"].invoke()
    wait_for(window, lambda: buttons()["Desvincular"].instate(["!disabled"]))
    start.assert_called_once_with(env_file)

    buttons()["Desvincular"].invoke()
    wait_for(window, lambda: "Vincular e iniciar" in buttons())
    assert set(buttons()) == {"Vincular e iniciar"}
    server_entry, code_entry = visible(ttk.Entry)
    assert server_entry.get() == server and server_entry.instate(["readonly"])
    assert code_entry.get() == ""
    code_entry.insert(0, "ABCDE")
    buttons()["Vincular e iniciar"].invoke()
    wait_for(window, lambda: "Desvincular" in buttons())
    start.assert_called_with(env_file, server, "ABCDE")
    assert not visible(ttk.Entry)


def test_assistant_selects_and_saves_windows_endpoint(tmp_path, monkeypatch, window):
    from tkinter import simpledialog, ttk

    env_file = tmp_path / "agent.dpapi"
    settings = {"BOX_ID": "box-3", "PSYCODE_AGENT_TOKEN": "synthetic", "AUDIO_INPUT": "Cámara USB"}
    monkeypatch.setattr(windows_assistant, "read_settings", lambda _: settings)
    monkeypatch.setattr(windows_assistant, "microphone_status", Mock(return_value={
        "state": "MICROPHONE_AMBIGUOUS", "devices": [
            {"name": "Cámara USB", "index": 2, "endpoint_id": "other-camera"},
            {"name": "Cámara USB", "index": 5, "endpoint_id": "room-camera"},
        ],
    }))
    apply = Mock(return_value="Micrófono guardado.")
    monkeypatch.setattr(windows_assistant, "apply", apply)

    class TestDialog:
        def __init__(self, parent, *, title):
            frame = ttk.Frame(parent)
            combo = self.body(frame)
            assert combo.cget("values") == ("Predeterminado de Windows", "Cámara USB (entrada 2)",
                                             "Cámara USB (entrada 5)")
            assert combo.current() == -1
            combo.current(2)
            assert self.validate()
            self.apply()
            frame.destroy()

    monkeypatch.setattr(simpledialog, "Dialog", TestDialog)
    windows_assistant.create_window(env_file)
    notebook, = (widget for widget in widgets_in(window) if isinstance(widget, ttk.Notebook))
    notebook.select(1)
    button, = (widget for widget in widgets_in(window) if isinstance(widget, ttk.Button)
               and widget.cget("text") == "Cambiar micrófono")
    button.invoke()
    wait_for(window, lambda: apply.called and button.instate(["!disabled"]))
    apply.assert_called_once_with(env_file, audio_input="Cámara USB", audio_input_id="room-camera")
