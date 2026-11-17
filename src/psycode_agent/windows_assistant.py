"""Asistente local de configuración y operación para Windows."""

from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from queue import Empty, Queue
import sys
from threading import Thread
from time import monotonic

import httpx
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QLineEdit, QMenu, QMessageBox, QProgressBar, QScrollArea, QSizePolicy, QStackedWidget, QSystemTrayIcon,
    QVBoxLayout, QWidget,
)

from .audio_test import SCENARIOS
from .backend_client import BackendClient
from .boxes import is_box
from .capture_observations import capture_indicator, read_observation
from .config import AgentConfig
from .local_recordings import local_recording_folder
from .microphone import microphone_status
from .microphone_preferences import microphone_preference
from .pairing import PairingError
from .process_supervision import runtime_root
from .settings_file import read_settings
from .windows_install import (
    _pending, _retained_box, apply, assistant_exit_event, assistant_lock,
    configure_recording_folder, diagnostic_sections, import_legacy, maintenance, unlink,
)
from .windows_demo_player import show_audio_player
from .windows_ui import application, button, card, label, restyle
from .windows_updates import (
    Update, UpdateError, check_for_update, download_update, installed_for_updates, start_update,
)


def exit_on_maintenance_request(app, window, kernel, handle):
    from ctypes import wintypes

    wait = kernel.WaitForSingleObject
    wait.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    wait.restype = wintypes.DWORD

    def check_for_exit():
        if wait(handle, 0) == 0:
            window._exit_assistant(app.quit)

    timer = QTimer(window)
    timer.timeout.connect(check_for_exit)
    timer.start(200)
    return timer


def launch(env_file):
    installer = None

    def install(path):
        nonlocal installer
        installer = path

    app = application()
    address = "PsycodeAgent-" + sha256(str(env_file.resolve()).casefold().encode()).hexdigest()[:32]
    with assistant_lock() as first:
        if not first:
            socket = QLocalSocket()
            socket.connectToServer(address)
            socket.waitForConnected(500)
            return
        server = QLocalServer()
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        listening = server.listen(address)
        callback = install if installed_for_updates(sys.executable) else None
        window = create_window(env_file, on_update=callback)

        def reopen():
            while socket := server.nextPendingConnection():
                socket.abort()
                socket.deleteLater()
            window.open_from_tray()

        server.newConnection.connect(reopen)
        window.enable_tray(app.quit)
        if listening and server.hasPendingConnections():
            reopen()
        window.show()
        with assistant_exit_event(create=True) as (kernel, handle):
            timer = exit_on_maintenance_request(app, window, kernel, handle)
            try:
                app.exec()
            finally:
                timer.stop()
        server.close()
    if installer is not None:
        try:
            start_update(installer, sys.executable)
        except OSError:
            QMessageBox.critical(None, "Actualización de Psycode Agent",
                                 "Windows no pudo abrir el instalador. Reabre Psycode Agent y vuelve a intentarlo.")


def create_window(env_file, *, on_update=None):
    return AssistantWindow(env_file, on_update=on_update)


class AssistantWindow(QWidget):
    def __init__(self, env_file, *, on_update=None):
        super().__init__()
        self.env_file = env_file
        self.on_update = on_update
        self.release = version("psycode-agent")
        self.busy = False
        self.checking = False
        self.can_manage = False
        self.capture_root = None
        self.tray = None
        self.profile = None
        self.results = Queue()
        self.update_results = Queue()
        self.fragment_results = Queue()
        self.fragment_query = None
        self.fragment_request_pending = False
        self.next_fragment_request = 0

        self.setObjectName("window")
        self.setWindowTitle(f"Psycode Agent · {self.release}")
        self.setWindowIcon(QIcon(str(Path(__file__).with_name("psycode.ico"))))
        self.setMinimumSize(510, 400)
        available = self.screen().availableGeometry().size() - QSize(24, 56)
        self.resize(QSize(960, 720).boundedTo(available))
        window = QHBoxLayout(self)
        window.setContentsMargins(0, 0, 0, 0)
        window.setSpacing(0)
        self.sidebar = self._sidebar()
        window.addWidget(self.sidebar)

        body = QVBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        window.addLayout(body, 1)
        self.pages = QStackedWidget()
        body.addWidget(self.pages, 1)
        self.pairing_page = self._page(self._build_pairing())
        self.support_page = self._page(self._build_support())
        self.capture_page = self._page(self._build_capture())
        self.pages.addWidget(self.pairing_page)
        self.pages.addWidget(self.support_page)
        self.pages.addWidget(self.capture_page)

        footer = QVBoxLayout()
        footer.setContentsMargins(30, 0, 30, 16)
        footer.setSpacing(6)
        body.addLayout(footer)
        self.progress = QProgressBar()
        self.progress.setAccessibleName("Operación en curso")
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.hide()
        footer.addWidget(self.progress)
        self.feedback = label("", "feedback", wrap=True, selectable=True)
        self.feedback.hide()
        footer.addWidget(self.feedback)

        self._load_status(refresh_server=True)
        self._navigate(self.pairing_page)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(80)
        self.capture_timer = QTimer(self)
        self.capture_timer.timeout.connect(self._refresh_capture)
        self.capture_timer.start(1000)
        self._refresh_capture()
        if self.can_manage and self.on_update is not None:
            QTimer.singleShot(0, self._check_updates)

    def _sidebar(self):
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(190)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(19, 29, 19, 22)
        layout.setSpacing(8)
        brand = QHBoxLayout()
        brand.setSpacing(10)
        mark = label("P", "brandMark")
        mark.setFixedSize(34, 34)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand.addWidget(mark)
        brand.addWidget(label("Psycode", "brand"), 1)
        layout.addLayout(brand)
        layout.addWidget(label("Agente local", "sidebarMeta"))
        layout.addSpacing(17)
        rule = QFrame()
        rule.setObjectName("sidebarRule")
        rule.setFixedHeight(1)
        layout.addWidget(rule)
        layout.addSpacing(12)
        self.pairing_nav = button("Vinculación", lambda: self._navigate(self.pairing_page), style="nav")
        self.capture_nav = button("Captura", lambda: self._navigate(self.capture_page), style="nav")
        self.support_nav = button("Soporte", lambda: self._navigate(self.support_page), style="nav")
        for item in (self.pairing_nav, self.capture_nav, self.support_nav):
            item.setCheckable(True)
            layout.addWidget(item)
        layout.addStretch(1)
        self.capture_status = label("Equipo sin vincular", "captureStatus", wrap=True)
        layout.addWidget(self.capture_status)
        university_logo = label(style="universityLogo")
        university_logo.setAccessibleName("Universidad Autónoma de Chile")
        logo_path = Path(__file__).with_name("LOGO-UA-lineal-blanco.png")
        scale = self.devicePixelRatioF()
        pixmap = QPixmap(str(logo_path)).scaledToWidth(round(150 * scale), Qt.TransformationMode.SmoothTransformation)
        pixmap.setDevicePixelRatio(scale)
        university_logo.setPixmap(pixmap)
        layout.addWidget(university_logo, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(label(f"Versión {self.release}", "sidebarMeta"))
        return sidebar

    def _navigate(self, page):
        self.pages.setCurrentWidget(page)
        self.pairing_nav.setChecked(page is self.pairing_page)
        self.support_nav.setChecked(page is self.support_page)
        self.capture_nav.setChecked(page is self.capture_page)
        self.capture_status.setVisible(page is not self.capture_page)
        self._refresh_feedback_visibility()
        if page is self.capture_page:
            self._refresh_capture()

    def _page(self, content):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        return scroll

    def _heading(self, title):
        page = QWidget()
        page.setObjectName("page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(30, 29, 30, 23)
        layout.setSpacing(15)
        layout.addWidget(label(title, "pageTitle"))
        return page, layout

    def _build_capture(self):
        page, layout = self._heading("Captura")
        self.fragment_counts = []
        for title in ("Fragmentos enviados", "Fragmentos analizados"):
            panel, metric = card(title)
            count = label("—", "sectionTitle")
            count.setAccessibleName(title)
            self.fragment_counts.append(count)
            metric.addWidget(count)
            layout.addWidget(panel)
        layout.addStretch(1)
        return page

    def _build_pairing(self):
        page, layout = self._heading("Vinculación")
        self.pairing_status = label("", "badge")
        layout.addWidget(self.pairing_status, alignment=Qt.AlignmentFlag.AlignLeft)
        self.form, form = card("Vincula este PC a Psycode", margin=22)
        self.pairing_help = label("", "muted", wrap=True)
        form.addWidget(self.pairing_help)
        form.addSpacing(8)
        self.server = QLineEdit()
        self.server.setPlaceholderText("https://psycode.ejemplo.cl")
        self.code = QLineEdit()
        self.code.setPlaceholderText("5 caracteres")
        self.code.setEchoMode(QLineEdit.EchoMode.Password)
        self.code.returnPressed.connect(self._link)
        for caption, field in (("Servidor HTTPS", self.server), ("Código temporal", self.code)):
            field_label = label(caption, "fieldLabel")
            field_label.setBuddy(field)
            field.setAccessibleName(caption)
            form.addWidget(field_label)
            form.addWidget(field)
            form.addSpacing(4)
        form.addWidget(button("Vincular e iniciar", self._link, style="primary"),
                       alignment=Qt.AlignmentFlag.AlignLeft)
        form.addWidget(label("El agente se iniciará en segundo plano al vincular el equipo.", "muted", wrap=True))
        layout.addWidget(self.form)

        self.linked_panel, linked = card(style="identity", margin=23)
        linked.addWidget(label("Box asignado", "identityLabel"))
        self.box = label("", "identityTitle", wrap=True)
        linked.addWidget(self.box)
        linked.addSpacing(4)
        linked.addWidget(label("Servidor de Psycode", "identityLabel"))
        self.server_label = label("", "identityText", wrap=True, selectable=True)
        linked.addWidget(self.server_label)
        layout.addWidget(self.linked_panel)

        self.recovery, recovery = card("Continúa la vinculación")
        recovery.addWidget(label("Recupera la vinculación anterior con el código ya guardado.", "muted", wrap=True))
        recovery.addWidget(button("Recuperar vinculación", self._recover, style="primary"),
                           alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.recovery)

        self.protected_panel, protected = card("Configuración protegida")
        protected.addWidget(label("Abre el asistente con la cuenta de Windows que configuró el agente.",
                                  "muted", wrap=True))
        layout.addWidget(self.protected_panel)

        self.linked_actions, actions = card("Administrar el equipo")
        actions.addWidget(label("Comprueba la conexión del box en Gestión de PCs. "
                                "Puedes cerrar el asistente mientras el agente trabaja en segundo plano.",
                                "muted", wrap=True))
        row = QHBoxLayout()
        row.addWidget(button("Abrir Soporte", lambda: self._navigate(self.support_page), style="primary"))
        row.addWidget(button("Guardar e iniciar", self._save))
        row.addStretch(1)
        actions.addLayout(row)
        layout.addWidget(self.linked_actions)
        layout.addStretch(1)
        return page

    def _build_support(self):
        page, layout = self._heading("Soporte")
        self.support_status = label("", "badge")
        layout.addWidget(self.support_status, alignment=Qt.AlignmentFlag.AlignLeft)

        self.diagnostics, diagnostic = card(margin=18)
        self.diagnostic_header = QHBoxLayout()
        self.diagnostic_header.addWidget(label("Diagnóstico del equipo", "sectionTitle", wrap=True), 1)
        self.diagnostic_header.addWidget(button("Ejecutar diagnóstico", self._diagnose, style="primary"),
                                         alignment=Qt.AlignmentFlag.AlignRight)
        diagnostic.addLayout(self.diagnostic_header)
        self.diagnostic_hint = label("Comprueba el micrófono, el inicio automático, la conexión y la protección de los datos.",
                                     "muted", wrap=True)
        diagnostic.addWidget(self.diagnostic_hint)
        self.diagnostic_grid = QGridLayout()
        self.diagnostic_grid.setSpacing(10)
        diagnostic.addLayout(self.diagnostic_grid)
        layout.addWidget(self.diagnostics)

        self.tools = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.tools.setSpacing(12)

        self.audio, audio = card("Audio", margin=16)
        audio.addWidget(button("Cambiar micrófono", self._change_audio))
        audio_menu = button("Probar conexión con audio", style="audioMenu")
        menu = QMenu(audio_menu)
        for scenario, title in SCENARIOS.items():
            action = menu.addAction(title)
            action.triggered.connect(lambda checked=False, selected=scenario: self._test_audio(selected))
        audio_menu.setMenu(menu)
        audio.addWidget(audio_menu)

        self.recording, recording = card("Grabación de sesiones", margin=16)
        self.recording_path = QLineEdit()
        self.recording_path.setReadOnly(True)
        self.recording_path.setAccessibleName("Carpeta de grabación")
        self.recording_path.setSizePolicy(QSizePolicy.Policy.Ignored,
                                          self.recording_path.sizePolicy().verticalPolicy())
        recording.addWidget(self.recording_path)
        self.recording_select = button("Seleccionar carpeta", self._choose_recording_folder)
        recording.addWidget(self.recording_select)
        self.recording_disable = button("Desactivar grabación", lambda: self._save_recording_folder(None))
        recording.addWidget(self.recording_disable)

        self.service, service = card("Agente en segundo plano", margin=16)
        for text, callback in (("Guardar e iniciar", self._save), ("Pausar agente", self._pause)):
            service.addWidget(button(text, callback))

        self.updates, updates = card("Actualizaciones", margin=16)
        self.update_button = button("Buscar actualización", lambda: self._check_updates(manual=True))
        updates.addWidget(self.update_button)

        self.identity, identity = card("Vinculación del equipo", margin=16)
        identity.addWidget(label("Conserva los datos pendientes para volver a vincular este box.", "muted", wrap=True))
        identity.addWidget(button("Desvincular", self._disconnect, style="danger"))
        audio_cards = (self.audio, self.recording)
        maintenance_cards = (self.service, self.updates, self.identity)
        self.tool_cards = (*audio_cards, *maintenance_cards)
        for cards in (audio_cards, maintenance_cards):
            column = QVBoxLayout()
            column.setSpacing(12)
            for panel in cards:
                column.addWidget(panel)
            self.tools.addLayout(column)
            self.tools.setAlignment(column, Qt.AlignmentFlag.AlignTop)
        self._arrange_tools(2)
        layout.addLayout(self.tools)

        self.legacy, legacy = card("Instalación anterior")
        legacy.addWidget(label("Importa la identidad y la carpeta de datos de una instalación por CLI.", "muted", wrap=True))
        legacy.addWidget(button("Importar instalación anterior", self._migrate),
                         alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.legacy)
        layout.addStretch(1)
        return page

    def _load_status(self, *, refresh_server=False):
        try:
            values = read_settings(self.env_file)
            unreadable = False
        except (OSError, ValueError):
            values = {}
            unreadable = True
        linked = bool(values.get("PSYCODE_AGENT_TOKEN"))
        pending = _pending(self.env_file)
        retained = _retained_box(values)
        address = values.get("PSYCODE_INTERNAL_BASE_URL") or ""
        box = values.get("BOX_ID") or ""
        self.can_manage = linked and not pending and not unreadable
        try:
            self.capture_config = AgentConfig.from_values(values) if self.can_manage else None
        except ValueError:
            self.capture_config = None
        self.capture_root = Path(values["AGENT_STATE_ROOT"]) if values.get("AGENT_STATE_ROOT") else None
        if self.capture_root is None or not self.capture_root.is_absolute():
            try:
                self.capture_root = runtime_root(self.env_file) if self.can_manage else None
            except (OSError, ValueError):
                self.capture_root = None
        self.recording_folder = None
        recording_unreadable = False
        if self.capture_root is not None:
            try:
                self.recording_folder = local_recording_folder(self.capture_root)
            except (OSError, ValueError):
                recording_unreadable = True
        self.recording_path.setText("Configuración sin verificar" if recording_unreadable
                                    else str(self.recording_folder) if self.recording_folder else "Desactivada")
        self.recording_path.setToolTip(str(self.recording_folder) if self.recording_folder else "")
        self.recording_select.setEnabled(self.can_manage and self.capture_root is not None)
        self.recording_disable.setEnabled(self.recording_folder is not None or recording_unreadable)
        profile = (self.can_manage, box, address, pending, unreadable)
        if profile != self.profile:
            self.profile = profile
            self._clear_diagnostics()
        if refresh_server or linked or retained:
            self.server.setText(address)
        self.server.setReadOnly(bool(retained))
        self.pairing_help.setText(
            f"Genera un código temporal para {retained} en Gestión de PCs." if retained else
            "Genera un código temporal para esta sala en Gestión de PCs."
        )
        self.box.setText(box or "Box pendiente")
        self.server_label.setText(address or "Pendiente")
        if unreadable:
            panel, status, tone = self.protected_panel, "Acceso restringido", "attention"
        elif pending:
            panel, status, tone = self.recovery, "Vinculación pendiente de recuperar", "attention"
        elif linked:
            panel, status, tone = self.linked_panel, "Vinculado localmente", "linked"
        else:
            panel, status, tone = self.form, "Equipo sin vincular", ""
        for widget in (self.form, self.linked_panel, self.recovery, self.protected_panel):
            widget.setVisible(widget is panel)
        self.pairing_status.setText(status)
        self.support_status.setText(f"{status}  ·  {box}" if self.can_manage and box else status)
        for badge in (self.pairing_status, self.support_status):
            restyle(badge, "tone", tone)
        for widget in (self.linked_actions, *self.tool_cards):
            widget.setVisible(self.can_manage)
        self.updates.setVisible(self.can_manage and self.on_update is not None)
        self.legacy.setVisible(not (linked or pending or unreadable or retained or self.env_file.exists()))
        self.capture_nav.setVisible(self.can_manage)
        if not self.can_manage and self.pages.currentWidget() is self.capture_page:
            self._navigate(self.pairing_page)

    def _feedback(self, message, *, error=False):
        self.feedback.setText(message)
        restyle(self.feedback, "error", error)
        self._refresh_feedback_visibility()

    def _refresh_feedback_visibility(self):
        show_feedback = self.pages.currentWidget() is not self.capture_page
        self.feedback.setVisible(show_feedback and bool(self.feedback.text()))
        self.progress.setVisible(show_feedback and self.busy)

    def enable_tray(self, quit_application):
        self.tray = QSystemTrayIcon(self)
        menu = QMenu(self)
        menu.addAction("Abrir Psycode Agent", self.open_from_tray)
        menu.addAction("Salir del asistente", lambda: self._exit_assistant(quit_application))
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_activated)
        self._refresh_capture()

    def _tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.open_from_tray()

    def open_from_tray(self):
        if self.tray is not None:
            self.tray.hide()
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def _exit_assistant(self, quit_application):
        if not self.busy:
            quit_application()

    def _refresh_capture(self):
        box = self.profile[1]
        observation = None
        if self.can_manage and self.capture_root is not None and is_box(box):
            observation = read_observation(self.capture_root, box)
            tone, message = capture_indicator(observation)
        elif self.can_manage or self.profile[-1]:
            tone, message = "error", "Estado del agente no disponible"
        else:
            tone, message = "idle", "Equipo sin vincular"
        self._refresh_fragment_counts(observation)
        if self.capture_status.text() != message or self.capture_status.property("tone") != tone:
            self.capture_status.setText(message)
            self.capture_status.setToolTip(message)
            restyle(self.capture_status, "tone", tone)
        if self.tray is not None:
            if self.tray.property("tone") != tone:
                pixmap = QPixmap(32, 32)
                pixmap.fill(Qt.GlobalColor.transparent)
                painter = QPainter(pixmap)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor("#f4f7f5"))
                painter.drawEllipse(1, 1, 30, 30)
                colors = {"recording": "#198447", "error": "#c52f45", "waiting": "#a96313", "idle": "#5b6975"}
                painter.setBrush(QColor(colors[tone]))
                painter.drawEllipse(4, 4, 24, 24)
                painter.end()
                self.tray.setIcon(QIcon(pixmap))
                self.tray.setProperty("tone", tone)
            tooltip = f"Psycode Agent · {message}"
            if self.tray.toolTip() != tooltip:
                self.tray.setToolTip(tooltip)

    def _refresh_fragment_counts(self, observation):
        session = observation.get("latest_session_id") if observation and not observation["stale"] else None
        config = self.capture_config
        query = None
        if session and config and config.backend_url and config.agent_token:
            query = (config, self.capture_root, session)
        if query != self.fragment_query:
            self.fragment_query = query
            self.next_fragment_request = 0
            self._show_fragment_counts(None)

        try:
            completed_query, counts = self.fragment_results.get_nowait()
        except Empty:
            pass
        else:
            self.fragment_request_pending = False
            if completed_query == query:
                self._show_fragment_counts(counts)

        if (query is None or self.fragment_request_pending or not self.capture_page.isVisible()
                or self.isMinimized() or monotonic() < self.next_fragment_request):
            return

        self.fragment_request_pending = True
        self.next_fragment_request = monotonic() + 5
        results = self.fragment_results

        def fetch():
            counts = BackendClient(config).session_fragment_counts(session)
            results.put((query, counts))

        Thread(target=fetch, daemon=True).start()

    def _show_fragment_counts(self, counts):
        for counter, value in zip(self.fragment_counts, counts if counts is not None else ("—", "—")):
            counter.setText(str(value))

    def _set_busy(self, busy):
        self.busy = busy
        self._refresh_feedback_visibility()
        for widget in (self.pages, self.pairing_nav, self.capture_nav, self.support_nav):
            widget.setEnabled(not busy)
        self.update_button.setEnabled(not self.checking)

    def _work(self, callback, message, *, target=None, refresh_server=False, changes_state=False):
        if self.busy:
            return
        self._feedback(message)
        self._set_busy(True)

        def execute():
            try:
                result, error = callback(), False
            except (PairingError, UpdateError) as exc:
                result, error = str(exc), True
            except Exception:
                result, error = "No se completó la operación. Vuelve a intentarlo o ejecuta el diagnóstico.", True
            self.results.put((target, result, error, refresh_server, changes_state))

        Thread(target=execute, daemon=True).start()

    def _poll(self):
        try:
            target, result, error, refresh, changes_state = self.results.get_nowait()
        except Empty:
            pass
        else:
            self._set_busy(False)
            self._load_status(refresh_server=refresh)
            self.code.clear()
            if changes_state:
                self._clear_diagnostics()
            if target is not None and not error:
                self._feedback("")
                target(result)
            else:
                self._feedback(result, error=error)

        if self.checking and self.isVisible() and not self.busy and QApplication.activeModalWidget() is None:
            try:
                profile, manual, update = self.update_results.get_nowait()
            except Empty:
                return
            self.checking = False
            self.update_button.setEnabled(True)
            if not self.can_manage or self.profile != profile:
                return
            if isinstance(update, Update):
                self._offer_update(update, manual=manual)
            elif manual:
                self._feedback(update or "Psycode Agent ya está actualizado.", error=bool(update))

    def _confirm(self, title, message, accept, *, danger=False):
        dialog = QMessageBox(self)
        dialog.setWindowTitle(title)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(message)
        approve = dialog.addButton(accept, QMessageBox.ButtonRole.AcceptRole)
        approve.setObjectName("danger" if danger else "primary")
        cancel = dialog.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        accepted = dialog.clickedButton() is approve
        dialog.deleteLater()
        return accepted

    def _save(self):
        if self._confirm("Aplicar configuración", "El agente se detendrá de forma coordinada para aplicar los cambios.",
                         "Guardar e iniciar"):
            self._work(lambda: apply(self.env_file), "Preparando el inicio en segundo plano…", changes_state=True)

    def _link(self):
        address, code = self.server.text().strip(), self.code.text().strip()
        if not address:
            self._feedback("Introduce la dirección HTTPS del servidor de Psycode.", error=True)
            self.server.setFocus()
            return
        if not code:
            self._feedback("Introduce el código temporal generado en Gestión de PCs.", error=True)
            self.code.setFocus()
            return
        self._work(lambda: apply(self.env_file, address, code), "Vinculando el equipo…")

    def _disconnect(self):
        if self._confirm("Desvincular este PC",
                         "El agente se detendrá y se desactivará su inicio automático en este PC. "
                         "Los datos pendientes se conservarán. Para volver a vincular este box, "
                         "genera un código temporal en Gestión de PCs.", "Desvincular", danger=True):
            def finished(message):
                self._navigate(self.pairing_page)
                self._feedback(message)

            self._work(lambda: unlink(self.env_file), "Deteniendo y desvinculando el equipo…",
                       target=finished, refresh_server=True)

    def _recover(self):
        self._work(lambda: apply(self.env_file, recover=True), "Recuperando la vinculación…",
                   refresh_server=True)

    def _pause(self):
        if self._confirm("Pausar agente", "El inicio automático quedará en pausa hasta Guardar e iniciar.",
                         "Pausar agente"):
            def stop():
                maintenance(self.env_file, "pause")
                return "Agente detenido. Inicio automático en pausa."

            self._work(stop, "Solicitando la detención coordinada…", changes_state=True)

    def _migrate(self):
        path, _ = QFileDialog.getOpenFileName(self, "Configuración privada de la instalación anterior")
        if path and self._confirm("Importar instalación", "El agente anterior se detendrá de forma coordinada. "
                                  "Sus datos se conservarán en la carpeta actual.", "Importar"):
            def finished(message):
                self._navigate(self.pairing_page)
                self._feedback(message)

            self._work(lambda: import_legacy(self.env_file, Path(path)), "Importando la instalación…",
                       target=finished, refresh_server=True)

    def _change_audio(self):
        def inspect():
            name, endpoint_id = microphone_preference(self.env_file, read_settings(self.env_file))
            return name, endpoint_id, microphone_status(name, endpoint_id=endpoint_id)

        self._work(inspect, "Buscando micrófonos…", target=self._choose_audio)

    def _choose_audio(self, inventory):
        name, endpoint_id, result = inventory
        if result["state"] == "MICROPHONE_UNAVAILABLE":
            self._feedback("No se pudo enumerar los micrófonos. Ejecuta el diagnóstico.", error=True)
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Micrófono de la sala")
        preferred_width = 450
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.setSpacing(12)
        layout.addWidget(label("Micrófono de la sala", "sectionTitle", wrap=True))
        layout.addWidget(label("La selección se guardará en este PC y el agente se reiniciará.", "muted", wrap=True))
        if name:
            layout.addWidget(label(f"Micrófono configurado: {result.get('selected') or name}", "muted", wrap=True))
        devices = [device for device in result["devices"] if device.get("endpoint_id")]
        if not devices:
            layout.addWidget(label("Windows no identificó entradas para fijar. Comprueba la conexión del micrófono.",
                                   "muted", wrap=True))
        combo = QComboBox()
        combo.setAccessibleName("Entrada de audio")
        combo.setMinimumHeight(38)
        combo.setSizePolicy(QSizePolicy.Policy.Ignored, combo.sizePolicy().verticalPolicy())
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setPlaceholderText("Selecciona un micrófono")
        combo.view().setTextElideMode(Qt.TextElideMode.ElideRight)
        combo.addItem("Predeterminado de Windows", ("", ""))
        current = -1 if name or endpoint_id else 0
        names = [device["name"] for device in devices]
        for device in devices:
            device_name, device_id = device["name"], device["endpoint_id"]
            unique = names.count(device_name) == 1
            title = device_name if unique else f"{device_name} (entrada {device['index']})"
            combo.addItem(title, (device_name, device_id))
            combo.setItemData(combo.count() - 1, title, Qt.ItemDataRole.ToolTipRole)
            if (device_id == endpoint_id if endpoint_id else unique and device_name == name):
                current = combo.count() - 1
        combo.setCurrentIndex(current)
        combo.setToolTip(combo.currentText())
        combo.currentTextChanged.connect(combo.setToolTip)
        layout.addWidget(combo)
        actions = QHBoxLayout()
        actions.addStretch(1)
        actions.addWidget(button("Cancelar", dialog.reject))
        save = button("Guardar micrófono", dialog.accept, style="primary")
        save.setEnabled(current >= 0)
        combo.currentIndexChanged.connect(lambda index: save.setEnabled(index >= 0))
        actions.addWidget(save)
        layout.addLayout(actions)
        margins = layout.contentsMargins()
        if actions.minimumSize().width() > preferred_width - margins.left() - margins.right():
            actions.setDirection(QBoxLayout.Direction.TopToBottom)
        dialog.resize(preferred_width, layout.totalHeightForWidth(preferred_width))
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        selected = combo.currentData()
        dialog.deleteLater()
        if accepted and selected is not None:
            selected_name, selected_id = selected
            if (selected_name, selected_id) == (name, endpoint_id):
                self._feedback("La entrada de audio seleccionada ya está configurada.")
            else:
                self._work(lambda: apply(self.env_file, audio_input=selected_name, audio_input_id=selected_id),
                           "Guardando el micrófono de la sala…", changes_state=True)

    def _test_audio(self, scenario):
        if self.busy:
            return
        self.busy = True
        try:
            show_audio_player(self, self.env_file, scenario)
        finally:
            self.busy = False

    def _choose_recording_folder(self):
        initial = str(self.recording_folder.parent) if self.recording_folder else ""
        directory = QFileDialog.getExistingDirectory(self, "Seleccionar carpeta de grabaciones", initial)
        if directory:
            self._save_recording_folder(Path(directory))

    def _save_recording_folder(self, directory):
        self._work(lambda: configure_recording_folder(self.env_file, directory),
                   "Guardando la configuración de grabaciones…", changes_state=True)

    def _clear_diagnostics(self):
        while self.diagnostic_grid.count():
            self.diagnostic_grid.takeAt(0).widget().deleteLater()
        self.diagnostic_hint.show()

    def _diagnose(self):
        self._work(lambda: diagnostic_sections(self.env_file), "Comprobando el equipo…",
                   target=self._show_diagnostics)

    def _show_diagnostics(self, sections):
        self._clear_diagnostics()
        self.diagnostic_hint.hide()
        for title, lines in sections:
            panel, layout = card(title, style="detailCard", margin=12)
            for line in lines:
                layout.addWidget(label(line, "muted", wrap=True, selectable=True))
            self.diagnostic_grid.addWidget(panel, self.diagnostic_grid.count(), 0)
        self._arrange_diagnostics()
        self.support_page.verticalScrollBar().setValue(0)
        self._feedback("Diagnóstico completado.")

    def _check_updates(self, *, manual=False):
        if self.checking or not self.can_manage or self.busy:
            return
        self.checking = True
        self.update_button.setEnabled(False)
        profile = self.profile
        if manual:
            self._feedback("Buscando una nueva versión en Psycode…")

        def execute():
            try:
                with httpx.Client(timeout=8) as client:
                    result = check_for_update(self.env_file, self.release, client)
            except UpdateError as exc:
                result = str(exc)
            except Exception:
                result = "No se pudo comprobar si hay una actualización. Vuelve a intentarlo."
            self.update_results.put((profile, manual, result))

        Thread(target=execute, daemon=True).start()

    def _offer_update(self, update, *, manual):
        if not self._confirm("Nueva actualización", f"Psycode Agent {update.version} está disponible. "
                             "El asistente se cerrará para instalarla. Si hay una captura en curso, "
                             "la instalación se aplazará.", "Actualizar"):
            if manual:
                self._feedback(f"La versión {update.version} sigue disponible en Psycode.")
            return

        def download():
            with httpx.Client(timeout=15) as client:
                return download_update(self.env_file, update, client)

        def finish(path):
            self.on_update(path)
            if self.tray is not None:
                QApplication.quit()
            else:
                self.close()

        self._navigate(self.support_page)
        self._work(download, "Descargando y verificando el instalador de Psycode…", target=finish)

    def _arrange_tools(self, columns):
        self.tool_columns = columns
        side_by_side = columns == 2
        self.tools.setDirection(QBoxLayout.Direction.LeftToRight if side_by_side
                                else QBoxLayout.Direction.TopToBottom)
        for index in range(self.tools.count()):
            self.tools.setStretch(index, int(side_by_side))

    def _arrange_diagnostics(self):
        grid = self.diagnostic_grid
        cards = [grid.itemAt(index).widget() for index in range(grid.count())]
        columns = self.tool_columns
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, columns - 1)
        for index, widget in enumerate(cards):
            span = columns - index % columns if index == len(cards) - 1 else 1
            grid.addWidget(widget, index // columns, index % columns, 1, span, Qt.AlignmentFlag.AlignTop)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = event.size().width()
        self.sidebar.setFixedWidth(145 if width < 640 else 190)
        gutter = 18 if width < 850 else 30
        self.support_page.widget().layout().setContentsMargins(gutter, 29, gutter, 23)
        columns = 1 if width < 805 else 2
        if columns != self.tool_columns:
            self._arrange_tools(columns)
            self._arrange_diagnostics()
        direction = QBoxLayout.Direction.TopToBottom if width < 700 else QBoxLayout.Direction.LeftToRight
        self.diagnostic_header.setDirection(direction)

    def closeEvent(self, event):
        if self.busy:
            event.ignore()
        elif self.tray is not None and QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()
            self.hide()
            event.ignore()
        else:
            self.timer.stop()
            self.capture_timer.stop()
            super().closeEvent(event)
