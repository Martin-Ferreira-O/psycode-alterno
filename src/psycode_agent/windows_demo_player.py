"""Controles del reproductor de audio de prueba del asistente Windows."""

from queue import Empty, Queue
from threading import Event, Thread
from time import monotonic

from .audio_test import AudioTestError, MAX_SECONDS, SCENARIOS, run_audio_test

MARKERS = {
    "neutral": [(35, "Pedido en la cafetería"), (192, "Preferencias de café")],
    "alerta": [(51, "Inicio de la consulta"), (420, "Expresión de malestar e ideación")],
}


def _timecode(seconds):
    seconds = int(seconds)
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def show_audio_player(parent, env_file, scenario):
    import tkinter as tk
    from tkinter import ttk

    dialog = tk.Toplevel(parent)
    dialog.title(f"Prueba de audio · {SCENARIOS[scenario]}")
    dialog.transient(parent)
    dialog.minsize(550, 335)
    body = ttk.Frame(dialog, padding=18)
    body.pack(fill="both", expand=True)
    ttk.Label(body, text=SCENARIOS[scenario], style="Title.TLabel").pack(anchor="w")

    offset = tk.DoubleVar(dialog, value=0)
    elapsed = tk.StringVar(dialog, value="00:00 / 10:00")
    playback_status = tk.StringVar(dialog)
    row = ttk.Frame(body)
    row.pack(fill="x", pady=(10, 0))
    seek_bar = ttk.Scale(row, from_=0, to=MAX_SECONDS, variable=offset)
    seek_bar.pack(side="left", fill="x", expand=True)
    ttk.Label(row, textvariable=elapsed, width=15, anchor="e").pack(side="right")

    actions = ttk.Frame(body)
    actions.pack(fill="x", pady=(8, 0))
    markers = ttk.Frame(body)
    markers.pack(fill="x", pady=8)
    ttk.Label(body, textvariable=playback_status, style="Muted.TLabel", wraplength=510).pack(anchor="w")
    results = ttk.Frame(body)
    results.pack(fill="both", expand=True, pady=(6, 0))
    scroll = ttk.Scrollbar(results)
    scroll.pack(side="right", fill="y")
    report = tk.Text(results, height=7, wrap="word", padx=8, pady=8, yscrollcommand=scroll.set, state="disabled")
    report.pack(side="left", fill="both", expand=True)
    scroll.configure(command=report.yview)

    messages = Queue()
    stop = None
    start_at = 0
    clock_start = None
    next_position = None
    dragging = False
    closing = False

    def show_report(text):
        top = report.index("@0,0") if text else "1.0"
        report.configure(state="normal")
        report.delete("1.0", "end")
        report.insert("1.0", text)
        report.configure(state="disabled")
        report.yview(top)

    def position_at_clock():
        return min(MAX_SECONDS, start_at + monotonic() - clock_start) if clock_start is not None else offset.get()

    def start(position):
        nonlocal start_at, stop, clock_start
        if stop is not None or closing:
            return
        start_at = position if position < MAX_SECONDS else 0
        offset.set(start_at)
        clock_start = None
        cancel = stop = Event()
        play_button.state(["disabled"])
        stop_button.state(["!disabled"])
        playback_status.set("Preparando el audio…")
        show_report("")

        def play():
            try:
                result = run_audio_test(
                    env_file, scenario, start_at, cancel,
                    lambda text: messages.put(("report", text)),
                    lambda clock, audible: messages.put(("playing", (clock, audible))),
                )
            except AudioTestError as exc:
                result = str(exc)
            except Exception:
                result = "No se pudo reproducir el audio de prueba."
            messages.put(("done", result))

        Thread(target=play, daemon=True).start()

    def interrupt():
        nonlocal clock_start
        if stop is not None:
            offset.set(position_at_clock())
            clock_start = None
            stop.set()
            playback_status.set("Deteniendo la prueba…")
            stop_button.state(["disabled"])

    def seek(position, *, play=False):
        nonlocal next_position
        position = min(MAX_SECONDS, max(0, int(position)))
        if stop is not None:
            next_position = position if position < MAX_SECONDS else None
            interrupt()
        elif play and position < MAX_SECONDS:
            start(position)
        offset.set(position)

    def stop_clicked():
        nonlocal next_position
        next_position = None
        interrupt()

    def begin_seek(_event):
        nonlocal dragging
        dragging = True

    def end_seek(_event):
        nonlocal dragging
        dragging = False
        seek(offset.get())

    def close():
        nonlocal closing, next_position
        if stop is None:
            dialog.destroy()
            return
        closing = True
        next_position = None
        interrupt()

    play_button = ttk.Button(actions, text="Reproducir", command=lambda: start(int(offset.get())), style="Primary.TButton")
    play_button.pack(side="left")
    stop_button = ttk.Button(actions, text="Parar", command=stop_clicked)
    stop_button.pack(side="left", padx=8)
    for seconds, label in MARKERS[scenario]:
        ttk.Button(markers, text=f"{_timecode(seconds)} · {label}",
                   command=lambda point=seconds: seek(point, play=True)).pack(side="left", padx=(0, 7))
    seek_bar.bind("<ButtonPress-1>", begin_seek)
    seek_bar.bind("<ButtonRelease-1>", end_seek)
    for key in ("Left", "Right", "Up", "Down", "Home", "End"):
        seek_bar.bind(f"<KeyRelease-{key}>", end_seek)

    def poll():
        nonlocal stop, clock_start, next_position
        while True:
            try:
                kind, value = messages.get_nowait()
            except Empty:
                break
            if kind == "playing" and not stop.is_set():
                clock_start, audible = value
                playback_status.set("Reproduciendo y enviando audio" if audible else "Enviando audio · salida de sonido no disponible")
            elif kind == "report" and not stop.is_set():
                show_report(value)
            elif kind == "done":
                if closing:
                    dialog.destroy()
                    return
                offset.set(position_at_clock())
                stop, clock_start = None, None
                stop_button.state(["disabled"])
                play_button.state(["!disabled"])
                playback_status.set("")
                show_report(value)
                if next_position is not None:
                    position, next_position = next_position, None
                    start(position)
        if not dragging and clock_start is not None:
            offset.set(position_at_clock())
            if offset.get() >= MAX_SECONDS:
                clock_start = None
                playback_status.set("Esperando el resultado del servidor…")
        elapsed.set(f"{_timecode(offset.get())} / {_timecode(MAX_SECONDS)}")
        dialog.after(80, poll)

    dialog.protocol("WM_DELETE_WINDOW", close)
    dialog.grab_set()
    start(0)
    poll()
    dialog.wait_window()
