"""Componentes visuales compartidos por el asistente y el reproductor."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QPushButton, QSizePolicy, QVBoxLayout

STYLESHEET = """
QWidget { color: #173632; }
QWidget#window, QWidget#page, QDialog, QMessageBox, QInputDialog { background: #f4f7f5; }
QFrame#sidebar { background: #12332f; }
QLabel#brandMark {
    background: #d4edab; color: #163e33; border-radius: 11px;
    font-size: 22px; font-weight: 700;
}
QLabel#brand { color: #f7fff9; font-size: 19px; font-weight: 700; }
QLabel#sidebarMeta { color: #b5cac1; font-size: 12px; }
QLabel#captureStatus { color: #d8e0e0; font-size: 12px; font-weight: 700; }
QLabel#captureStatus[tone="recording"] { color: #a8e6b1; }
QLabel#captureStatus[tone="error"] { color: #ffb4b9; }
QLabel#captureStatus[tone="waiting"] { color: #f9d495; }
QFrame#sidebarRule { background: #31514a; }
QLabel#pageTitle { font-size: 33px; font-weight: 700; }
QLabel#sectionTitle { font-size: 19px; font-weight: 700; }
QLabel#cardTitle { font-size: 15px; font-weight: 700; }
QLabel#muted { color: #49635c; }
QLabel#fieldLabel { font-weight: 600; }
QLabel#badge {
    color: #28574a; background: #e5efe9; border: 1px solid #d5e5dc;
    border-radius: 13px; padding: 5px 11px; font-size: 12px; font-weight: 700;
}
QLabel#badge[tone="linked"] { color: #285333; background: #e8f3dc; border-color: #d4e7c5; }
QLabel#badge[tone="attention"] { color: #744c1a; background: #fff1d8; border-color: #f3dfb9; }
QFrame#card { background: #ffffff; border: 1px solid #dce6df; border-radius: 13px; }
QFrame#detailCard { background: #f3f7f4; border: 1px solid #e3ebe5; border-radius: 9px; }
QFrame#identity {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #17453d, stop:1 #236050);
    border-radius: 13px;
}
QLabel#identityTitle { color: #ffffff; font-size: 34px; font-weight: 700; }
QLabel#identityLabel { color: #d4edab; font-weight: 700; }
QLabel#identityText { color: #f4fff9; }
QLabel#feedback {
    color: #244c41; background: #e7f0ea; border: 1px solid #d8e6dd;
    border-radius: 8px; padding: 10px 13px;
}
QLabel#feedback[error="true"] { color: #862c33; background: #fbefed; border-color: #f0d7d3; }
QLineEdit, QPlainTextEdit {
    color: #173632; background: #fbfdfb; border: 1px solid #c2d3c9;
    border-radius: 8px; padding: 9px 11px; selection-background-color: #296956;
}
QLineEdit:focus, QPlainTextEdit:focus { border-color: #38886e; }
QLineEdit[readOnly="true"] { color: #49635c; background: #eff4f0; }
QPushButton {
    background: #ffffff; border: 1px solid #c7d8cf; border-radius: 8px;
    padding: 8px 13px; min-height: 18px; font-weight: 600;
}
QPushButton:hover { background: #edf5ef; border-color: #9abdad; }
QPushButton:pressed { background: #ddece3; }
QPushButton:focus { border: 1px solid #2a846a; }
QPushButton#primary { background: #23614f; color: white; border-color: #23614f; }
QPushButton#primary:hover { background: #174b3c; border-color: #174b3c; }
QPushButton#primary:pressed { background: #123b30; }
QPushButton#primary:focus { border: 2px solid #8ab8a2; padding: 7px 12px; }
QPushButton#danger { color: #923e43; border-color: #e7caca; }
QPushButton#danger:hover { background: #fbefed; border-color: #c58a8c; }
QPushButton#danger:pressed { background: #f6ddda; }
QPushButton#nav {
    color: #e4efe9; background: transparent; border-color: transparent;
    text-align: left; padding: 10px 14px;
}
QPushButton#nav:hover { background: #224940; }
QPushButton#nav:focus { border-color: #a9cd94; }
QPushButton#nav:checked { color: #15362d; background: #d4edab; }
QPushButton:disabled, QPushButton#primary:disabled, QPushButton#danger:disabled {
    color: #5a7067; background: #eaf0ec; border-color: #dce6df;
}
QPushButton#nav:disabled { color: #9bb5a9; background: transparent; border-color: transparent; }
QPushButton#nav:checked:disabled { color: #d9e9de; background: #31554c; }
QPushButton::menu-indicator { subcontrol-origin: padding; subcontrol-position: center right; right: 8px; }
QPushButton#audioMenu { padding-right: 26px; }
QMenu { color: #173632; background: white; border: 1px solid #c7d8cf; padding: 4px; }
QMenu::item { padding: 8px 16px; }
QMenu::item:selected { background: #e4efe7; }
QProgressBar {
    border: none; border-radius: 2px; background: #dae7df; min-height: 4px; max-height: 4px;
}
QProgressBar::chunk { background: #307f66; border-radius: 2px; }
QSlider::groove:horizontal { height: 5px; background: #d7e5dd; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #307f66; border-radius: 2px; }
QSlider::handle:horizontal {
    width: 15px; background: #23614f; border-radius: 7px; margin: -5px 0;
}
QSlider:focus::handle:horizontal { background: #102e28; }
QScrollArea { border: none; background: #f4f7f5; }
QScrollBar:vertical { width: 10px; background: #e9efeb; }
QScrollBar::handle:vertical { min-height: 26px; border-radius: 4px; background: #b5c9bd; }
QScrollBar::handle:vertical:hover { background: #86a995; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }
"""


def application():
    existing = QApplication.instance()
    if existing is not None:
        return existing
    app = QApplication([])
    app.setApplicationName("Psycode Agent")
    app.setStyle("Fusion")
    font = QFont()
    font.setFamilies(["Segoe UI", "Inter", "Helvetica Neue", "Arial"])
    font.setPixelSize(14)
    app.setFont(font)
    app.setStyleSheet(STYLESHEET)
    return app


def label(text="", style="", *, wrap=False, selectable=False):
    widget = QLabel(text)
    widget.setObjectName(style)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(wrap)
    if selectable:
        widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    if wrap:
        policy = widget.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        widget.setSizePolicy(policy)
    return widget


def button(text, callback=None, *, style=""):
    widget = QPushButton(text)
    widget.setObjectName(style)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if callback is not None:
        widget.clicked.connect(callback)
    return widget


def card(title="", *, style="card", margin=18):
    panel = QFrame()
    panel.setObjectName(style)
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(margin, margin, margin, margin)
    layout.setSpacing(8)
    if title:
        layout.addWidget(label(title, "cardTitle", wrap=True))
    return panel, layout


def restyle(widget, name, value):
    widget.setProperty(name, value)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
