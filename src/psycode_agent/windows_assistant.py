"""Asistente local de configuración y operación para Windows."""

from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from queue import Empty, Queue
import sys
import threading

import httpx

from .audio_test import SCENARIOS
from .microphone import microphone_status
from .microphone_preferences import microphone_preference
from .windows_demo_player import show_audio_player
from .pairing import PairingError
from .settings_file import read_settings
from .windows_install import (
    _pending, _retained_box, apply, configure_smile, diagnose, import_legacy, maintenance, unlink,
)
from .windows_updates import (
    Update, UpdateError, UpdateUnavailable, check_for_update, download_update, installed_for_updates, start_update,
)


@contextmanager
def assistant_lock():
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateMutexW
    create.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    handle = create(None, False, r"Local\PsycodeAgent.Assistant")
    error = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError(error)
    try:
        yield error != 183  # ERROR_ALREADY_EXISTS
    finally:
        close(handle)


def launch(env_file):
    installer = None

    def install(path):
        nonlocal installer
        installer = path

    with assistant_lock() as first:
        if first:
            callback = install if installed_for_updates(sys.executable) else None
            create_window(env_file, on_update=callback).mainloop()
    if installer is not None:
        try:
            start_update(installer, sys.executable)
        except OSError:
            from tkinter import messagebox
            messagebox.showerror("Actualización de Psycode Agent",
                                 "Windows no pudo abrir el instalador. Reabre Psycode Agent y vuelve a intentarlo.")


def _theme(ttk, window):
    style = ttk.Style(window)
    style.theme_use("clam")
    style.configure(".", font=("Segoe UI", 10), foreground="#182640")
    style.configure("TFrame", background="#FFFFFF")
    style.configure("Canvas.TFrame", background="#EEF2F8")
    style.configure("TLabel", background="#FFFFFF")
    style.configure("Hero.TFrame", background="#142443")
    style.configure("Brand.TLabel", background="#142443", foreground="#B6D2FF", font=("Segoe UI", 10, "bold"))
    style.configure("Hero.TLabel", background="#142443", foreground="#FFFFFF", font=("Segoe UI", 25, "bold"))
    style.configure("Version.TLabel", background="#233958", foreground="#E1EBFC", padding=(9, 4))
    style.configure("Title.TLabel", font=("Segoe UI", 17, "bold"))
    style.configure("Muted.TLabel", foreground="#475873")
    style.configure("Badge.TLabel", background="#E6EEFF", foreground="#20478A", padding=(10, 5),
                    font=("Segoe UI", 10, "bold"))
    style.configure("TEntry", padding=8, fieldbackground="#F8FAFE", bordercolor="#A9B8D0")
    style.map("TEntry", bordercolor=[("focus", "#2B5AC2")])
    style.configure("TNotebook", background="#EEF2F8", borderwidth=0, tabmargins=(0, 0, 0, 8))
    style.configure("TNotebook.Tab", padding=(17, 9), background="#E0E7F3", borderwidth=0)
    style.map("TNotebook.Tab", background=[("selected", "#FFFFFF"), ("active", "#E8EEFA")])
    style.configure("TButton", padding=(13, 8), background="#E6EEFF", foreground="#183E81", borderwidth=0)
    style.map("TButton", background=[("active", "#D2E1FF")], foreground=[("disabled", "#66758A")])
    style.configure("Primary.TButton", background="#2854B8", foreground="#FFFFFF", font=("Segoe UI", 10, "bold"))
    style.map("Primary.TButton", background=[("disabled", "#E0E7F3"), ("active", "#1F469F")],
              foreground=[("disabled", "#546681")])
    style.configure("Horizontal.TProgressbar", background="#2854B8", troughcolor="#E0E7F3", borderwidth=0)


def create_window(env_file, *, on_update=None):
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk

    window = tk.Tk()
    release = version("psycode-agent")
    window.title(f"Psycode Agent · {release}")
    window.geometry("780x650")
    window.minsize(710, 615)
    try:
        window.iconbitmap(str(Path(__file__).with_name("psycode.ico")))
    except tk.TclError:
        pass
    _theme(ttk, window)

    hero = ttk.Frame(window, style="Hero.TFrame", padding=(28, 20))
    hero.pack(fill="x")
    ttk.Label(hero, text="PSYCODE AGENT  /  WINDOWS", style="Brand.TLabel").pack(anchor="w")
    ttk.Label(hero, text=f"v{release}", style="Version.TLabel").pack(side="right", anchor="ne")
    ttk.Label(hero, text="Configuración del equipo", style="Hero.TLabel").pack(anchor="w", pady=(2, 0))

    body = ttk.Frame(window, style="Canvas.TFrame", padding=(24, 16, 24, 14))
    body.pack(fill="both", expand=True)
    tabs = ttk.Notebook(body)
    tabs.pack(fill="both", expand=True)
    tabs.enable_traversal()
    setup = ttk.Frame(tabs, padding=(22, 16))
    support = ttk.Frame(tabs, padding=(22, 16))
    tabs.add(setup, text="Vinculación", underline=0)
    tabs.add(support, text="Soporte", underline=0)

    status = tk.StringVar()
    feedback = tk.StringVar()
    server = tk.StringVar()
    code = tk.StringVar()
    pairing_help = tk.StringVar()
    linked = False
    recoverable = False
    unreadable = False
    smile_source = ""
    controls = []

    def load_status(*, refresh_server=False):
        nonlocal linked, recoverable, unreadable, smile_source
        try:
            current = read_settings(env_file)
            unreadable = False
        except (OSError, ValueError):
            current = {}
            unreadable = True
        linked = bool(current.get("PSYCODE_AGENT_TOKEN"))
        smile_source = current.get("SMILE_SOURCE") or ""
        recoverable = _pending(env_file)
        retained = _retained_box(current)
        if refresh_server or linked or retained:
            server.set(current.get("PSYCODE_INTERNAL_BASE_URL") or "")
        if retained:
            pairing_help.set(f"Genera un código temporal para {retained} en Gestión de PCs.")
        else:
            pairing_help.set("Genera un código temporal para esta sala en Gestión de PCs. "
                             "Introduce la dirección HTTPS de Psycode y el código de 5 caracteres.")
        server_entry.state(["readonly" if retained else "!readonly"])
        if unreadable:
            status.set("Configuración protegida")
            feedback.set("Abre el asistente con la cuenta de Windows que configuró el agente.")
            view = None
        elif recoverable:
            status.set("Vinculación pendiente de recuperar")
            view = recovery_view
        elif linked:
            status.set(f"Vinculado localmente   ·   {current.get('BOX_ID') or 'box pendiente'}")
            view = linked_view
        else:
            status.set("Equipo sin vincular")
            view = pairing_view
        for panel in (pairing_view, linked_view, recovery_view):
            if panel is view:
                panel.pack(fill="x")
            else:
                panel.pack_forget()
        update_controls()

    def button(parent, title, callback, *, primary=False):
        widget = ttk.Button(parent, text=title, command=callback, style="Primary.TButton" if primary else "TButton")
        widget.pack(side="left", padx=(0, 8))
        controls.append(widget)
        return widget

    ttk.Label(setup, textvariable=status, style="Badge.TLabel").pack(anchor="w")
    setup_content = ttk.Frame(setup)
    setup_content.pack(fill="x", pady=(12, 8))

    pairing_view = ttk.Frame(setup_content)
    ttk.Label(pairing_view, text="Vincula este PC a Psycode", style="Title.TLabel").pack(anchor="w", pady=(0, 2))
    ttk.Label(pairing_view, textvariable=pairing_help, style="Muted.TLabel", wraplength=600).pack(anchor="w", pady=(0, 10))
    ttk.Label(pairing_view, text="Servidor HTTPS").pack(anchor="w")
    server_entry = ttk.Entry(pairing_view, textvariable=server)
    server_entry.pack(fill="x", pady=(3, 9))
    ttk.Label(pairing_view, text="Código temporal").pack(anchor="w")
    code_entry = ttk.Entry(pairing_view, textvariable=code, show="•")
    code_entry.pack(fill="x", pady=(3, 9))
    controls.extend((server_entry, code_entry))
    pairing_actions = ttk.Frame(pairing_view)
    pairing_actions.pack(fill="x", pady=(3, 6))
    ttk.Label(pairing_view, text="Al vincular, el agente comenzará a funcionar en segundo plano.",
              style="Muted.TLabel", wraplength=600).pack(anchor="w")

    linked_view = ttk.Frame(setup_content)
    ttk.Label(linked_view, text="Servidor de Psycode").pack(anchor="w")
    ttk.Label(linked_view, textvariable=server, style="Muted.TLabel", wraplength=600).pack(anchor="w", pady=(2, 14))
    ttk.Label(linked_view, text="Inicio del agente", style="Title.TLabel").pack(anchor="w", pady=(0, 2))
    ttk.Label(linked_view,
              text="Guardar e iniciar aplica la configuración y deja el agente en segundo plano. "
                   "Puedes cerrar el asistente. El agente volverá a iniciarse al entrar en esta cuenta de Windows.",
              style="Muted.TLabel", wraplength=600).pack(anchor="w", pady=(0, 10))
    linked_actions = ttk.Frame(linked_view)
    linked_actions.pack(fill="x", pady=(0, 8))
    ttk.Label(linked_view, text="Comprueba en Gestión de PCs que el box aparezca conectado.",
              style="Muted.TLabel", wraplength=600).pack(anchor="w")

    recovery_view = ttk.Frame(setup_content)
    ttk.Label(recovery_view, text="Continúa la vinculación anterior con el código ya guardado.",
              style="Muted.TLabel", wraplength=600).pack(anchor="w", pady=(0, 8))
    recovery_actions = ttk.Frame(recovery_view)
    recovery_actions.pack(fill="x")

    ttk.Label(setup, textvariable=feedback, style="Muted.TLabel", wraplength=580).pack(anchor="w")

    ttk.Label(support, text="Diagnóstico y mantenimiento", style="Title.TLabel").pack(anchor="w")
    ttk.Label(support, text="Comprueba el estado del equipo o pausa su inicio automático.",
              style="Muted.TLabel").pack(anchor="w", pady=(2, 12))
    report_frame = ttk.Frame(support)
    report_frame.pack(fill="both", expand=True, pady=(0, 12))
    scrollbar = ttk.Scrollbar(report_frame)
    scrollbar.pack(side="right", fill="y")
    report = tk.Text(report_frame, height=8, wrap="word", font=("Segoe UI", 10), padx=13, pady=10,
                     background="#F1F5FC", foreground="#253956", relief="flat", highlightthickness=0,
                     spacing3=5, yscrollcommand=scrollbar.set)
    report.pack(side="left", fill="both", expand=True)
    scrollbar.config(command=report.yview)

    def show_report(message):
        report.config(state="normal")
        report.delete("1.0", "end")
        report.insert("1.0", message)
        report.config(state="disabled")

    show_report("Ejecuta el diagnóstico para comprobar el inicio automático, el micrófono y la protección de los datos.")
    support_actions = ttk.Frame(support)
    support_actions.pack(fill="x")
    audio_test_actions = ttk.Frame(support)
    audio_test_actions.pack(fill="x", pady=(8, 0))
    setup_tools = ttk.Frame(support)
    setup_tools.pack(fill="x", pady=(8, 0))
    progress = ttk.Progressbar(body, mode="indeterminate")
    progress.pack(fill="x", pady=(12, 4))

    results = Queue()
    busy = False
    update_results = Queue()
    checking = False
    report_update_check = False
    update_button = None

    def update_controls():
        for widget in controls:
            widget.state(["disabled" if busy else "!disabled"])
        if update_button is not None:
            update_button.state(["disabled" if busy or checking else "!disabled"])
        if not busy:
            import_button.state(["disabled" if linked or recoverable or unreadable or env_file.exists() else "!disabled"])
            for widget in (audio_button, smile_button, audio_test_button):
                widget.state(["!disabled" if linked and not recoverable and not unreadable else "disabled"])

    def work(callback, target, message, *, refresh_server=False, progress_target=None):
        nonlocal busy
        if busy:
            return
        busy = True
        (progress_target or target)(message)
        update_controls()
        progress.start(13)

        def execute():
            try:
                result = callback()
            except (PairingError, UpdateError) as exc:
                result = str(exc)
            except Exception:
                result = "No se completó la operación. Vuelve a intentarlo o ejecuta el diagnóstico desde Soporte."
            results.put((target, result, refresh_server))

        threading.Thread(target=execute, daemon=True).start()

    def save():
        if not messagebox.askokcancel(
                "Aplicar configuración", "El agente se detendrá de forma coordinada para aplicar los cambios.",
                parent=window):
            return
        work(lambda: apply(env_file), feedback.set, "Preparando el inicio en segundo plano…")

    def link():
        address, temporary = server.get().strip(), code.get().strip()
        work(lambda: apply(env_file, address, temporary), feedback.set, "Vinculando el equipo…")

    def disconnect():
        if messagebox.askokcancel(
                "Desvincular este PC",
                "El agente se detendrá y se desactivará su inicio automático en este PC. "
                "Los datos pendientes se conservarán. Para volver a vincular este box, "
                "genera un código temporal en Gestión de PCs.",
                parent=window):
            work(lambda: unlink(env_file), feedback.set, "Deteniendo y desvinculando el equipo…", refresh_server=True)

    def recover():
        work(lambda: apply(env_file, recover=True), feedback.set, "Recuperando la vinculación…",
             refresh_server=True)

    def pause():
        if messagebox.askokcancel("Pausar agente", "El inicio automático quedará en pausa hasta Guardar e iniciar.",
                                  parent=window):
            def stop():
                maintenance(env_file, "pause")
                return "Agente detenido. Inicio automático en pausa."
            work(stop, show_report, "Solicitando la detención coordinada…")

    def migrate():
        path = filedialog.askopenfilename(parent=window, title="Configuración privada de la instalación anterior")
        if path and messagebox.askokcancel("Importar instalación", "El agente anterior se detendrá de forma coordinada. "
                                            "Sus datos se conservarán en la carpeta actual.", parent=window):
            work(lambda: import_legacy(env_file, Path(path)), show_report, "Importando la instalación…",
                 refresh_server=True)

    def change_audio():
        def inspect():
            name, endpoint_id = microphone_preference(env_file, read_settings(env_file))
            return name, endpoint_id, microphone_status(name, endpoint_id=endpoint_id)

        def choose(inventory):
            if isinstance(inventory, str):
                show_report(inventory)
                return
            name, endpoint_id, result = inventory
            if result["state"] == "MICROPHONE_UNAVAILABLE":
                show_report("No se pudo enumerar los micrófonos. Ejecuta el diagnóstico.")
                return
            devices = [device for device in result["devices"] if device.get("endpoint_id")]
            names = [device["name"] for device in devices]
            choices = ["Predeterminado de Windows"]
            inputs = [("", "")]
            current = 0 if not (name or endpoint_id) else -1
            for device in devices:
                label = device["name"]
                if names.count(label) > 1:
                    label += f" (entrada {device['index']})"
                choices.append(label)
                inputs.append((device["name"], device["endpoint_id"]))
                if (device["endpoint_id"] == endpoint_id if endpoint_id
                        else device["name"] == name and names.count(name) == 1):
                    current = len(inputs) - 1
            selected = None

            class InputDialog(simpledialog.Dialog):
                def body(self, parent):
                    ttk.Label(parent, text="La selección se guardará en este PC y el agente se reiniciará.").pack()
                    if name:
                        ttk.Label(parent, text=f"Micrófono configurado: {result.get('selected') or name}",
                                  wraplength=490).pack(anchor="w")
                    if not devices:
                        ttk.Label(parent, text="Windows no identificó entradas para fijar. Comprueba la conexión del micrófono.",
                                  wraplength=490).pack(anchor="w")
                    self.combo = ttk.Combobox(parent, values=choices, state="readonly", width=65)
                    self.combo.pack(fill="x", pady=8)
                    if current >= 0:
                        self.combo.current(current)
                    return self.combo

                def validate(self):
                    return self.combo.current() >= 0

                def apply(self):
                    nonlocal selected
                    selected = inputs[self.combo.current()]

            InputDialog(window, title="Micrófono de la sala")
            if selected is not None and selected != (name, endpoint_id):
                selected_name, selected_id = selected
                work(lambda: apply(env_file, audio_input=selected_name, audio_input_id=selected_id),
                     show_report, "Guardando el micrófono de la sala…")

        work(inspect, choose, "Buscando micrófonos…", progress_target=show_report)

    def test_audio(scenario):
        nonlocal busy
        if busy:
            return
        busy = True
        update_controls()
        try:
            show_audio_player(window, env_file, scenario)
        finally:
            busy = False
            update_controls()

    def import_smile():
        path = filedialog.askopenfilename(parent=window, title="Archivo privado de la cuenta Smile")
        if not path:
            return
        source = simpledialog.askstring(
            "Colector Smile", "Indica la fuente asignada a este colector. Al importar, el agente se reiniciará.",
            initialvalue=smile_source, parent=window,
        )
        if source and source.strip():
            work(lambda: configure_smile(env_file, Path(path), source.strip()), show_report, "Importando el perfil Smile…")

    def check_updates(*, manual=False):
        nonlocal checking, report_update_check
        if checking:
            return
        checking = True
        report_update_check = manual
        if manual:
            show_report("Buscando una nueva versión en Psycode…")
        update_controls()

        def execute():
            try:
                with httpx.Client(timeout=8) as client:
                    result = check_for_update(env_file, release, client)
            except UpdateError as exc:
                result = str(exc)
            except Exception:
                result = "No se pudo comprobar si hay una actualización. Vuelve a intentarlo."
            update_results.put(result)

        threading.Thread(target=execute, daemon=True).start()

    def offer_update(update):
        if not messagebox.askyesno(
            "Nueva actualización",
            f"Psycode Agent {update.version} está disponible. ¿Quieres actualizar?\n\n"
            "El asistente se cerrará para instalarla. Si hay una captura en curso, la instalación se aplazará.",
            parent=window,
        ):
            if report_update_check:
                show_report(f"La versión {update.version} sigue disponible en Psycode.")
            return

        def download():
            try:
                with httpx.Client(timeout=15) as client:
                    return download_update(env_file, update, client)
            except UpdateUnavailable as exc:
                return exc

        def finish(result):
            if isinstance(result, Path):
                on_update(result)
                window.after_idle(window.destroy)
            elif isinstance(result, UpdateUnavailable):
                show_report(str(result))
            else:
                show_report(result)
                messagebox.showerror("Actualización de Psycode Agent", result, parent=window)

        tabs.select(support)
        work(download, finish, "Descargando y verificando el instalador de Psycode…", progress_target=show_report)

    button(pairing_actions, "Vincular e iniciar", link, primary=True)
    button(linked_actions, "Guardar e iniciar", save, primary=True)
    button(linked_actions, "Desvincular", disconnect)
    button(recovery_actions, "Recuperar vinculación", recover, primary=True)
    button(support_actions, "Ejecutar diagnóstico",
           lambda: work(lambda: diagnose(env_file), show_report, "Comprobando el equipo…"), primary=True)
    button(support_actions, "Pausar agente", pause)
    import_button = button(support_actions, "Importar instalación anterior", migrate)
    audio_test_button = ttk.Menubutton(audio_test_actions, text="Probar conexión con audio")
    menu = tk.Menu(audio_test_button, tearoff=False)
    for scenario, label in SCENARIOS.items():
        menu.add_command(label=label, command=lambda selected=scenario: test_audio(selected))
    audio_test_button.configure(menu=menu)
    audio_test_button.pack(side="left")
    controls.append(audio_test_button)
    ttk.Label(audio_test_actions, text="Envía el audio incluido al servidor.",
              style="Muted.TLabel").pack(side="left", padx=10)
    audio_button = button(setup_tools, "Cambiar micrófono", change_audio)
    smile_button = button(setup_tools, "Importar perfil Smile", import_smile)
    if on_update is not None:
        update_button = button(setup_tools, "Buscar actualización", lambda: check_updates(manual=True))
        window.after_idle(check_updates)

    def poll():
        nonlocal busy, checking
        try:
            target, result, refresh = results.get_nowait()
        except Empty:
            pass
        else:
            busy = False
            progress.stop()
            progress.configure(value=0)
            code.set("")
            target(result)
            load_status(refresh_server=refresh)
        if checking and not busy:
            try:
                update = update_results.get_nowait()
            except Empty:
                pass
            else:
                checking = False
                update_controls()
                if isinstance(update, Update) and linked:
                    offer_update(update)
                elif report_update_check and not isinstance(update, Update):
                    show_report(update or "Psycode Agent ya está actualizado.")
        window.after(100, poll)

    window.protocol("WM_DELETE_WINDOW", lambda: None if busy else window.destroy())
    load_status(refresh_server=True)
    poll()
    return window
