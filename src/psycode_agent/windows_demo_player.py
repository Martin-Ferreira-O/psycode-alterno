"""Controles del reproductor de audio de prueba del asistente Windows."""

from queue import Empty, Queue
from threading import Event, Thread
from time import monotonic

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import QBoxLayout, QDialog, QHBoxLayout, QPlainTextEdit, QSlider, QVBoxLayout

from .audio_test import AudioTestError, MAX_SECONDS, SCENARIOS, run_audio_test
from .windows_ui import button, card, label

MARKERS = {
    "neutral": [(35, "Pedido en la cafetería"), (192, "Preferencias de café")],
    "alerta": [(51, "Inicio de la consulta"), (420, "Expresión de malestar e ideación")],
}


def _timecode(seconds):
    seconds = int(seconds)
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


class AudioPlayer(QDialog):
    def __init__(self, parent, env_file, scenario):
        super().__init__(parent)
        self.env_file = env_file
        self.scenario = scenario
        self.messages = Queue()
        self.stop = None
        self.start_at = 0
        self.clock_start = None
        self.next_position = None
        self.closing = False

        self.setWindowTitle(f"Prueba de audio · {SCENARIOS[scenario]}")
        self.setMinimumWidth(460)
        body = QVBoxLayout(self)
        body.setContentsMargins(23, 20, 23, 20)
        body.setSpacing(12)
        body.addWidget(label(SCENARIOS[scenario], "pageTitle", wrap=True))

        controls, layout = card()
        body.addWidget(controls)
        timeline = QHBoxLayout()
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setAccessibleName("Posición del audio")
        self.slider.setRange(0, MAX_SECONDS)
        self.slider.setPageStep(10)
        self.slider.actionTriggered.connect(self._slider_action)
        self.slider.sliderReleased.connect(lambda: self.seek(self.slider.value()))
        self.slider.valueChanged.connect(self._set_time)
        timeline.addWidget(self.slider, 1)
        self.elapsed = label()
        self._set_time(0)
        timeline.addWidget(self.elapsed)
        layout.addLayout(timeline)

        actions = QHBoxLayout()
        self.play_button = button("Reproducir", lambda: self.start(self.slider.value()), style="primary")
        self.stop_button = button("Parar", self.stop_clicked)
        actions.addWidget(self.play_button)
        actions.addWidget(self.stop_button)
        actions.addStretch(1)
        actions.addWidget(button("Cerrar", self.reject))
        layout.addLayout(actions)

        layout.addWidget(label("Momentos destacados", "fieldLabel"))
        self.markers = QHBoxLayout()
        for seconds, title in MARKERS[scenario]:
            self.markers.addWidget(button(f"{_timecode(seconds)} · {title}",
                                          lambda checked=False, point=seconds: self.seek(point, play=True)),
                                   alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addLayout(self.markers)
        self.playback_status = label("", "muted", wrap=True)
        layout.addWidget(self.playback_status)

        body.addWidget(label("Resultado del servidor", "cardTitle"))
        self.report = QPlainTextEdit()
        self.report.setMinimumHeight(65)
        self.report.setReadOnly(True)
        self.report.setAccessibleName("Resultado del servidor")
        body.addWidget(self.report, 1)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(80)
        self.start(0)
        available = self.screen().availableGeometry().size() - QSize(24, 56)
        self.resize(QSize(690, 475).boundedTo(available))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        direction = (QBoxLayout.Direction.TopToBottom if event.size().width() < 610
                     else QBoxLayout.Direction.LeftToRight)
        self.markers.setDirection(direction)

    def _set_time(self, position):
        self.elapsed.setText(f"{_timecode(position)} / {_timecode(MAX_SECONDS)}")

    def _slider_action(self, _):
        if not self.slider.isSliderDown():
            self.seek(self.slider.sliderPosition())

    def show_report(self, text):
        scroll = self.report.verticalScrollBar()
        position = scroll.value()
        self.report.setPlainText(text)
        scroll.setValue(position)

    def position_at_clock(self):
        if self.clock_start is not None:
            return min(MAX_SECONDS, int(self.start_at + monotonic() - self.clock_start))
        return self.slider.value()

    def start(self, position):
        if self.stop is not None or self.closing:
            return
        self.start_at = position if position < MAX_SECONDS else 0
        self.slider.setValue(self.start_at)
        self.clock_start = None
        cancel = self.stop = Event()
        self.play_button.hide()
        self.stop_button.setEnabled(True)
        self.stop_button.show()
        self.playback_status.setText("Preparando el audio…")
        self.show_report("")
        start_at = self.start_at

        def play():
            try:
                result = run_audio_test(
                    self.env_file, self.scenario, start_at, cancel,
                    lambda text: self.messages.put(("report", text)),
                    lambda clock, audible: self.messages.put(("playing", (clock, audible))),
                )
            except AudioTestError as exc:
                result = str(exc)
            except Exception:
                result = "No se pudo reproducir el audio de prueba."
            self.messages.put(("done", result))

        Thread(target=play, daemon=True).start()

    def interrupt(self):
        if self.stop is not None:
            self.slider.setValue(self.position_at_clock())
            self.clock_start = None
            self.stop.set()
            self.playback_status.setText("Deteniendo la prueba…")
            self.stop_button.setEnabled(False)

    def seek(self, position, *, play=False):
        if self.closing:
            return
        position = min(MAX_SECONDS, max(0, position))
        if self.stop is not None:
            self.next_position = position if position < MAX_SECONDS else None
            self.interrupt()
        elif play and position < MAX_SECONDS:
            self.start(position)
        self.slider.setValue(position)

    def stop_clicked(self):
        self.next_position = None
        self.interrupt()

    def reject(self):
        if self.stop is None:
            self.timer.stop()
            super().reject()
        else:
            self.closing = True
            self.next_position = None
            self.interrupt()

    def poll(self):
        while True:
            try:
                kind, value = self.messages.get_nowait()
            except Empty:
                break
            if kind == "done":
                self.slider.setValue(self.position_at_clock())
                self.stop = self.clock_start = None
                if self.closing:
                    self.reject()
                    return
                self.stop_button.hide()
                self.play_button.show()
                self.playback_status.clear()
                self.show_report(value)
                if self.next_position is not None:
                    position, self.next_position = self.next_position, None
                    self.start(position)
            elif not self.stop.is_set():
                if kind == "playing":
                    self.clock_start, audible = value
                    self.playback_status.setText("Reproduciendo y enviando audio" if audible else
                                                 "Enviando audio · salida de sonido no disponible")
                else:
                    self.show_report(value)
        if not self.slider.isSliderDown() and self.clock_start is not None:
            self.slider.setValue(self.position_at_clock())
            if self.slider.value() >= MAX_SECONDS:
                self.clock_start = None
                self.playback_status.setText("Esperando el resultado del servidor…")


def show_audio_player(parent, env_file, scenario):
    dialog = AudioPlayer(parent, env_file, scenario)
    dialog.exec()
    dialog.deleteLater()
