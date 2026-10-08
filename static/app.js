"use strict";
const $ = (id) => document.getElementById(id);
const extensions = new Set([".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"]);
const maxBytes = 2 * 1024 ** 3;
const roleNames = {
  unknown: "Indeterminado",
  patient: "Paciente",
  therapist: "Psicólogo/a",
  mixed: "Mixto / solapamiento",
};
const stateNames = {
  queued: "En cola",
  preparing: "Preparando",
  uploading: "Subiendo",
  decoding: "Extrayendo audio",
  processing: "Procesando",
  complete: "Completado",
  partial: "Resultado parcial",
  failed: "No disponible",
  cancelled: "Cancelado",
};
let jobs = [],
  selected = null,
  active = null,
  running = false,
  preparing = false;
let polling = false,
  queueAdvancing = false,
  connected = false,
  nextKey = 0,
  recovered = false;
let playerKey = null,
  currentTab = "transcript",
  matrixCategories = [];
let renderedResults = null;
let refreshingHistory = false;
let remoteBackend = false;

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function notify(text, error = false) {
  $("notice").textContent = text;
  $("notice").hidden = !text;
  $("notice").classList.toggle("error", error);
}
async function api(path, options = {}) {
  const response = await fetch(`/api${path}`, options);
  if (!response.ok) {
    let message = `No se pudo completar la operación (${response.status}).`;
    try {
      const data = await response.json();
      if (typeof data.detail === "string") message = data.detail;
    } catch {}
    throw new Error(message);
  }
  return response.json();
}
function clock(seconds) {
  const value = Math.floor(Math.max(0, seconds || 0));
  return `${String(Math.floor(value / 60)).padStart(2, "0")}:${String(value % 60).padStart(2, "0")}`;
}
function bytes(value) {
  return value >= 1024 ** 3
    ? `${(value / 1024 ** 3).toFixed(1)} GB`
    : `${(value / 1024 ** 2).toFixed(1)} MB`;
}
function terminal(job) {
  return ["complete", "partial", "failed", "cancelled"].includes(job?.status);
}
function newJob(file, name = file?.name || "Video recuperado") {
  return {
    key: ++nextKey,
    file,
    name,
    url: file ? URL.createObjectURL(file) : null,
    status: "queued",
    id: null,
    results: { large: [] },
    snapshot: null,
    analysis: null,
    duration: 0,
    sentBytes: 0,
    errors: [],
    socket: null,
    xhr: null,
    refreshing: false,
    finishing: false,
  };
}
function addFiles(files) {
  let rejected = [];
  for (const file of files) {
    const suffix = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
    if (!extensions.has(suffix) || !file.size || file.size > maxBytes) {
      rejected.push(file.name);
      continue;
    }
    const job = newJob(file);
    jobs.push(job);
    if (!selected) selected = job;
  }
  notify(
    rejected.length
      ? `No se añadieron estos archivos: ${rejected.join(", ")}. Usa un formato compatible, no vacío y de hasta 2 GB.`
      : "",
    !!rejected.length,
  );
  renderLibrary();
  renderSelected();
  updateActions();
  if (running) advanceQueue();
}
function renderLibrary() {
  $("queue-count").textContent = jobs.length;
  const list = $("video-list");
  list.replaceChildren();
  if (!jobs.length) {
    const empty = el("div", undefined, "library-empty");
    empty.append(
      el("span", "▤"),
      el("p", "Tu lista de pruebas empieza con un video."),
    );
    list.append(empty);
  }
  for (const job of jobs) {
    const row = el(
      "div",
      undefined,
      `video-entry ${selected === job ? "selected" : ""} ${job.status}`,
    );
    const button = el("button", undefined, "video-select");
    button.setAttribute("aria-pressed", String(selected === job));
    const info = el("span", undefined, "video-entry-info");
    const title = el("span", job.name, "video-entry-name");
    title.title = job.name;
    info.append(
      title,
      el(
        "span",
        `${job.file ? bytes(job.file.size) + " · " : ""}${stateNames[job.status] || job.status}`,
        "video-entry-meta",
      ),
    );
    button.append(
      el(
        "span",
        terminal(job) && job.status === "complete" ? "✓" : "▷",
        "video-symbol",
      ),
      info,
    );
    button.onclick = () => {
      selected = job;
      renderLibrary();
      renderSelected();
    };
    const remove = el("button", "×", "remove-video");
    remove.title =
      job === active && !terminal(job)
        ? "Cancelar y quitar video"
        : "Quitar video y sus resultados";
    remove.setAttribute("aria-label", `${remove.title}: ${job.name}`);
    remove.onclick = () => removeJob(job);
    row.append(button, remove);
    list.append(row);
  }
}
function updateActions() {
  const waiting = jobs.some((job) => job.status === "queued");
  $("analyze").disabled = !connected || !waiting || preparing || running;
  $("analyze").textContent = preparing
    ? "Preparando servicios…"
    : running
      ? "Procesando cola…"
      : "Analizar videos →";
  $("prepare").disabled = preparing || (!!active && !terminal(active));
  $("classify-saved").hidden = !remoteBackend || !selected?.snapshot?.history?.saved;
  $("save-history").hidden = !(
    selected?.id &&
    terminal(selected) &&
    selected.snapshot?.history?.enabled &&
    selected.snapshot?.history?.sha256 &&
    !selected.snapshot.history.saved
  );
  $("classify-saved").disabled =
    !connected || preparing || running || (!!active && !terminal(active));
}
function updateConfiguration(status) {
  const remote = status.backend === "speechmatics-jev";
  remoteBackend = remote;
  const cfg = status.configuration || {};
  $("privacy-note").textContent = remote
    ? `El audio se envía a Speechmatics; el texto a JEV vía ${cfg.jev_provider === "openrouter" ? "OpenRouter" : "Typesafe"}. Usa grabaciones autorizadas.`
    : "El audio se procesa localmente con Whisper Large v3 y el entorno de análisis.";
  $("provider-details").textContent = remote
    ? `Speechmatics ${cfg.model || "Batch"} · ${cfg.region?.toUpperCase() || ""} · JEV vía ${cfg.jev_provider === "openrouter" ? "OpenRouter" : "Typesafe"} · Emoción e ironía desactivadas.`
    : "Whisper Large v3 · CPU INT8 · Análisis local. La disponibilidad de cada módulo se muestra abajo.";
  const names = {
    text: "Clasificación",
    diarization: "Diarización",
    emotion: "Emoción",
    irony: "Ironía",
  };
  $("model-status").textContent = [
    ...Object.values(status.models).map(
      (model) => `Transcripción: ${model.message}`,
    ),
    ...Object.entries(status.analysis_models || {})
      .filter(([key]) =>
        remote ? ["text", "diarization"].includes(key) : true,
      )
      .map(([key, model]) => `${names[key]}: ${model.message}`),
  ].join(" · ");
  const allReady =
    status.ready &&
    status.analysis_available &&
    status.analysis_models?.text?.state === "ready";
  $("configuration-status").textContent = allReady
    ? "Servicios preparados · " +
      (remote ? "Speechmatics + JEV" : "Whisper + análisis local")
    : preparing
      ? "Preparando servicios…"
      : "Servicios pendientes · se preparan al analizar";
  $("transcript-provider").textContent = remote
    ? "Speechmatics Batch"
    : "Whisper Large v3";
  updateActions();
}
async function prepareServices() {
  preparing = true;
  updateActions();
  try {
    let status = await api("/status");
    if (status.session_id)
      throw new Error(
        "Ya existe una sesión activa. Termina o quita el video recuperado antes de preparar los servicios.",
      );
    if (!status.ready) await api("/models/prepare", { method: "POST" });
    if (
      !status.analysis_available ||
      status.analysis_models?.text?.state !== "ready"
    )
      await api("/analysis/prepare", { method: "POST" });
    const deadline = Date.now() + 35 * 60 * 1000;
    while (Date.now() < deadline) {
      status = await api("/status");
      updateConfiguration(status);
      const modelError = Object.values(status.models).find(
        (x) => x.state === "error",
      );
      const analysisError =
        status.analysis_models?.text?.state === "error"
          ? status.analysis_models.text
          : null;
      if (modelError || analysisError)
        throw new Error((modelError || analysisError).message);
      if (
        status.ready &&
        status.analysis_available &&
        status.analysis_models?.text?.state === "ready"
      )
        return;
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
    throw new Error(
      "La preparación no terminó. Revisa los servicios y vuelve a intentar.",
    );
  } finally {
    preparing = false;
    updateActions();
  }
}
async function startQueue() {
  if (running || preparing) return;
  notify("");
  try {
    // Dispose the last completed session only when starting another video.
    if (active && terminal(active)) await releaseBackend(active);
    await prepareServices();
    running = true;
    updateActions();
    await advanceQueue();
  } catch (error) {
    running = false;
    notify(error.message, true);
    updateActions();
  }
}
async function advanceQueue() {
  if (!running || queueAdvancing || (active && !terminal(active))) return;
  queueAdvancing = true;
  try {
    if (active) await releaseBackend(active);
    const job = jobs.find((item) => item.status === "queued");
    if (!job) {
      running = false;
      return;
    }
    active = job;
    job.status = "uploading";
    if (!selected || selected.status === "queued") selected = job;
    renderLibrary();
    renderSelected();
    const state = await api("/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source: "video",
        analysis_enabled: true,
        video_suffix: job.name.slice(job.name.lastIndexOf(".")).toLowerCase(),
        video_size: job.file.size,
        video_name: job.name,
      }),
    });
    job.id = state.id;
    applySnapshot(job, state);
    connect(job);
    await upload(job);
  } catch (error) {
    if (active && active.status !== "cancelled") {
      active.status = "failed";
      active.errors.push(error.message);
      renderLibrary();
      if (selected === active) renderSelected();
      // A failure remains visible and pauses the queue; it never silently retries an API submission.
      running = false;
      notify(error.message, true);
    }
  } finally {
    queueAdvancing = false;
    updateActions();
    if (running && (!active || terminal(active))) advanceQueue();
  }
}
function upload(job) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    job.xhr = xhr;
    xhr.open("PUT", `/api/sessions/${job.id}/video`);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.upload.onprogress = (event) => {
      job.sentBytes = event.loaded;
      if (selected === job) renderProgress(job);
    };
    xhr.onload = () => {
      job.xhr = null;
      if (xhr.status >= 200 && xhr.status < 300) {
        applySnapshot(job, JSON.parse(xhr.responseText));
        resolve();
      } else {
        let message = `La subida falló (${xhr.status}).`;
        try {
          const detail = JSON.parse(xhr.responseText).detail;
          if (typeof detail === "string") message = detail;
        } catch {}
        reject(new Error(message));
      }
    };
    xhr.onerror = () => {
      job.xhr = null;
      reject(
        new Error(
          "Se interrumpió la subida. Quita el video y añádelo otra vez para reintentar.",
        ),
      );
    };
    xhr.onabort = () => {
      job.xhr = null;
      reject(new Error("Carga cancelada."));
    };
    xhr.send(job.file);
  });
}
function connect(job) {
  if (
    !job.id ||
    job.socket?.readyState === WebSocket.OPEN ||
    job.socket?.readyState === WebSocket.CONNECTING
  )
    return;
  const ws = new WebSocket(
    `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/sessions/${job.id}/live`,
  );
  job.socket = ws;
  ws.onmessage = (event) => {
    if (job.status === "cancelled" || !jobs.includes(job)) return;
    const data = JSON.parse(event.data);
    if (data.type === "snapshot") {
      job.results = data.results;
      applySnapshot(job, data);
    } else if (data.type === "status") applySnapshot(job, data);
    else if (data.type === "result") {
      if (!job.results[data.model].some((item) => item.id === data.result.id))
        job.results[data.model].push(data.result);
      if (selected === job) renderResults(job);
    } else if (data.type === "analysis") {
      if (job.snapshot) job.snapshot.analysis = data.analysis;
      refreshAnalysis(job);
    }
  };
  ws.onerror = () => {}; // HTTP polling provides recovery without resubmitting a file.
  ws.onclose = () => {
    if (job.socket === ws) job.socket = null;
  };
}
function applySnapshot(job, state) {
  if (job.status === "cancelled" || !jobs.includes(job)) return;
  job.snapshot = state;
  if (!terminal(job))
    job.status = ["complete", "partial"].includes(state.state)
      ? "processing"
      : state.state;
  if (
    state.analysis &&
    (!job.analysis ||
      state.analysis.revision !== job.analysis.revision ||
      state.analysis.state !== job.analysis.state)
  )
    refreshAnalysis(job);
  renderLibrary();
  if (selected === job) {
    renderProgress(job);
    renderErrors(job);
  }
  if (
    ["complete", "partial"].includes(state.state) &&
    ["complete", "partial", "disabled"].includes(state.analysis?.state)
  )
    finishJob(job);
}
async function refreshAnalysis(job) {
  if (!job.id || job.refreshing) return;
  job.refreshing = true;
  try {
    const data = await api(`/sessions/${job.id}/analysis`);
    if (!jobs.includes(job) || job.status === "cancelled") return;
    job.analysis = data;
    if (job.snapshot) job.snapshot.analysis = data;
    if (selected === job) {
      renderResults(job);
      renderProgress(job);
      renderErrors(job);
    }
    if (
      ["complete", "partial"].includes(job.snapshot?.state) &&
      ["complete", "partial", "disabled"].includes(data.state)
    )
      finishJob(job);
  } catch (error) {
    if (job.id && jobs.includes(job)) notify(error.message, true);
  } finally {
    job.refreshing = false;
  }
}
async function finishJob(job) {
  if (job.finishing || terminal(job) || job !== active) return;
  job.finishing = true;
  try {
    await api(`/sessions/${job.id}/save`, { method: "POST" });
    const data = await api(`/sessions/${job.id}`);
    const analysis = await api(`/sessions/${job.id}/analysis`);
    if (!jobs.includes(job) || job.status === "cancelled") return;
    job.snapshot = data;
    job.results = data.results;
    job.hash = data.history?.sha256;
    job.analysis = analysis;
    refreshHistory();
    job.status =
      data.state === "partial" || analysis.state === "partial"
        ? "partial"
        : "complete";
    renderLibrary();
    if (selected === job) renderSelected();
    if (jobs.some((item) => item.status === "queued") && running)
      advanceQueue();
    else {
      running = false;
      updateActions();
    }
  } catch (error) {
    notify(error.message, true);
  } finally {
    job.finishing = false;
  }
}
async function releaseBackend(job) {
  if (!job.id) return;
  job.socket?.close();
  job.socket = null;
  const id = job.id;
  await api(`/sessions/${id}`, { method: "DELETE" });
  job.id = null;
  if (active === job) active = null;
}
async function removeJob(job) {
  const wasActive = active === job;
  job.status = "cancelled";
  job.xhr?.abort();
  job.socket?.close();
  try {
    if (job.id) await releaseBackend(job);
    if (job.url) URL.revokeObjectURL(job.url);
    jobs = jobs.filter((item) => item !== job);
    if (selected === job) selected = active || jobs[0] || null;
    if (wasActive) active = null;
    renderLibrary();
    renderSelected();
    updateActions();
    if (running) advanceQueue();
  } catch (error) {
    notify(error.message, true);
  }
}
async function poll() {
  if (polling) return;
  polling = true;
  try {
    const status = await api("/status");
    connected = true;
    updateConfiguration(status);
    $("connection-status").replaceChildren(
      el("i"),
      document.createTextNode("Servidor conectado"),
    );
    if (status.session_id && !active && !queueAdvancing && !recovered) {
      recovered = true;
      const state = await api(`/sessions/${status.session_id}`);
      const job = newJob(
        null,
        state.name ||
          (state.source === "video"
            ? "Video recuperado · resultados temporales"
            : "Sesión anterior recuperada"),
      );
      job.id = state.id;
      job.stored = state.source === "history";
      job.status = state.state;
      job.snapshot = state;
      job.results = state.results;
      if (state.state === "uploading") {
        job.status = "failed";
        job.errors.push(
          "La carga anterior no se puede reanudar. Quita esta sesión y vuelve a añadir el video.",
        );
      }
      jobs.push(job);
      active = job;
      selected = job;
      await refreshAnalysis(job);
      connect(job);
      renderLibrary();
      renderSelected();
      notify(
        "Se recuperaron los resultados temporales del servidor. Los archivos y la cola del navegador no se conservan al recargar la página.",
      );
    }
    if (active?.id && !active.finishing && !queueAdvancing) {
      const job = active,
        state = await api(`/sessions/${job.id}`);
      if (active === job && jobs.includes(job)) {
        job.results = state.results;
        applySnapshot(job, state);
        if (selected === job) renderResults(job);
        connect(job);
      }
    }
  } catch (error) {
    connected = false;
    $("connection-status").replaceChildren(
      el("i"),
      document.createTextNode("Sin conexión al servidor"),
    );
    notify(
      `${error.message} Se intentará recuperar el estado sin volver a enviar el video.`,
      true,
    );
  } finally {
    polling = false;
    updateActions();
  }
}
function setProgress(id, labelId, value, label) {
  const progress = $(id);
  if (value === null) progress.removeAttribute("value");
  else progress.value = Math.max(0, Math.min(100, value));
  $(labelId).textContent = label;
}
function renderProgress(job) {
  const state = job?.snapshot;
  const ended = terminal(job),
    total = Math.max(job?.duration || 0, state?.duration || 0);
  const uploaded = Math.max(
      state?.video?.uploaded_bytes || 0,
      job?.sentBytes || 0,
    ),
    size = state?.video?.size_bytes || job?.file?.size || 0;
  const processed = state?.models?.large?.processed_seconds || 0;
  const classified =
    job?.analysis?.processed_seconds || state?.analysis?.processed_seconds || 0;
  const begun = !!state && !["uploading", "queued"].includes(job.status);
  setProgress(
    "upload-progress",
    "upload-label",
    job?.stored ? 100 : size ? (uploaded / size) * 100 : 0,
    job?.stored
      ? "Guardado"
      : size
        ? `${Math.round((uploaded / size) * 100)} %`
        : "En espera",
  );
  setProgress(
    "transcript-progress",
    "transcript-label",
    total ? (processed / total) * 100 : begun && !ended ? null : 0,
    job
      ? state?.models?.large?.error
        ? "No disponible"
        : `${clock(processed)}${total ? " / " + clock(total) : ""}`
      : "En espera",
  );
  setProgress(
    "classification-progress",
    "classification-label",
    total ? (classified / total) * 100 : begun && !ended ? null : 0,
    job
      ? job.analysis?.state === "disabled"
        ? "Sin ejecutar"
        : job.analysis?.state === "partial"
          ? "Parcial"
          : `${clock(classified)}${total ? " / " + clock(total) : ""}`
      : "En espera",
  );
  $("job-state").textContent = stateNames[job?.status] || "En espera";
  $("job-state").className = `state-badge ${job?.status || ""}`;
  const pending =
    job?.analysis?.pending_fragments || state?.analysis?.pending_fragments || 0;
  $("processing-note").textContent =
    job?.status === "uploading"
      ? "Subiendo el archivo al servidor. La extracción comienza al terminar la carga."
      : job?.status === "decoding"
        ? "Extrayendo el audio y enviando fragmentos en orden. Los primeros resultados aparecerán al terminar cada consulta."
        : job?.status === "processing"
          ? `Los resultados se actualizan por fragmento. ${pending} fragmentos de clasificación pendientes.`
          : job?.status === "complete"
            ? "Procesamiento terminado. Revisa el texto, confirma los roles y comprueba las señales."
            : job?.status === "partial" || job?.status === "failed"
              ? "El procesamiento quedó incompleto. Revisa los errores antes de interpretar los resultados."
              : "Primero se sube el archivo. Después, los resultados se actualizan mientras se procesa su audio.";
  const count = job?.results?.large?.length || 0;
  $("result-summary").textContent = job
    ? `${count} fragmentos · ${clock(state?.duration || 0)} de audio${ended ? " · " + stateNames[job.status] : ""}`
    : "Los resultados aparecerán durante el procesamiento.";
  document.querySelectorAll(".export").forEach((button) => {
    button.disabled = !ended || !state;
  });
}
function renderErrors(job) {
  const errors = [
    ...(job?.errors || []),
    ...Object.values(job?.snapshot?.errors || {}),
    ...Object.values(job?.analysis?.errors || {}),
  ];
  $("job-errors").hidden = !errors.length;
  $("job-errors").textContent = [...new Set(errors)].join(" · ");
}
function renderSelected() {
  const job = selected;
  $("selected-name").textContent = job?.name || "Sin video seleccionado";
  if (playerKey !== job?.key) {
    $("video-player").pause();
    $("video-player").removeAttribute("src");
    if (job?.url) $("video-player").src = job.url;
    else if (
      job?.id &&
      job.snapshot?.audio_available !== false &&
      ["complete", "partial"].includes(job.snapshot?.state) &&
      job.snapshot.duration
    )
      $("video-player").src = `/api/sessions/${job.id}/audio.wav`;
    $("video-player").load();
    playerKey = job?.key || null;
  }
  if (
    !job?.url &&
    job?.id &&
    job.snapshot?.audio_available !== false &&
    ["complete", "partial"].includes(job.snapshot?.state) &&
    job.snapshot.duration &&
    !$("video-player").getAttribute("src")
  ) {
    $("video-player").src = `/api/sessions/${job.id}/audio.wav`;
    $("video-player").load();
  }
  const playable = !!job?.url || !!$("video-player").getAttribute("src");
  $("video-player").hidden = !playable;
  $("preview-empty").hidden = playable;
  $("preview-note").textContent = job?.url
    ? "Pulsa una marca de tiempo o una palabra para revisar ese momento."
    : job?.stored
      ? "SQLite conserva la transcripción y los hablantes. El video y el audio no se guardan en el registro."
      : job
        ? "El video original no se conserva al recargar. Puedes revisar el audio extraído cuando termine su procesamiento."
        : "La reproducción es independiente del análisis.";
  renderProgress(job);
  renderResults(job);
  renderErrors(job);
  const saved = job?.snapshot?.history;
  $("history-status").textContent = saved?.saved
    ? `Guardado en SQLite · SHA-256 ${saved.sha256.slice(0, 12)}… · ${remoteBackend ? "Clasificar solo envía texto a JEV." : "Para repetir el análisis local, vuelve a subir el video."}`
    : saved?.enabled && saved.sha256
      ? "Guardando transcripción en SQLite…"
      : "";
  updateActions();
}
function seek(seconds) {
  if (!$("video-player").getAttribute("src")) {
    notify("Selecciona el archivo original para revisar el video.");
    return;
  }
  $("video-player").currentTime = seconds;
  $("video-player")
    .play()
    .catch(() =>
      notify("Pulsa reproducir para revisar este momento del video."),
    );
}
function stamp(start, end) {
  const button = el("button", `${clock(start)} — ${clock(end)}`, "timestamp");
  button.title = "Reproducir este momento del video";
  button.onclick = () => seek(start);
  return button;
}
function empty(container, title, description) {
  const node = el("div", undefined, "result-empty");
  node.append(el("span", "▥"), el("h3", title), el("p", description));
  container.append(node);
}
function textForItem(job, item) {
  const result = job.results.large.find(
    (result) => result.id === item.chunk_id,
  );
  if (!result) return "";
  if (!result.words?.length) return result.text;
  return result.words
    .filter(
      (word) =>
        (word.start + word.end) / 2 >= item.start &&
        (word.start + word.end) / 2 < item.end,
    )
    .map((word) => word.text)
    .join("")
    .trim();
}
function voiceName(speaker, chunk) {
  return speaker
    ? `${speaker.startsWith("batch-") ? "Voz " + speaker.split("-").slice(2).join("-") : speaker} · Fragmento ${chunk + 1}`
    : `Voz indeterminada · Fragmento ${chunk + 1}`;
}
function turns(job) {
  const output = [];
  for (const result of job?.results?.large || []) {
    if ((result.words || []).some((word) => word.speaker)) {
      let group = null;
      for (const word of result.words) {
        if (!group || group.speaker !== word.speaker) {
          group = {
            start: word.start,
            end: word.end,
            speaker: word.speaker,
            chunk_id: result.id,
            text: "",
            words: [],
          };
          output.push(group);
        }
        group.text += word.text;
        group.words.push(word);
        group.end = word.end;
      }
    } else {
      const items = (job.analysis?.items || []).filter(
        (item) => item.chunk_id === result.id,
      );
      if (items.length)
        for (const item of items)
          output.push({ ...item, text: textForItem(job, item) });
      else if (result.text)
        output.push({
          start: result.start,
          end: result.end,
          speaker: null,
          chunk_id: result.id,
          text: result.text,
        });
    }
  }
  return output;
}
function roleSelect(job, item, interval = false) {
  const select = el("select");
  select.setAttribute(
    "aria-label",
    interval
      ? "Rol en este intervalo"
      : `Rol de ${item.speaker || "voz indeterminada"}`,
  );
  for (const [value, name] of Object.entries(roleNames))
    select.add(new Option(name, value));
  select.value = item.role || job.analysis?.roles?.[item.speaker] || "unknown";
  select.disabled =
    !job.analysis ||
    (!interval &&
      (!item.speaker || !(item.speaker in (job.analysis.roles || {}))));
  select.onchange = async () => {
    try {
      if (job.id)
        job.analysis = await api(
          interval
            ? `/sessions/${job.id}/analysis/intervals/${encodeURIComponent(item.id)}/role`
            : `/sessions/${job.id}/speakers/${encodeURIComponent(item.speaker)}`,
          {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ role: select.value }),
          },
        );
      else {
        if (!interval && job.snapshot?.history?.saved) {
          const record = await api(
            `/videos/${job.snapshot.history.sha256}/speakers/${encodeURIComponent(item.speaker)}`,
            {
              method: "PUT",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ role: select.value }),
            },
          );
          job.analysis.roles = record.roles;
        }
        if (interval) {
          item.role_override = select.value;
          item.role = select.value;
        } else {
          job.analysis.roles[item.speaker] = select.value;
          for (const interval of job.analysis.items)
            if (interval.speaker === item.speaker && !interval.role_override)
              interval.role = select.value;
        }
        job.analysis.revision += 1;
      }
      if (selected === job) renderResults(job);
    } catch (error) {
      notify(error.message, true);
      if (selected === job) renderResults(job);
    }
  };
  return select;
}
function renderResults(job, force = false) {
  const signature = [
    job?.key,
    job?.status,
    job?.results?.large?.length,
    job?.analysis?.revision,
    job?.analysis?.state,
    $("classification-filter").value,
  ].join(":");
  if (!force && signature === renderedResults) return;
  renderedResults = signature;
  const transcript = $("transcript-results"),
    classification = $("classification-results");
  const positions = [transcript, classification].map((node) => node.scrollTop);
  const previousSizes = [transcript, classification].map(
    (node) => node.dataset.size || "0",
  );
  transcript.replaceChildren();
  classification.replaceChildren();
  const results = job?.results?.large || [],
    items = job?.analysis?.items || [];
  $("transcript-count").textContent = results.length;
  if (!results.length)
    empty(
      transcript,
      "Cada palabra, en su momento.",
      job
        ? terminal(job)
          ? "No hay transcripción disponible. Revisa el estado y los errores del video."
          : "La transcripción aparecerá aquí conforme se analicen los fragmentos del video."
        : "Sube un video para empezar. No necesitas activar el micrófono.",
    );
  const groups = turns(job),
    voices = [...new Set(groups.map((group) => group.speaker).filter(Boolean))];
  for (const group of groups) {
    const card = el("article", undefined, "turn"),
      head = el("div", undefined, "turn-head");
    head.append(
      el(
        "span",
        voiceName(group.speaker, group.chunk_id),
        `voice-chip ${voices.indexOf(group.speaker) % 2 ? "alt" : ""}`,
      ),
      stamp(group.start, group.end),
    );
    const label = el("label", "Rol: ");
    label.append(roleSelect(job, group));
    head.append(label);
    const paragraph = el("p", undefined, "turn-text");
    if (group.words?.length)
      for (const word of group.words) {
        const button = el("button", word.text, "word");
        button.onclick = () => seek(word.start);
        button.title = `Revisar ${clock(word.start)}`;
        paragraph.append(button);
      }
    else paragraph.textContent = group.text.trim();
    card.append(head, paragraph);
    transcript.append(card);
  }
  const findings = items.flatMap((item) => item.candidates || []);
  $("finding-count").textContent = findings.length;
  const filter = $("classification-filter").value;
  const filtered = items.filter(
    (item) =>
      filter === "all" ||
      (filter === "signals" && item.candidates?.length) ||
      (filter === "unknown" && ["unknown", "mixed"].includes(item.role)),
  );
  if (!filtered.length)
    empty(
      classification,
      items.length
        ? "Sin intervalos para este filtro."
        : "Señales con su contexto.",
      job?.analysis?.state === "disabled"
        ? remoteBackend ? "Este registro conserva texto y hablantes. Pulsa Clasificar texto guardado para ejecutar JEV sin volver a transcribir." : "Este registro conserva texto y hablantes. Para repetir el análisis local, vuelve a subir el video."
        : job?.analysis?.state === "partial"
          ? "La clasificación quedó incompleta. Revisa los errores visibles."
          : terminal(job)
            ? "No hay señales disponibles para este filtro. Esto no descarta riesgo."
            : "La clasificación aparecerá después de transcribir cada fragmento. Toda señal requiere revisión profesional.",
    );
  for (const item of filtered) {
    const card = el("article", undefined, "turn"),
      head = el("div", undefined, "turn-head");
    head.append(
      stamp(item.start, item.end),
      el(
        "span",
        `${voiceName(item.speaker, item.chunk_id)} · ${roleNames[item.role] || "Indeterminado"}`,
        "subtle",
      ),
    );
    const role = el("label", "Rol en este intervalo: ");
    role.append(roleSelect(job, item, true));
    head.append(role);
    card.append(head, el("p", textForItem(job, item), "turn-text"));
    if (!item.candidates?.length)
      card.append(
        el(
          "p",
          item.text_state === "evaluated"
            ? "Sin categoría candidata en este intervalo. Esto no descarta riesgo."
            : "Clasificación no disponible en este intervalo.",
          "subtle",
        ),
      );
    for (const finding of item.candidates || [])
      card.append(findingCard(job, finding));
    classification.append(card);
  }
  const sizes = [groups.length, items.length + findings.length];
  [transcript, classification].forEach((node, index) => {
    node.dataset.size = sizes[index];
    if (
      $("follow-results").checked &&
      String(sizes[index]) !== previousSizes[index]
    )
      node.scrollTop = node.scrollHeight;
    else node.scrollTop = positions[index];
  });
}
function findingCard(job, finding) {
  const card = el("div", undefined, "finding");
  card.append(el("strong", finding.category));
  card.append(
    el(
      "p",
      `${finding.interpretation || ""} · Puntaje del clasificador sin calibración clínica: ${Number(finding.score).toFixed(2)}.`,
    ),
  );
  if (finding.context_flags?.length)
    card.append(
      el(
        "p",
        `Contexto a revisar: ${finding.context_flags.join(", ").replaceAll("_", " ")}.`,
      ),
    );
  if (finding.evidence) card.append(el("p", finding.evidence));
  if (finding.source)
    card.append(
      el("p", `${finding.source.sheet} · fila ${finding.source.row}`, "subtle"),
    );
  const controls = el("div", undefined, "finding-controls"),
    review = el("select"),
    correction = el("select");
  review.setAttribute("aria-label", "Estado de revisión de la señal");
  correction.setAttribute("aria-label", "Categoría corregida");
  for (const [value, label] of Object.entries({
    pending: "Revisión pendiente",
    confirmed: "Confirmar señal",
    dismissed: "Descartar señal",
    corrected: "Corregir categoría",
  }))
    review.add(new Option(label, value));
  review.value = finding.review || "pending";
  for (const category of matrixCategories)
    correction.add(new Option(category.name, category.id));
  correction.value = finding.correction || finding.category_id;
  correction.hidden = review.value !== "corrected";
  const button = el("button", "Guardar corrección", "button secondary");
  button.hidden = correction.hidden;
  async function save() {
    const body = {
      state: review.value,
      category_id: review.value === "corrected" ? correction.value : null,
    };
    try {
      if (job.id)
        job.analysis = await api(
          `/sessions/${job.id}/analysis/findings/${encodeURIComponent(finding.id)}`,
          {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
          },
        );
      else {
        finding.review = body.state;
        finding.correction = body.category_id;
        job.analysis.revision += 1;
      }
      if (selected === job) renderResults(job);
    } catch (error) {
      notify(error.message, true);
      if (selected === job) renderResults(job);
    }
  }
  review.onchange = () => {
    correction.hidden = review.value !== "corrected";
    button.hidden = correction.hidden;
    if (review.value !== "corrected") save();
  };
  button.onclick = save;
  controls.append(review, correction, button);
  card.append(controls);
  return card;
}
async function exportJob(format) {
  const job = selected;
  if (!job || !terminal(job) || !job.snapshot) return;
  let data, mime;
  if (format === "comparable") {
    try {
      const report = await api("/benchmark/normalize", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...job.snapshot, state: job.status, analysis: job.analysis, results: job.results }),
      });
      data = JSON.stringify(report, null, 2);
      mime = "application/json";
    } catch (error) {
      notify(error.message, true);
      return;
    }
  } else if (format === "json") {
    data = JSON.stringify(
      {
        ...job.snapshot,
        state: job.status,
        analysis: job.analysis,
        results: job.results,
      },
      null,
      2,
    );
    mime = "application/json";
  } else if (format === "txt") {
    data =
      `HABLA · Análisis de video\nEstado: ${stateNames[job.status]}\n\n` +
      turns(job)
        .map(
          (item) =>
            `[${clock(item.start)} — ${clock(item.end)}] ${voiceName(item.speaker, item.chunk_id)} · ${roleNames[job.analysis?.roles?.[item.speaker] || "unknown"]}\n${item.text.trim()}`,
        )
        .join("\n\n");
    mime = "text/plain;charset=utf-8";
  } else {
    const escape = (value) => {
      let text = String(value ?? "");
      if (/^[\s]*[=+@-]/u.test(text)) text = "'" + text;
      return '"' + text.replaceAll('"', '""') + '"';
    };
    const rows = [
      [
        "tipo",
        "estado",
        "inicio_s",
        "fin_s",
        "voz",
        "rol",
        "categoria",
        "puntaje_no_calibrado",
        "revision",
        "correccion",
        "contexto",
      ],
      [
        "estado",
        job.analysis?.state || job.status,
        "",
        "",
        "",
        "",
        "Señales experimentales; ausencia de hallazgos no descarta riesgo.",
        "",
        "",
        "",
        Object.values(job.analysis?.errors || {}).join(" · "),
      ],
    ];
    for (const item of job.analysis?.items || [])
      for (const finding of item.candidates || [])
        rows.push([
          "hallazgo",
          job.analysis.state,
          item.start,
          item.end,
          item.speaker,
          item.role,
          finding.category,
          finding.score,
          finding.review,
          finding.correction,
          finding.context_flags?.join("; "),
        ]);
    data = "\ufeff" + rows.map((row) => row.map(escape).join(",")).join("\r\n");
    mime = "text/csv;charset=utf-8";
  }
  const url = URL.createObjectURL(new Blob([data], { type: mime })),
    link = el("a");
  link.href = url;
  link.download = format === "comparable" ? "psycode-comparable.json" : `habla-resultados.${format}`;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
async function refreshHistory() {
  if (refreshingHistory) return;
  refreshingHistory = true;
  try {
    const data = await api("/videos");
    $("history-count").textContent = data.videos.length;
    $("history-note").textContent = data.enabled
      ? "Texto y hablantes por hash. Quitar de la lista no borra este registro."
      : "Registro SQLite desactivado en la configuración.";
    const list = $("saved-video-list");
    list.replaceChildren();
    for (const record of data.videos) {
      const row = el("div", undefined, "saved-entry");
      const open = el("button", undefined, "saved-open");
      open.append(
        el("strong", record.name),
        el(
          "small",
          `${record.sha256.slice(0, 12)}… · ${clock(record.duration)} · ${record.transcription_state === "complete" ? "Texto completo" : "Parcial"}`,
        ),
      );
      open.title = `Abrir ${record.name} · SHA-256 ${record.sha256}`;
      open.onclick = () => openHistory(record.sha256);
      const remove = el("button", "Borrar", "saved-delete");
      remove.title = `Borrar de SQLite: ${record.name}`;
      remove.onclick = async () => {
        try {
          if (active?.snapshot?.history?.sha256 === record.sha256) {
            if (!terminal(active))
              throw new Error(
                "Espera a que termine el análisis antes de borrar el registro.",
              );
            await releaseBackend(active);
          }
          await api(`/videos/${record.sha256}`, { method: "DELETE" });
          for (const job of jobs)
            if (job.snapshot?.history?.sha256 === record.sha256)
              job.snapshot.history.saved = false;
          renderSelected();
          await refreshHistory();
        } catch (error) {
          notify(error.message, true);
        }
      };
      row.append(open, remove);
      list.append(row);
    }
    if (!data.videos.length)
      list.append(el("p", "Todavía no hay videos guardados.", "subtle"));
  } catch (error) {
    $("history-note").textContent = error.message;
  } finally {
    refreshingHistory = false;
  }
}
async function openHistory(hash) {
  try {
    let job = jobs.find(
      (job) => job.snapshot?.history?.sha256 === hash && terminal(job),
    );
    if (!job) {
      const record = await api(`/videos/${hash}`);
      job = newJob(null, record.name);
      job.stored = true;
      job.hash = hash;
      job.status = record.transcription_state;
      job.results = record.results;
      job.duration = record.duration;
      job.analysis = {
        state: "disabled",
        enabled: false,
        items: [],
        roles: record.roles,
        revision: 0,
        errors: {},
      };
      job.snapshot = {
        state: job.status,
        duration: record.duration,
        source: "history",
        audio_available: false,
        history: { enabled: true, saved: true, sha256: hash },
        configuration: record.configuration,
        errors: {},
        models: {
          large: { processed_seconds: record.results.large.at(-1)?.end || 0 },
        },
      };
      jobs.push(job);
    }
    selected = job;
    renderLibrary();
    renderSelected();
  } catch (error) {
    notify(error.message, true);
  }
}
$("save-history").onclick = async () => {
  const job = selected;
  if (!job?.id) return;
  try {
    job.snapshot = await api(`/sessions/${job.id}/save`, { method: "POST" });
    renderSelected();
    await refreshHistory();
  } catch (error) {
    notify(error.message, true);
  }
};
$("refresh-history").onclick = refreshHistory;
$("classify-saved").onclick = async () => {
  const job = selected,
    hash = job?.snapshot?.history?.sha256;
  if (!hash || preparing || running || (active && !terminal(active))) return;
  preparing = true;
  updateActions();
  try {
    if (active) await releaseBackend(active);
    let status = await api("/status");
    if (!status.analysis_available)
      await api("/analysis/prepare", { method: "POST" });
    const deadline = Date.now() + 60000;
    while (!status.analysis_available && Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, 500));
      status = await api("/status");
      if (status.analysis_models?.text?.state === "error")
        throw new Error(status.analysis_models.text.message);
    }
    if (!status.analysis_available)
      throw new Error("JEV no está disponible. Revisa la configuración.");
    const data = await api(`/videos/${hash}/classify`, { method: "POST" });
    job.id = data.id;
    job.snapshot = data;
    job.results = data.results;
    job.analysis = null;
    job.errors = [];
    job.status = "processing";
    active = job;
    connect(job);
    renderLibrary();
    renderSelected();
    notify(
      "Clasificando el texto guardado con JEV. No se vuelve a transcribir el audio.",
    );
  } catch (error) {
    notify(error.message, true);
  } finally {
    preparing = false;
    updateActions();
  }
};

function setTab(tab) {
  currentTab = tab;
  document.querySelectorAll("[data-tab]").forEach((button) => {
    const selectedTab = button.dataset.tab === tab;
    button.setAttribute("aria-selected", selectedTab);
    button.tabIndex = selectedTab ? 0 : -1;
    $(`panel-${button.dataset.tab}`).hidden = !selectedTab;
  });
}
$("choose-files").onclick = () => $("video-files").click();
$("video-files").onchange = (event) => {
  addFiles([...event.target.files]);
  event.target.value = "";
};
$("dropzone").addEventListener("dragover", (event) => {
  event.preventDefault();
  $("dropzone").classList.add("dragging");
});
$("dropzone").addEventListener("dragleave", (event) => {
  if (!$("dropzone").contains(event.relatedTarget))
    $("dropzone").classList.remove("dragging");
});
$("dropzone").addEventListener("drop", (event) => {
  event.preventDefault();
  $("dropzone").classList.remove("dragging");
  addFiles([...event.dataTransfer.files]);
});
window.addEventListener("dragover", (event) => event.preventDefault());
window.addEventListener("drop", (event) => event.preventDefault());
$("analyze").onclick = startQueue;
$("prepare").onclick = async () => {
  try {
    if (active && terminal(active)) await releaseBackend(active);
    await prepareServices();
    notify("Servicios preparados. Ya puedes analizar tus videos.");
  } catch (error) {
    notify(error.message, true);
  }
};
$("video-player").addEventListener("loadedmetadata", () => {
  if (selected && Number.isFinite($("video-player").duration)) {
    selected.duration = $("video-player").duration;
    renderProgress(selected);
  }
});
$("video-player").addEventListener("error", () => {
  if (selected?.url)
    $("preview-note").textContent =
      "El navegador no puede reproducir este formato. El servidor puede intentar analizar su pista de audio.";
});
$("classification-filter").onchange = () => renderResults(selected);
document.querySelectorAll(".export").forEach((button) => {
  button.onclick = () => exportJob(button.dataset.format);
});
document.querySelectorAll("[data-tab]").forEach((button) => {
  button.onclick = () => setTab(button.dataset.tab);
  button.onkeydown = (event) => {
    const tabs = ["transcript", "classification"];
    let index = tabs.indexOf(currentTab);
    if (event.key === "ArrowRight") index = (index + 1) % tabs.length;
    else if (event.key === "ArrowLeft")
      index = (index + tabs.length - 1) % tabs.length;
    else if (event.key === "Home") index = 0;
    else if (event.key === "End") index = tabs.length - 1;
    else return;
    event.preventDefault();
    setTab(tabs[index]);
    $(`tab-${tabs[index]}`).focus();
  };
});
window.addEventListener("beforeunload", (event) => {
  if (jobs.some((job) => !terminal(job) || !job.snapshot?.history?.saved)) {
    event.preventDefault();
    event.returnValue = "";
  }
});
setInterval(() => {
  if (active?.socket?.readyState === WebSocket.OPEN)
    active.socket.send(JSON.stringify({ type: "ping" }));
}, 15000);
setInterval(poll, 2000);
api("/analysis/matrix")
  .then((matrix) => {
    matrixCategories = matrix.categories;
    renderResults(selected, true);
  })
  .catch((error) => notify(error.message, true));
renderSelected();
refreshHistory();
poll();
