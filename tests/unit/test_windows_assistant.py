import os
from pathlib import Path
from queue import Empty, Queue
import sys
from time import monotonic, sleep
from unittest.mock import Mock

import pytest


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    if sys.platform == "win32":
        # El plugin offscreen usa FreeType y no descubre las fuentes de Windows por sí solo.
        monkeypatch.setenv("QT_QPA_FONTDIR", str(Path(os.environ["WINDIR"]) / "Fonts"))
    pytest.importorskip("PySide6.QtWidgets")
    from psycode_agent.windows_ui import application

    return application()


@pytest.fixture
def window(app, tmp_path):
    from psycode_agent.windows_assistant import create_window

    windows = []

    def create(**kwargs):
        view = create_window(tmp_path / "agent.dpapi", **kwargs)
        windows.append(view)
        view.show()
        app.processEvents()
        return view

    yield create
    for view in windows:
        view.close()


def wait_for(app, condition):
    deadline = monotonic() + 3
    while monotonic() < deadline:
        app.processEvents()
        if condition():
            return
        sleep(0.01)
    pytest.fail("El asistente no mostró el estado esperado.")


def test_uninstall_exit_request_leaves_busy_assistant_open_and_closes_it_when_idle(app, window, monkeypatch):
    from contextlib import contextmanager
    from threading import Thread
    from uuid import uuid4
    from psycode_agent import windows_assistant, windows_install

    if sys.platform != "win32":
        pytest.skip("Eventos con nombre de Windows")
    monkeypatch.setattr(windows_install, "ASSISTANT_EXIT_EVENT", rf"Local\PsycodeAgent.Test.{uuid4()}")
    view = window()
    application = Mock()
    opened = [True]
    application.quit.side_effect = lambda: opened.__setitem__(0, False)

    @contextmanager
    def assistant_lock():
        yield not opened[0]

    monkeypatch.setattr(windows_install, "assistant_lock", assistant_lock)
    with windows_install.assistant_exit_event(create=True) as (kernel, handle):
        timer = windows_assistant.exit_on_maintenance_request(application, view, kernel, handle)
        try:
            for busy in (True, False):
                view.busy = busy
                results = []
                thread = Thread(target=lambda: results.append(windows_install.request_assistant_exit(timeout=.6)))
                thread.start()
                wait_for(app, lambda: bool(results))
                thread.join()
                assert results == [not busy]
                assert application.quit.call_count == int(not busy)
        finally:
            timer.stop()


def visible_buttons(view):
    from PySide6.QtWidgets import QPushButton

    return {button.text(): button for button in view.findChildren(QPushButton) if button.isVisible()}


def test_assistant_returns_to_pairing_after_unlinking(tmp_path, monkeypatch, app, window):
    from psycode_agent import windows_assistant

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

    monkeypatch.setattr(windows_assistant.AssistantWindow, "_confirm", lambda *_, **__: True)
    monkeypatch.setattr(windows_assistant, "read_settings", lambda _: settings.copy())
    monkeypatch.setattr(windows_assistant, "unlink", disconnect)
    start = Mock(side_effect=apply)
    monkeypatch.setattr(windows_assistant, "apply", start)
    view = window()

    assert view.pairing_nav.isChecked()
    assert not view.code.isVisible()
    assert "Desvincular" not in visible_buttons(view)
    visible_buttons(view)["Abrir Soporte"].click()
    assert set(visible_buttons(view)) >= {
        "Guardar e iniciar", "Pausar agente", "Cambiar micrófono", "Probar conexión con audio",
        "Ejecutar diagnóstico", "Desvincular",
    }
    assert "Importar credenciales de Smile" not in visible_buttons(view)
    assert "Importar instalación anterior" not in visible_buttons(view)
    visible_buttons(view)["Guardar e iniciar"].click()
    wait_for(app, lambda: not view.busy)
    start.assert_called_once_with(env_file)

    visible_buttons(view)["Desvincular"].click()
    wait_for(app, lambda: view.code.isVisible() and not view.busy)
    assert view.pairing_nav.isChecked()
    assert view.server.text() == server and view.server.isReadOnly()
    assert view.code.text() == ""
    view.support_nav.click()
    assert set(visible_buttons(view)) == {"Vinculación", "Soporte", "Ejecutar diagnóstico"}
    view.pairing_nav.click()
    view.code.setText("ABCDE")
    visible_buttons(view)["Vincular e iniciar"].click()
    wait_for(app, lambda: "Abrir Soporte" in visible_buttons(view))
    start.assert_called_with(env_file, server, "ABCDE")
    assert not view.code.isVisible()


def test_support_selects_and_disables_local_recording(tmp_path, monkeypatch, app, window):
    from PySide6.QtWidgets import QFileDialog
    from psycode_agent import windows_assistant, windows_install

    root = tmp_path / "state"
    monkeypatch.setattr(windows_assistant, "read_settings", lambda _: {
        "BOX_ID": "box-3", "PSYCODE_AGENT_TOKEN": "synthetic", "AGENT_STATE_ROOT": str(root),
    })
    monkeypatch.setattr(windows_install, "runtime_root", lambda _: root)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    view = window()
    view.support_nav.click()
    assert view.recording_path.text() == "Desactivada"
    assert not view.recording_disable.isEnabled()
    visible_buttons(view)["Seleccionar carpeta"].click()
    wait_for(app, lambda: view.recording_path.text() == str(tmp_path / "Psycode Audio"))
    assert view.recording_disable.isEnabled()
    view.recording_disable.click()
    wait_for(app, lambda: view.recording_path.text() == "Desactivada")


def test_recovery_hides_actions_that_require_a_link(tmp_path, monkeypatch, app, window):
    from psycode_agent import windows_assistant

    settings = {"BOX_ID": "box-3", "PSYCODE_AGENT_TOKEN": "synthetic"}
    recovery = tmp_path / ".agent.dpapi.installation.json"
    recovery.touch()
    monkeypatch.setattr(windows_assistant, "read_settings", lambda _: settings)

    def recover(_, *, recover):
        assert recover
        recovery.unlink()
        return "Agente iniciado."

    monkeypatch.setattr(windows_assistant, "apply", recover)
    check = Mock(return_value=None)
    monkeypatch.setattr(windows_assistant, "check_for_update", check)
    view = window(on_update=Mock())
    assert "Recuperar vinculación" in visible_buttons(view)
    assert not view.code.isVisible()
    view.support_nav.click()
    assert set(visible_buttons(view)) == {"Vinculación", "Soporte", "Ejecutar diagnóstico"}
    check.assert_not_called()
    view.pairing_nav.click()
    visible_buttons(view)["Recuperar vinculación"].click()
    wait_for(app, lambda: "Abrir Soporte" in visible_buttons(view))
    view.support_nav.click()
    assert visible_buttons(view)["Buscar actualización"].isEnabled()


def test_fresh_install_shows_legacy_import_and_diagnostic_cards(monkeypatch, app, window):
    from PySide6.QtWidgets import QFrame, QLabel

    from psycode_agent import windows_assistant

    monkeypatch.setattr(windows_assistant, "read_settings", lambda _: {})
    report = [("Micrófono", ["Micrófono detectado: Cámara USB."]), ("Equipo", ["Box registrado: box-3"])]
    monkeypatch.setattr(windows_assistant, "diagnostic_sections", Mock(return_value=report))
    view = window()
    assert view.code.isVisible() and not view.server.isReadOnly()
    view.support_nav.click()
    assert set(visible_buttons(view)) == {
        "Vinculación", "Soporte", "Ejecutar diagnóstico", "Importar instalación anterior",
    }
    visible_buttons(view)["Ejecutar diagnóstico"].click()
    wait_for(app, lambda: view.diagnostic_grid.count() == 2)
    cards = view.findChildren(QFrame, "detailCard")
    assert [[item.text() for item in card.findChildren(QLabel)] for card in cards] == [
        ["Micrófono", "Micrófono detectado: Cámara USB."], ["Equipo", "Box registrado: box-3"],
    ]


def test_assistant_selects_and_saves_windows_endpoint(tmp_path, monkeypatch, app, window):
    from PySide6.QtWidgets import QComboBox, QDialog

    from psycode_agent import windows_assistant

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

    def choose(dialog):
        combo = dialog.findChild(QComboBox)
        assert [combo.itemText(i) for i in range(combo.count())] == [
            "Predeterminado de Windows", "Cámara USB (entrada 2)", "Cámara USB (entrada 5)",
        ]
        assert combo.currentIndex() == -1
        combo.setCurrentIndex(2)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", choose)
    view = window()
    view.support_nav.click()
    visible_buttons(view)["Cambiar micrófono"].click()
    wait_for(app, lambda: apply.called and not view.busy)
    apply.assert_called_once_with(env_file, audio_input="Cámara USB", audio_input_id="room-camera")


def test_audio_menu_starts_each_demo_without_a_file_dialog(tmp_path, monkeypatch, window):
    from PySide6.QtWidgets import QFileDialog

    from psycode_agent import audio_test, windows_assistant

    monkeypatch.setattr(windows_assistant, "read_settings",
                        lambda _: {"BOX_ID": "box-3", "PSYCODE_AGENT_TOKEN": "synthetic"})
    player = Mock()
    monkeypatch.setattr(windows_assistant, "show_audio_player", player)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: pytest.fail("Se abrió un selector de archivos"))
    view = window()
    view.support_nav.click()
    button = visible_buttons(view)["Probar conexión con audio"]
    for action, scenario in zip(button.menu().actions(), audio_test.SCENARIOS, strict=True):
        action.trigger()
        player.assert_called_with(view, tmp_path / "agent.dpapi", scenario)
        assert button.isEnabled()


def test_player_jumps_to_marker_and_stops(tmp_path, monkeypatch, app):
    from psycode_agent import windows_demo_player

    started, stopped = Queue(), Queue()

    def run(env_file, scenario, position, stop, report, on_playback):
        started.put(position)
        if stop.wait(4):
            stopped.put(position)
        return "Prueba detenida"

    def receive(queue):
        wait_for(app, lambda: not queue.empty())
        try:
            return queue.get_nowait()
        except Empty:
            pytest.fail("No se recibió el evento de audio.")

    monkeypatch.setattr(windows_demo_player, "run_audio_test", run)
    player = windows_demo_player.AudioPlayer(None, tmp_path / "agent.dpapi", "alerta")
    player.resize(480, 450)
    player.show()
    try:
        assert receive(started) == 0
        buttons = visible_buttons(player)
        marker = buttons["07:00 · Expresión de malestar e ideación"]
        assert marker.y() > buttons["00:51 · Inicio de la consulta"].y()
        marker.click()
        assert receive(stopped) == 0
        assert receive(started) == 420
        visible_buttons(player)["Parar"].click()
        assert receive(stopped) == 420
        wait_for(app, lambda: "Reproducir" in visible_buttons(player))
        assert player.report.toPlainText() == "Prueba detenida"
        visible_buttons(player)["Reproducir"].click()
        assert receive(started) == 420
        visible_buttons(player)["Cerrar"].click()
        assert receive(stopped) == 420
        wait_for(app, lambda: not player.isVisible())
    finally:
        player.reject()


def test_pairing_explains_empty_fields_without_starting_an_operation(monkeypatch, window):
    from psycode_agent import windows_assistant

    monkeypatch.setattr(windows_assistant, "read_settings", lambda _: {})
    apply = Mock()
    monkeypatch.setattr(windows_assistant, "apply", apply)
    view = window()
    link = visible_buttons(view)["Vincular e iniciar"]

    link.click()
    assert "dirección HTTPS" in view.feedback.text()
    view.server.setText("https://psycode.example.test")
    link.click()
    assert "código temporal" in view.feedback.text()
    apply.assert_not_called()


def test_support_keeps_diagnostic_and_maintenance_controls_inside_narrow_window(monkeypatch, app, window):
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QFrame

    from psycode_agent import windows_assistant

    monkeypatch.setattr(windows_assistant, "read_settings",
                        lambda _: {"BOX_ID": "box-3", "PSYCODE_AGENT_TOKEN": "synthetic"})
    monkeypatch.setattr(windows_assistant, "diagnostic_sections", lambda _: [
        ("Equipo e inicio automático", ["Inicio automático: En ejecución"]),
        ("Protección y almacenamiento", ["Configuración y datos: directorios privados accesibles."]),
        ("Micrófono", ["MICROPHONE_WITH_A_LONG_IDENTIFIER_" * 10]),
    ])
    long_folder = Path("C:/Grabaciones") / ("Carpeta_de_pruebas_" * 12) / "Psycode Audio"
    monkeypatch.setattr(windows_assistant, "local_recording_folder", lambda _: long_folder)
    view = window()
    view.support_nav.click()
    visible_buttons(view)["Ejecutar diagnóstico"].click()
    wait_for(app, lambda: not view.busy)
    cards = view.findChildren(QFrame, "detailCard")
    for width, columns in ((960, 2), (510, 1), (820, 2), (639, 1)):
        view.resize(width, 400)
        app.processEvents()
        app.processEvents()
        assert len({card.x() for card in cards}) == columns
        assert len({card.x() for card in view.tool_cards if card.isVisible()}) == columns
        spacing = view.tools.spacing()
        assert view.recording.y() == view.audio.geometry().bottom() + 1 + spacing
        assert view.identity.y() == view.service.geometry().bottom() + 1 + spacing
        if columns == 2:
            assert view.audio.y() == view.service.y()
        else:
            assert view.service.y() == view.recording.geometry().bottom() + 1 + spacing
        assert view.recording_path.isReadOnly()
        assert view.recording_path.toolTip() == str(long_folder)
        assert view.support_page.horizontalScrollBar().maximum() == 0
        viewport = view.support_page.viewport()
        for button in visible_buttons(view).values():
            if view.support_page.isAncestorOf(button):
                view.support_page.ensureWidgetVisible(button)
                assert viewport.rect().contains(QRect(button.mapTo(viewport, button.rect().topLeft()), button.size()))


def test_long_microphone_names_fit_and_unchanged_selection_gets_feedback(monkeypatch, app, window):
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtWidgets import QApplication, QComboBox, QPushButton

    from psycode_agent import windows_assistant

    name = "Entrada de audio USB " * 30
    monkeypatch.setattr(windows_assistant, "read_settings",
                        lambda _: {"BOX_ID": "box-3", "PSYCODE_AGENT_TOKEN": "synthetic"})
    monkeypatch.setattr(windows_assistant, "microphone_preference", lambda *_: (name, "synthetic-endpoint"))
    monkeypatch.setattr(windows_assistant, "microphone_status", lambda *_args, **_kwargs: {
        "state": "ready", "selected": name,
        "devices": [{"name": name, "endpoint_id": "synthetic-endpoint"}],
    })
    apply = Mock()
    monkeypatch.setattr(windows_assistant, "apply", apply)
    view = window()
    view.support_nav.click()
    result = {}

    def accept_dialog():
        dialog = QApplication.activeModalWidget()
        if dialog is None:
            if view.busy:
                QTimer.singleShot(10, accept_dialog)
            return
        combo = dialog.findChild(QComboBox)
        result["width"] = dialog.minimumSizeHint().width()
        result["tooltip"] = combo.currentData(Qt.ItemDataRole.ToolTipRole)
        next(button for button in dialog.findChildren(QPushButton) if button.text() == "Guardar micrófono").click()

    visible_buttons(view)["Cambiar micrófono"].click()
    QTimer.singleShot(0, accept_dialog)
    wait_for(app, lambda: "ya está configurada" in view.feedback.text())
    assert result["width"] < 450 and result["tooltip"] == name
    apply.assert_not_called()


def test_support_pause_and_update_actions(monkeypatch, tmp_path, app, window):
    from psycode_agent import windows_assistant

    monkeypatch.setattr(windows_assistant, "read_settings",
                        lambda _: {"BOX_ID": "box-3", "PSYCODE_AGENT_TOKEN": "synthetic"})
    monkeypatch.setattr(windows_assistant.AssistantWindow, "_confirm", lambda *_, **__: True)
    maintenance = Mock()
    check = Mock(return_value=None)
    monkeypatch.setattr(windows_assistant, "maintenance", maintenance)
    monkeypatch.setattr(windows_assistant, "check_for_update", check)
    config = tmp_path / "agent.dpapi"
    view = window(on_update=Mock())
    view.support_nav.click()
    wait_for(app, lambda: check.call_count == 1 and not view.checking)

    visible_buttons(view)["Pausar agente"].click()
    wait_for(app, lambda: "Inicio automático en pausa" in view.feedback.text())
    maintenance.assert_called_once_with(config, "pause")

    visible_buttons(view)["Buscar actualización"].click()
    wait_for(app, lambda: view.feedback.text() == "Psycode Agent ya está actualizado.")
    assert check.call_count == 2


def test_legacy_import_returns_to_the_linked_equipment(monkeypatch, tmp_path, app, window):
    from PySide6.QtWidgets import QFileDialog

    from psycode_agent import windows_assistant

    settings = {}
    monkeypatch.setattr(windows_assistant, "read_settings", lambda _: settings.copy())
    monkeypatch.setattr(windows_assistant.AssistantWindow, "_confirm", lambda *_, **__: True)
    previous = tmp_path / "previous.env"
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(previous), ""))

    def import_profile(config, source):
        assert config == tmp_path / "agent.dpapi" and source == previous
        settings.update(BOX_ID="box-3", PSYCODE_AGENT_TOKEN="synthetic")
        return "Identidad y ruta de datos importadas."

    monkeypatch.setattr(windows_assistant, "import_legacy", import_profile)
    view = window()
    view.support_nav.click()
    visible_buttons(view)["Importar instalación anterior"].click()
    wait_for(app, lambda: "Abrir Soporte" in visible_buttons(view))
    assert view.pairing_nav.isChecked()
    assert "ruta de datos importadas" in view.feedback.text()


def test_close_keeps_recording_status_in_tray_and_can_reopen(monkeypatch, tmp_path, app, window):
    from datetime import datetime, timedelta, timezone
    from PySide6.QtWidgets import QSystemTrayIcon
    from psycode_agent import windows_assistant
    from psycode_agent.filesystem import atomic_write_json

    monkeypatch.setattr(windows_assistant, "read_settings", lambda _: {
        "BOX_ID": "box-3", "PSYCODE_AGENT_TOKEN": "synthetic", "AGENT_STATE_ROOT": str(tmp_path),
    })
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    path = tmp_path / "box-3" / "observations" / "current.json"
    observed = datetime.now(timezone.utc)
    capture = {"capture_state": "active", "authorization_confirmed": False}
    payload = {"box": "box-3", "observed_at": observed.isoformat(), "capture": capture}
    atomic_write_json(path, payload)
    view = window()
    quit_application = Mock()
    view.enable_tray(quit_application)
    assert view.tray.property("tone") == "waiting"
    assert not view.close()
    assert not view.isVisible() and view.tray.isVisible()
    quit_application.assert_not_called()

    capture["authorization_confirmed"] = True
    atomic_write_json(path, payload)
    view._refresh_capture()
    assert view.tray.property("tone") == "recording"
    assert "Grabando" in view.tray.toolTip()

    payload.update(capture=None, capture_fault="MICROPHONE_DISCONTINUITY")
    atomic_write_json(path, payload)
    view._refresh_capture()
    assert view.tray.property("tone") == "error"
    assert "salto" in view.tray.toolTip()

    payload["observed_at"] = (observed - timedelta(minutes=1)).isoformat()
    atomic_write_json(path, payload)
    view._refresh_capture()
    assert "Sin estado reciente" in view.tray.toolTip()

    view.tray.contextMenu().actions()[0].trigger()
    assert view.isVisible() and not view.tray.isVisible()
    view.tray.contextMenu().actions()[1].trigger()
    quit_application.assert_called_once()
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: False))


def test_capture_tab_follows_live_and_just_closed_sessions(monkeypatch, tmp_path, app, window):
    from datetime import datetime, timezone
    from threading import Event
    from uuid import uuid4

    from PySide6.QtWidgets import QLabel
    from psycode_agent import windows_assistant
    from psycode_agent.filesystem import atomic_write_json

    first, second = str(uuid4()), str(uuid4())
    clock = [0]
    monkeypatch.setattr(windows_assistant, "monotonic", lambda: clock[0])
    monkeypatch.setattr(windows_assistant, "read_settings", lambda _: {
        "BOX_ID": "box-3", "PSYCODE_AGENT_TOKEN": "synthetic", "AGENT_STATE_ROOT": str(tmp_path),
        "PSYCODE_INTERNAL_BASE_URL": "https://psycode.example.test",
    })
    path = tmp_path / "box-3" / "observations" / "current.json"

    def observe(session, capture):
        atomic_write_json(path, {
            "box": "box-3", "observed_at": datetime.now(timezone.utc).isoformat(),
            "latest_session_id": session, "capture": capture,
        })

    active = {"capture_state": "active", "authorization_confirmed": True}
    delayed = Event()

    def previous_response():
        delayed.wait(timeout=3)
        return 9, 9

    lookup = Mock(side_effect=[(3, 1), (3, 3), previous_response, (0, 0), None])

    def counts(_, session):
        result = lookup(session)
        return result() if callable(result) else result

    monkeypatch.setattr(windows_assistant.BackendClient, "session_fragment_counts", counts)
    view = window()
    clock[0] = 5
    observe(first, active)
    view._refresh_capture()
    lookup.assert_not_called()
    view._feedback("Diagnóstico de ejemplo", error=True)
    visible_buttons(view)["Captura"].click()

    def visible_counts():
        return tuple(counter.text() for counter in view.fragment_counts)

    def expect_counts(sent, analyzed):
        def updated():
            view._refresh_capture()
            return visible_counts() == (sent, analyzed)

        wait_for(app, updated)

    expect_counts("3", "1")
    assert not view.capture_status.isVisible() and not view.feedback.isVisible()
    assert {label.text() for label in view.capture_page.findChildren(QLabel)} == {
        "Captura", "Fragmentos enviados", "Fragmentos analizados", "3", "1",
    }
    observe(first, None)
    clock[0] = 10
    expect_counts("3", "3")
    clock[0] = 15
    view._refresh_capture()
    wait_for(app, lambda: lookup.call_count == 3)
    observe(second, active)
    view._refresh_capture()
    assert visible_counts() == ("—", "—")
    delayed.set()
    expect_counts("0", "0")
    assert [call.args[0] for call in lookup.call_args_list] == [first, first, first, second]

    clock[0] = 20
    expect_counts("—", "—")
    view.support_nav.click()
    assert view.capture_status.isVisible() and view.feedback.isVisible()
