/* Model test page of the Mistral AI integration. No build step, no libraries. */

const TEXT = {
  en: {
    title: "Mistral model test",
    tabs: { llm: "Chat models", tts: "Text-to-speech", stt: "Speech-to-text", log: "Log" },
    log: {
      intro: "The latest voice commands, step by step. This list is kept in memory only and is gone after a restart.",
      empty: "Nothing yet. Say something to your assistant.",
      refresh: "Refresh", copy: "Copy", copied: "Copied. It holds what was said; look through it before you share it.",
      copyFailed: "Copying needs HTTPS. Select the text instead.",
      kinds: { conversation: "Answer", stt: "Transcription", tts: "Speech", ai_task: "AI Task", relay: "Kiosk" },
      parts: { model: "model", tools: "tools", listening: "listening", recording: "recording", waiting: "waiting for the text", "waiting for text": "waiting for the reply", "first sound": "until the first sound" },
      running: "running", steps: "Steps",
    },
    intro: {
      llm: "Every model gets the same smart home requests. The home is made up: nothing in your real home is switched.",
      tts: "Every model speaks your text. You can play the results.",
      stt: "Every model transcribes the same recording, with the spelling hints from your options. Realtime models listen at the pace of speech.",
    },
    cost: "The test uses the Mistral API and is billed like normal use.",
    models: "Models", recommended: "Recommended", all: "All", none: "None",
    language: "Language", runs: "Runs per model", voice: "Voice", text: "Text",
    source: "Recording", generated: "Generated voice", noisy: "Generated voice with noise", mine: "My voice",
    readAloud: "Text to read aloud",
    record: "Record", stopRecording: "Stop recording", recorded: "Your recording",
    needHttps: "The microphone only works over HTTPS (or on localhost).",
    micFailed: "The microphone could not be used:",
    needRecording: "Record your voice first.",
    start: "Start test", stop: "Stop", running: "Testing …", waiting: "waiting",
    model: "Model", mode: "Mode", passed: "Correct", command: "Command", chat: "Question",
    first: "First sound", total: "Finished", length: "Length", listen: "Listen",
    wait: "Text after", accuracy: "Words correct", heard: "Heard",
    details: "Details", inUse: "in use", use: "Use", used: "Now in use",
    stream: "Streaming", realtime: "Realtime", offline: "Normal",
    hint: {
      llm: "Command: until the spoken confirmation starts, including the tool calls. Question: until the answer starts. A request counts as correct when the model calls exactly the right tools with the right values, or none where none fits.",
      tts: "First sound: how long you wait until speech starts. Streaming and Realtime are the modes from the integration's options.",
      stt: "Text after: from the end of the recording until the text is there.",
    },
    tested: "Test voice", failed: "The test stopped:", noTools: "no tool call",
    seconds: "s", automatic: "automatic",
  },
  de: {
    title: "Mistral-Modelltest",
    tabs: { llm: "Sprachmodelle", tts: "Sprachausgabe", stt: "Spracherkennung", log: "Protokoll" },
    log: {
      intro: "Die letzten Sprachbefehle, Schritt für Schritt. Die Liste liegt nur im Arbeitsspeicher und ist nach einem Neustart weg.",
      empty: "Noch nichts. Sag etwas zu deinem Assistenten.",
      refresh: "Aktualisieren", copy: "Kopieren", copied: "Kopiert. Der Text enthält, was gesagt wurde; sieh ihn durch, bevor du ihn weitergibst.",
      copyFailed: "Kopieren geht nur über HTTPS. Markiere den Text stattdessen.",
      kinds: { conversation: "Antwort", stt: "Erkennung", tts: "Ausgabe", ai_task: "KI-Aufgabe", relay: "Kiosk" },
      parts: { model: "Modell", tools: "Werkzeuge", listening: "Zuhören", recording: "Aufnahme", waiting: "Warten auf den Text", "waiting for text": "Warten auf die Antwort", "first sound": "bis zum ersten Ton" },
      running: "läuft", steps: "Schritte",
    },
    intro: {
      llm: "Jedes Modell bekommt dieselben Smart-Home-Anfragen. Das Zuhause ist erfunden: In deinem echten Zuhause wird nichts geschaltet.",
      tts: "Jedes Modell spricht deinen Text. Die Ergebnisse kannst du anhören.",
      stt: "Jedes Modell schreibt dieselbe Aufnahme auf, mit den Namenshilfen aus deinen Optionen. Realtime-Modelle hören in Sprechgeschwindigkeit zu.",
    },
    cost: "Der Test nutzt die Mistral-API und wird wie normale Nutzung abgerechnet.",
    models: "Modelle", recommended: "Empfohlene", all: "Alle", none: "Keine",
    language: "Sprache", runs: "Durchläufe pro Modell", voice: "Stimme", text: "Text",
    source: "Aufnahme", generated: "Erzeugte Stimme", noisy: "Erzeugte Stimme mit Störgeräusch", mine: "Meine Stimme",
    readAloud: "Text zum Vorlesen",
    record: "Aufnehmen", stopRecording: "Aufnahme beenden", recorded: "Deine Aufnahme",
    needHttps: "Das Mikrofon funktioniert nur über HTTPS (oder auf localhost).",
    micFailed: "Das Mikrofon konnte nicht benutzt werden:",
    needRecording: "Nimm zuerst deine Stimme auf.",
    start: "Test starten", stop: "Stopp", running: "Test läuft …", waiting: "wartet",
    model: "Modell", mode: "Modus", passed: "Richtig", command: "Befehl", chat: "Frage",
    first: "Erster Ton", total: "Fertig", length: "Länge", listen: "Anhören",
    wait: "Text nach", accuracy: "Wörter richtig", heard: "Verstanden",
    details: "Details", inUse: "in Benutzung", use: "Verwenden", used: "Wird jetzt verwendet",
    stream: "Streaming", realtime: "Realtime", offline: "Normal",
    hint: {
      llm: "Befehl: bis die gesprochene Bestätigung beginnt, samt Werkzeugaufrufen. Frage: bis die Antwort beginnt. Richtig ist eine Anfrage, wenn das Modell genau die passenden Werkzeuge mit den passenden Werten aufruft – oder keines, wo keines passt.",
      tts: "Erster Ton: wie lange du wartest, bis die Sprache beginnt. Streaming und Realtime sind die Modi aus den Optionen der Integration.",
      stt: "Text nach: vom Ende der Aufnahme, bis der Text da ist.",
    },
    tested: "Teststimme", failed: "Der Test wurde abgebrochen:", noTools: "kein Werkzeugaufruf",
    seconds: "s", automatic: "automatisch",
  },
};

const STYLE = `
  :host { display: block; min-height: 100vh; background: var(--primary-background-color); color: var(--primary-text-color); font-family: var(--ha-font-family-body, Roboto, sans-serif); }
  header { display: flex; align-items: center; gap: 8px; height: var(--header-height, 56px); padding: 0 12px; background: var(--app-header-background-color, var(--primary-color)); color: var(--app-header-text-color, #fff); font-size: 20px; }
  main { max-width: 1100px; margin: 0 auto; padding: 16px; box-sizing: border-box; }
  [role=tablist] { display: flex; gap: 4px; border-bottom: 1px solid var(--divider-color); margin-bottom: 16px; overflow-x: auto; }
  [role=tab] { border: 0; border-bottom: 3px solid transparent; border-radius: 0; background: none; color: var(--secondary-text-color); padding: 12px 16px; white-space: nowrap; }
  [role=tab][aria-selected=true] { color: var(--primary-text-color); border-bottom-color: var(--primary-color); font-weight: 500; }
  .card { background: var(--card-background-color); border: 1px solid var(--divider-color); border-radius: var(--ha-card-border-radius, 12px); padding: 16px; margin-bottom: 16px; }
  p { margin: 0 0 12px; line-height: 1.5; }
  .soft { color: var(--secondary-text-color); font-size: 14px; }
  .row { display: flex; flex-wrap: wrap; gap: 16px; align-items: end; margin-bottom: 16px; }
  .field { display: flex; flex-direction: column; gap: 4px; font-size: 14px; min-width: 0; }
  .wide { flex: 1 1 100%; }
  select, textarea, input[type=text] { font: inherit; font-size: 16px; color: inherit; background: var(--primary-background-color); border: 1px solid var(--divider-color); border-radius: 8px; padding: 9px 10px; max-width: 100%; box-sizing: border-box; }
  textarea { width: 100%; min-height: 64px; resize: vertical; }
  button { font: inherit; font-size: 14px; cursor: pointer; border: 1px solid var(--divider-color); border-radius: 8px; background: none; color: inherit; padding: 9px 14px; min-height: 40px; }
  button.main { background: var(--primary-color); border-color: var(--primary-color); color: var(--text-primary-color, #fff); font-weight: 500; }
  button:disabled { opacity: .5; cursor: default; }
  button:focus-visible, select:focus-visible, textarea:focus-visible, summary:focus-visible, input:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  .models { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 280px), 1fr)); gap: 2px 16px; max-height: 260px; overflow: auto; margin: 8px 0 16px; }
  .models label { display: flex; align-items: center; gap: 8px; min-height: 36px; font-size: 14px; overflow-wrap: anywhere; }
  .models input { width: 18px; height: 18px; flex: none; accent-color: var(--primary-color); }
  .bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .grow { flex: 1; }
  .scroll { overflow-x: auto; }
  table { border-collapse: collapse; width: 100%; font-size: 14px; }
  th { text-align: left; color: var(--secondary-text-color); font-weight: 500; white-space: nowrap; }
  th, td { padding: 10px 12px 10px 0; border-bottom: 1px solid var(--divider-color); vertical-align: top; }
  .joined > td { border-bottom: 0; padding-bottom: 0; }
  .num { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
  .best { font-weight: 700; color: var(--success-color, #2e7d32); }
  .name { overflow-wrap: anywhere; min-width: 150px; }
  .tag { display: inline-block; font-size: 12px; color: var(--secondary-text-color); border: 1px solid var(--divider-color); border-radius: 6px; padding: 1px 6px; margin-left: 6px; white-space: nowrap; }
  .error { color: var(--error-color, #c62828); overflow-wrap: anywhere; }
  .wrong { background: color-mix(in srgb, var(--error-color, #c62828) 18%, transparent); border-radius: 3px; }
  audio { height: 40px; width: 240px; max-width: 100%; }
  summary { cursor: pointer; padding: 4px 0; }
  .entry { border-top: 1px solid var(--divider-color); padding: 12px 0; margin-top: 12px; line-height: 1.5; overflow-wrap: anywhere; }
  .steps { font-family: var(--ha-font-family-code, monospace); font-size: 12px; line-height: 1.6; margin: 4px 0 0; }
  ol { margin: 8px 0; padding-left: 20px; line-height: 1.45; }
  li { margin-bottom: 8px; }
  code { font-size: 12px; overflow-wrap: anywhere; }
  @media (max-width: 700px) {
    thead { display: none; }
    table, tbody, tr, td { display: block; }
    tr { border-bottom: 1px solid var(--divider-color); padding: 12px 0; }
    tr.joined { border-bottom: 0; padding-bottom: 0; }
    td { border: 0; padding: 3px 0; }
    td.name { font-weight: 500; }
    td.num { text-align: left; }
    td:empty { display: none; }
    td[data-label]::before { content: attr(data-label) ": "; color: var(--secondary-text-color); font-weight: 400; }
    audio { display: block; width: 100%; margin-top: 4px; }
  }
  [hidden] { display: none !important; }
`;

/** Create an element: el("td", { className: "num" }, "text", child, …). */
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key.startsWith("aria-") || key === "role" || key === "for") node.setAttribute(key, value);
    else node[key] = value;
  }
  // append() makes text nodes, so nothing a model says is read as HTML.
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

const words = (text) =>
  text.normalize("NFKC").toLowerCase().replace(/[^\p{L}\p{N}\s_]/gu, " ").split(/\s+/).filter(Boolean);

function audioPlayer(base64, label) {
  const bytes = Uint8Array.from(atob(base64), (char) => char.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], { type: "audio/wav" }));
  return el("audio", { controls: true, preload: "metadata", src: url, "aria-label": label });
}

class MistralModelTest extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._kind = "llm";
    this._selected = {};
    this._results = { llm: [], tts: [], stt: [] };
    this._messages = { llm: null, tts: null, stt: null };
    this._samples = {};
    this._language = null;
    this._runs = 1;
    this._source = "generated";
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (this._menu) this._menu.hass = hass;
    if (first) this._load();
  }

  set narrow(narrow) {
    this._narrow = narrow;
    if (this._menu) this._menu.narrow = narrow;
  }

  connectedCallback() {
    // Home Assistant can put the same element back on the page.
    if (this._info) this._render();
  }

  disconnectedCallback() {
    this._stop();
    this._endRecording(true);
  }

  get _t() {
    return (this._hass?.language || "en").startsWith("de") ? TEXT.de : TEXT.en;
  }

  async _load() {
    try {
      this._info = await this._hass.callWS({ type: "mistral_conversation/test/info" });
    } catch (err) {
      this.shadowRoot.replaceChildren(
        el("style", {}, STYLE),
        el("main", {}, el("p", { className: "error", role: "alert" }, err.message || String(err))),
      );
      return;
    }
    const { models, recommended, current } = this._info;
    this._language ??= this._info.language;
    this._text ??= { tts: { ...this._info.texts.tts }, stt: { ...this._info.texts.stt } };
    this._voice ??= "";
    if (!this._selected.llm) {
      this._selected = {
        llm: new Set(models.llm.filter((m) => recommended.includes(m) || m === current.llm)),
        tts: new Set(models.tts),
        stt: new Set(models.stt),
      };
    }
    this._render();
  }

  // ---------------------------------------------------------------- layout

  _render() {
    const t = this._t;
    this._menu = el("ha-menu-button");
    this._menu.hass = this._hass;
    this._menu.narrow = this._narrow;
    const tabs = Object.entries(t.tabs).map(([kind, label]) =>
      el("button", {
        role: "tab", "aria-selected": String(kind === this._kind), disabled: !!this._running && kind !== this._kind,
        onclick: () => { this._kind = kind; this._render(); },
      }, label));
    // Kept between renders, so a playing result is only paused, never lost.
    this._table ??= el("div", { className: "card scroll" });
    this._status = el("span", { className: "soft", role: "status" });
    this.shadowRoot.replaceChildren(
      el("style", {}, STYLE),
      el("header", {}, this._menu, el("span", {}, t.title)),
      el("main", {},
        el("div", { role: "tablist" }, ...tabs),
        ...(this._kind === "log" ? [this._logView()] : [this._form(), this._table])),
    );
    if (this._kind !== "log") this._renderTable();
  }

  // ------------------------------------------------------------------- log

  _logView() {
    const t = this._t.log;
    this._logList = el("div");
    const card = el("div", { className: "card" },
      el("p", {}, t.intro),
      el("div", { className: "bar" },
        el("button", { onclick: () => this._loadLog() }, t.refresh),
        el("button", { onclick: () => this._copyLog() }, t.copy),
        this._status),
      this._logList);
    this._loadLog();
    return card;
  }

  async _loadLog() {
    try {
      this._log = await this._hass.callWS({ type: "mistral_conversation/log" });
    } catch (err) {
      this._status.textContent = err.message || String(err);
      return;
    }
    const t = this._t.log;
    // Entries that were open stay open.
    const open = new Set([...this._logList.querySelectorAll("details[open]")].map((d) => d.dataset.id));
    this._logList.replaceChildren(...(this._log.length ? this._log.map((item) => {
      const parts = Object.entries(item.times).map(([part, s]) => `${t.parts[part] || part} ${this._seconds(s)}`);
      const steps = el("div", { className: "steps" }, ...item.steps.map((step) =>
        el("div", { className: step.level >= 30 ? "error" : "" },
          el("span", { className: "soft" }, `+${step.at.toFixed(2)} `), step.message)));
      const details = el("details", { open: open.has(item.id) }, el("summary", { className: "soft" }, t.steps), steps);
      details.dataset.id = item.id;
      return el("div", { className: "entry" },
        el("div", { className: "bar" },
          el("strong", {}, new Date(item.began).toLocaleTimeString(this._hass.language)),
          el("span", { className: "tag" }, t.kinds[item.kind] || item.kind),
          el("span", { className: "soft" }, item.belongs_to ? `${item.id} → ${item.belongs_to}` : item.id),
          el("span", { className: "grow" }),
          el("span", { className: "num" }, item.seconds === null ? t.running : this._seconds(item.seconds))),
        item.text ? el("div", {}, item.text) : null,
        item.reply ? el("div", { className: "soft" }, item.reply) : null,
        item.error ? el("div", { className: "error" }, item.error) : null,
        parts.length ? el("div", { className: "soft" }, parts.join(" · ")) : null,
        details);
    }) : [el("p", { className: "soft" }, t.empty)]));
  }

  async _copyLog() {
    const t = this._t.log;
    const text = (this._log || []).slice().reverse().map((item) =>
      [`${item.began} ${item.kind} ${item.id}`, ...item.steps.map((s) => `  +${s.at.toFixed(3)} ${s.message}`)].join("\n")).join("\n\n");
    try {
      await navigator.clipboard.writeText(text);
      this._status.textContent = t.copied;
    } catch {
      this._status.textContent = t.copyFailed;
    }
  }

  _form() {
    const t = this._t;
    const kind = this._kind;
    const info = this._info;
    const locked = !!this._running;

    const language = el("select", {
      disabled: locked,
      onchange: (ev) => { this._language = ev.target.value; this._render(); },
    }, ...[["de", "Deutsch"], ["en", "English"]].map(([value, label]) =>
      el("option", { value, selected: value === this._language }, label)));
    const runs = el("select", {
      disabled: locked, onchange: (ev) => { this._runs = Number(ev.target.value); },
    }, ...[1, 3, 5].map((n) => el("option", { value: n, selected: n === this._runs }, n)));
    const fields = [
      el("label", { className: "field" }, t.language, language),
      el("label", { className: "field" }, t.runs, runs),
    ];

    if (kind === "tts") {
      const name = info.automatic_voice[this._language];
      fields.push(el("label", { className: "field" }, t.voice, el("select", {
        disabled: locked, onchange: (ev) => { this._voice = ev.target.value; },
      },
      el("option", { value: "", selected: !this._voice }, `${name} (${t.automatic})`),
      ...info.voices.map((voice) =>
        el("option", { value: voice.id, selected: voice.id === this._voice }, voice.name)))));
    }
    if (kind === "stt") {
      fields.push(el("label", { className: "field" }, t.source, el("select", {
        disabled: locked, onchange: (ev) => { this._source = ev.target.value; this._render(); },
      }, ...["generated", "noisy", "mine"].map((value) =>
        el("option", { value, selected: value === this._source }, t[value])))));
    }
    if (kind !== "llm") {
      fields.push(el("label", { className: "field wide" },
        kind === "stt" && this._source === "mine" ? t.readAloud : t.text,
        el("textarea", {
          disabled: locked, maxLength: 500, value: this._text[kind][this._language],
          oninput: (ev) => { this._text[kind][this._language] = ev.target.value; },
        })));
    }

    const selected = this._selected[kind];
    const boxes = info.models[kind].map((model) => {
      const box = el("input", {
        type: "checkbox", checked: selected.has(model), disabled: locked,
        onchange: () => { box.checked ? selected.add(model) : selected.delete(model); this._updateStart(); },
      });
      return el("label", {}, box, el("span", {}, model,
        model === info.current[kind] ? el("span", { className: "tag" }, t.inUse) : null));
    });
    const pick = (label, filter) => el("button", {
      disabled: locked,
      onclick: () => {
        selected.clear();
        info.models[kind].filter(filter).forEach((model) => selected.add(model));
        this._render();
      },
    }, label);

    this._start = el("button", { className: "main", onclick: () => this._run() }, t.start);
    const stop = el("button", { hidden: !locked, onclick: () => this._stop() }, t.stop);
    this._start.hidden = locked;
    const form = el("div", { className: "card" },
      el("p", {}, t.intro[kind]),
      el("div", { className: "row" }, ...fields),
      kind === "stt" && this._source === "mine" ? this._recorder(locked) : null,
      el("div", { className: "bar" }, el("strong", {}, t.models),
        kind === "llm" ? pick(t.recommended, (model) => info.recommended.includes(model)) : null,
        pick(t.all, () => true), pick(t.none, () => false)),
      el("div", { className: "models" }, ...boxes),
      el("div", { className: "bar" }, this._start, stop, this._status, el("span", { className: "grow" })),
      el("p", { className: "soft", style: "margin-top:12px" }, t.cost));
    this._updateStart();
    if (locked) this._status.textContent = t.running;
    return form;
  }

  _updateStart() {
    this._start.disabled = this._selected[this._kind].size === 0;
  }

  // ------------------------------------------------------------- microphone

  _recorder(locked) {
    const t = this._t;
    if (!navigator.mediaDevices?.getUserMedia) {
      return el("p", { className: "error" }, t.needHttps);
    }
    const recording = !!this._media;
    return el("div", { className: "row" },
      el("button", {
        disabled: locked, onclick: () => (recording ? this._endRecording() : this._beginRecording()),
      }, recording ? t.stopRecording : t.record),
      this._recording && !recording ? audioPlayer(this._recording.wav, t.recorded) : null);
  }

  async _beginRecording() {
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      this._status.textContent = `${this._t.micFailed} ${err.message}`;
      return;
    }
    const chunks = [];
    const media = new MediaRecorder(stream);
    media.ondataavailable = (ev) => chunks.push(ev.data);
    media.onstop = async () => {
      stream.getTracks().forEach((track) => track.stop());
      if (media.discard) return;
      try {
        this._recording = await toPcm(new Blob(chunks, { type: media.mimeType }));
        this._render();
      } catch (err) {
        this._status.textContent = `${this._t.micFailed} ${err.message}`;
      }
    };
    this._media = media;
    media.start();
    // The integration takes at most 30 seconds.
    this._recordingLimit = setTimeout(() => this._endRecording(), 29000);
    this._render();
  }

  _endRecording(discard = false) {
    if (!this._media) return;
    clearTimeout(this._recordingLimit);
    const media = this._media;
    this._media = null;
    media.discard = discard;
    media.stop();
  }

  // ------------------------------------------------------------------- run

  async _run() {
    const kind = this._kind;
    const t = this._t;
    const message = {
      type: "mistral_conversation/test/run", kind, runs: this._runs, language: this._language,
      models: this._info.models[kind].filter((model) => this._selected[kind].has(model)),
    };
    if (kind !== "llm") message.text = this._text[kind][this._language];
    if (kind === "tts" && this._voice) message.voice = this._voice;
    if (kind === "stt" && this._source === "mine") {
      if (!this._recording) { this._status.textContent = t.needRecording; return; }
      message.audio = this._recording.pcm;
    }
    if (kind === "stt") message.noise = this._source === "noisy";
    this._results[kind] = [];
    this._messages[kind] = null;
    this._samples[kind] = null;
    this._reference = message.text;
    this._running = kind;
    this._render();
    try {
      const unsubscribe = await this._hass.connection.subscribeMessage(
        (event) => this._event(kind, event), message, { resubscribe: false });
      if (this._running) this._unsubscribe = unsubscribe;
      else unsubscribe();
    } catch (err) {
      this._messages[kind] = err.message || String(err);
      this._finish();
    }
  }

  _event(kind, event) {
    const rows = this._results[kind];
    const row = rows.find((item) => item.row === event.row);
    if (event.kind === "start") rows.push({ row: event.row, pending: true, done: 0 });
    else if (event.kind === "progress" && row) row.done = event.done;
    else if (event.kind === "result" && row) Object.assign(row, event, { pending: false });
    else if (event.kind === "sample") this._samples[kind] = event.audio;
    else if (event.kind === "failed") this._messages[kind] = event.error;
    if (event.kind === "done" || event.kind === "failed") this._finish();
    else this._renderTable();
  }

  _stop() {
    this._unsubscribe?.();
    if (this._running) this._finish();
  }

  _finish() {
    const kind = this._running;
    this._running = null;
    this._unsubscribe = null;
    if (kind) this._results[kind] = this._results[kind].filter((row) => !row.pending);
    if (this.isConnected) this._render();
  }

  _inUse(kind, model, mode) {
    return model === this._info.current[kind] && (kind !== "tts" || !mode || mode === this._info.tts_mode);
  }

  async _use(model, mode) {
    const kind = this._kind;
    const message = { type: "mistral_conversation/test/use", kind, model };
    if (kind === "tts") message.mode = mode;
    try {
      await this._hass.callWS(message);
      this._info.current[kind] = model;
      if (kind === "tts") this._info.tts_mode = mode;
      this._render();
      this._status.textContent = `${this._t.used}: ${model}`;
    } catch (err) {
      this._status.textContent = err.message || String(err);
    }
  }

  // --------------------------------------------------------------- results

  _renderTable() {
    const kind = this._kind;
    const t = this._t;
    const rows = this._results[kind];
    const message = this._messages[kind];
    this._table.hidden = !rows.length && !message;
    if (this._table.hidden) return;
    const done = rows.filter((row) => !row.pending && !row.error);
    const lowest = (key) => Math.min(...done.map((row) => row[key] ?? Infinity));
    const highest = (key) => Math.max(...done.map((row) => row[key] ?? -Infinity));
    const time = (row, key, best) => el("td", {
      className: `num${done.length > 1 && row[key] === best ? " best" : ""}`,
    }, this._seconds(row[key]));

    const columns = {
      llm: [t.passed, t.command, t.chat],
      tts: [t.mode, t.first, t.total, t.length, t.listen],
      stt: [t.mode, t.wait, t.accuracy, t.heard],
    }[kind];
    const text = [t.mode, t.listen, t.heard];
    const best = {
      passed: highest("passed"), command: lowest("command"), chat: lowest("chat"),
      first: lowest("first"), total: lowest("total"), wait: lowest("wait"), accuracy: highest("accuracy"),
    };
    const cells = {
      llm: (row) => [
        el("td", { className: `num${done.length > 1 && row.passed === best.passed ? " best" : ""}` },
          `${row.passed} / ${row.total}`),
        time(row, "command", best.command), time(row, "chat", best.chat),
      ],
      tts: (row) => [
        el("td", {}, t[row.mode]), time(row, "first", best.first), time(row, "total", best.total),
        el("td", { className: "num" }, this._seconds(row.duration)),
        el("td", {}, (row.player ??= audioPlayer(row.audio, `${row.model}, ${t[row.mode]}`))),
      ],
      stt: (row) => [
        el("td", {}, t[row.mode]), time(row, "wait", best.wait),
        el("td", { className: `num${done.length > 1 && row.accuracy === best.accuracy ? " best" : ""}` },
          `${Math.round(row.accuracy * 100)} %`),
        el("td", {}, ...this._compare(row.heard)),
      ],
    }[kind];

    const body = [];
    for (const row of rows) {
      const [model, mode] = row.row.split("/");
      const inUse = this._inUse(kind, model, mode);
      const name = el("td", { className: "name" }, model,
        inUse ? el("span", { className: "tag" }, t.inUse) : null);
      const checks = kind === "llm" && row.checks?.length;
      const line = el("tr", { className: checks ? "joined" : "" }, name);
      if (row.pending) {
        const steps = this._info.scenarios * this._runs;
        line.append(el("td", { className: "soft", colSpan: columns.length + 1 },
          kind === "llm" ? `${t.running} ${row.done} / ${steps}` : t.running));
      } else {
        if (row.error) line.append(el("td", { className: "error", colSpan: columns.length }, row.error));
        else line.append(...cells(row));
        // Shown in front of the values where the table has no header row.
        if (!row.error) columns.forEach((label, i) => { line.children[i + 1].dataset.label = label; });
        line.append(el("td", { className: "num action" }, row.error || inUse ? null
          : el("button", { disabled: !!this._running, onclick: () => this._use(model, mode) }, t.use)));
      }
      body.push(line);
      if (checks) {
        const details = (row.details ??= this._details(row));
        body.push(el("tr", {}, el("td", { colSpan: columns.length + 2 }, details)));
      }
    }
    // Moving a player to a new table would stop it: wait until it is paused.
    const playing = rows.find((row) => row.player && !row.player.paused)?.player;
    if (playing) {
      playing.onpause = () => { playing.onpause = null; this._renderTable(); };
      return;
    }
    const sample = this._samples[kind];
    this._table.replaceChildren(...[
      message ? el("p", { className: "error", role: "alert" }, `${t.failed} ${message}`) : null,
      sample ? el("div", { className: "row" }, el("span", { className: "soft" }, t.tested),
        audioPlayer(sample, t.tested)) : null,
      rows.length ? el("table", {},
        el("thead", {}, el("tr", {}, el("th", {}, t.model),
          ...columns.map((label) => el("th", { className: text.includes(label) ? "" : "num" }, label)),
          el("th"))),
        el("tbody", {}, ...body)) : null,
      rows.length ? el("p", { className: "soft", style: "margin-top:12px" }, t.hint[kind]) : null,
    ].filter(Boolean));
  }

  _details(row) {
    const t = this._t;
    return el("details", {}, el("summary", { className: "soft" }, t.details),
      el("ol", {}, ...row.checks.map((check) => el("li", {},
        `${check.ok ? "✓" : "✗"} ${check.request}`, el("br"),
        el("code", {}, check.calls.join(", ") || t.noTools), el("br"),
        el("span", { className: check.ok ? "soft" : "error" }, check.answer || "–")))));
  }

  /** The heard text, with the words that are not in the reference marked. */
  _compare(heard) {
    const left = words(this._reference || "");
    const marked = [];
    for (const part of heard.split(/(\s+)/)) {
      const [word] = words(part);
      const index = word ? left.indexOf(word) : -1;
      if (word && index < 0) marked.push(el("span", { className: "wrong" }, part));
      else marked.push(part);
      if (index >= 0) left.splice(index, 1);
    }
    return marked;
  }

  _seconds(value) {
    if (value === null || value === undefined) return "–";
    const number = value.toLocaleString(this._hass.language, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return `${number} ${this._t.seconds}`;
  }
}

/** Decode a recording to 16 kHz 16-bit mono, as the integration expects it. */
async function toPcm(blob) {
  const context = new AudioContext();
  const decoded = await context.decodeAudioData(await blob.arrayBuffer());
  await context.close();
  const rate = 16000;
  const offline = new OfflineAudioContext(1, Math.max(1, Math.ceil(decoded.duration * rate)), rate);
  const source = offline.createBufferSource();
  source.buffer = decoded;
  source.connect(offline.destination);
  source.start();
  const samples = (await offline.startRendering()).getChannelData(0);

  const wav = new DataView(new ArrayBuffer(44 + samples.length * 2));
  const ascii = (offset, value) => [...value].forEach((c, i) => wav.setUint8(offset + i, c.charCodeAt(0)));
  ascii(0, "RIFF"); wav.setUint32(4, 36 + samples.length * 2, true); ascii(8, "WAVEfmt ");
  wav.setUint32(16, 16, true); wav.setUint16(20, 1, true); wav.setUint16(22, 1, true);
  wav.setUint32(24, rate, true); wav.setUint32(28, rate * 2, true);
  wav.setUint16(32, 2, true); wav.setUint16(34, 16, true);
  ascii(36, "data"); wav.setUint32(40, samples.length * 2, true);
  samples.forEach((s, i) => wav.setInt16(44 + i * 2, Math.max(-1, Math.min(1, s)) * 32767, true));

  const encode = (bytes) => {
    let binary = "";
    for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    return btoa(binary);
  };
  const bytes = new Uint8Array(wav.buffer);
  return { pcm: encode(bytes.subarray(44)), wav: encode(bytes) };
}

if (!customElements.get("mistral-model-test")) {
  customElements.define("mistral-model-test", MistralModelTest);
}
