from psycode_agent.pcm_progress import PCMProgressMonitor


def test_detecta_silencio_digital_sin_detener():
    now = [0.0]
    monitor = PCMProgressMonitor(5, clock=lambda: now[0])
    monitor.observe_pcm(b"\x00\x00" * 16000)

    result = monitor.snapshot()
    assert result["samples_received"] == 16000
    assert result["state"] == "DIGITAL_SILENCE"
    assert not result["stalled"]


def test_detecta_pcm_estancado():
    now = [0.0]
    monitor = PCMProgressMonitor(5, clock=lambda: now[0])
    monitor.observe_pcm(b"\x01\x00" * 16000)

    now[0] = 6.0

    result = monitor.snapshot()
    assert result["state"] == "PCM_STALLED"
    assert result["stalled"]
    assert result["samples_received"] == 16000


def test_detecta_ausencia_de_primer_audio():
    now = [0.0]
    monitor = PCMProgressMonitor(5, clock=lambda: now[0])

    assert monitor.snapshot()["state"] == "WAITING_PCM"

    now[0] = 5.1
    assert monitor.snapshot()["stalled"]


def test_reanuda_progreso_al_recibir_muestras():
    now = [0.0]
    monitor = PCMProgressMonitor(5, clock=lambda: now[0])

    now[0] = 6.0
    assert monitor.snapshot()["stalled"]

    monitor.observe_pcm(b"\x00\x00" * 16000)

    assert not monitor.snapshot()["stalled"]
    assert monitor.snapshot()["state"] == "DIGITAL_SILENCE"


def test_fragmentos_no_simulan_progreso_pcm():
    now = [0.0]
    monitor = PCMProgressMonitor(5, clock=lambda: now[0])
    monitor.observe_pcm(b"\x01\x00" * 16000)
    monitor.observe_fragment(0)

    now[0] = 6.0

    result = monitor.snapshot()
    assert result["last_fragment_sequence"] == 0
    assert result["stalled"]
