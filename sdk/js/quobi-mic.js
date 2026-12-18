// quobi-mic.js: talk to Quobi's dictation API from a web page.
// Plain ES module, no dependencies, no build step. MIT-style: copy it into
// your app. Canonical copy: sdk/js/quobi-mic.js in the Quobi repo.
//
//   import { QuobiMic } from "./quobi-mic.js";
//   const mic = new QuobiMic({ baseUrl, token, client: "my-app",
//                              onState: (s) => ..., onLevel: (rms) => ... });
//   await mic.start();             // asks for the microphone, starts recording
//   const text = await mic.stop(); // sends the clip to Quobi, returns clean text

const TARGET_RATE = 16000;

/** An error from Quobi or from getting to it. `code` is one of the API's
 *  error codes, or "unreachable" / "mic_denied" / "audio_setup" / "http_<status>". */
export class QuobiError extends Error {
  constructor(code, message, status = 0) {
    super(message);
    this.name = "QuobiError";
    this.code = code;
    this.status = status;
  }
}

/** Mono float samples in [-1, 1] at `inputRate` -> 16-bit PCM WAV at
 *  `outputRate` (linear-interpolation resampling). */
export function encodeWav(samples, inputRate, outputRate = TARGET_RATE) {
  const ratio = inputRate / outputRate;
  const n = ratio === 1 ? samples.length : Math.floor(samples.length / ratio);
  const buf = new ArrayBuffer(44 + n * 2);
  const v = new DataView(buf);
  const ascii = (off, s) => { for (let i = 0; i < s.length; i++) v.setUint8(off + i, s.charCodeAt(i)); };
  ascii(0, "RIFF");
  v.setUint32(4, 36 + n * 2, true);
  ascii(8, "WAVE");
  ascii(12, "fmt ");
  v.setUint32(16, 16, true);          // fmt chunk size
  v.setUint16(20, 1, true);           // PCM
  v.setUint16(22, 1, true);           // mono
  v.setUint32(24, outputRate, true);
  v.setUint32(28, outputRate * 2, true);
  v.setUint16(32, 2, true);           // block align
  v.setUint16(34, 16, true);          // bits per sample
  ascii(36, "data");
  v.setUint32(40, n * 2, true);
  for (let i = 0; i < n; i++) {
    const pos = i * ratio;
    const i0 = Math.floor(pos);
    const i1 = Math.min(i0 + 1, samples.length - 1);
    let s = samples[i0] + (samples[i1] - samples[i0]) * (pos - i0);
    s = Math.max(-1, Math.min(1, s));
    v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return buf;
}

/** Thin client for the HTTP API. */
export class QuobiClient {
  constructor({ baseUrl, token, client = "web", style } = {}) {
    this.baseUrl = String(baseUrl || "").replace(/\/+$/, "");
    this.token = token;
    this.client = client;
    this.style = style;
  }

  async _request(path, { method = "GET", body, contentType, style } = {}) {
    const s = style ?? this.style;
    const url = `${this.baseUrl}${path}${s ? `?style=${encodeURIComponent(s)}` : ""}`;
    const headers = { Authorization: `Bearer ${this.token}`, "X-Quobi-Client": this.client };
    if (contentType) headers["Content-Type"] = contentType;
    let res;
    try {
      res = await fetch(url, { method, headers, body });
    } catch {
      throw new QuobiError(
        "unreachable",
        `Can't reach Quobi at ${this.baseUrl}. Check Quobi is running with the API on, ` +
          `and if it uses HTTPS open ${this.baseUrl}/ once in this browser to trust its certificate.`,
      );
    }
    let data = null;
    try { data = await res.json(); } catch { /* not JSON */ }
    if (!res.ok) {
      if (data && data.error) throw new QuobiError(data.error, data.message || data.error, res.status);
      throw new QuobiError(`http_${res.status}`, `Quobi answered HTTP ${res.status}.`, res.status);
    }
    return data;
  }

  /** { ok, version, stt, cleanup } */
  health() {
    return this._request("/v1/health");
  }

  /** WAV (ArrayBuffer or Blob) -> { text, raw, cleaned, ms } */
  dictate(wav, { style } = {}) {
    return this._request("/v1/dictate", { method: "POST", body: wav, contentType: "audio/wav", style });
  }

  /** Text -> { text, raw, cleaned, ms } */
  clean(text, { style } = {}) {
    return this._request("/v1/clean", {
      method: "POST", body: JSON.stringify({ text }), contentType: "application/json", style,
    });
  }
}

// Captures raw PCM on the audio thread and posts it to the page.
const WORKLET = `
class QuobiCapture extends AudioWorkletProcessor {
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch) this.port.postMessage(ch.slice(0));
    return true;
  }
}
registerProcessor("quobi-capture", QuobiCapture);
`;

/** Record from the browser's microphone and get Quobi-cleaned text back.
 *  States: "idle" | "starting" | "recording" | "processing" | "error". */
export class QuobiMic {
  constructor({ baseUrl, token, client = "web", style, onState, onLevel } = {}) {
    this.api = new QuobiClient({ baseUrl, token, client, style });
    this.onState = onState || (() => {});
    this.onLevel = onLevel || (() => {});
    this.state = "idle";
    this._chunks = [];
    this._ctx = null;
    this._stream = null;
    this._node = null;
    this._lastLevel = 0;
    this._starting = null;
    this._cancelled = false;
  }

  _set(state) {
    this.state = state;
    this.onState(state);
  }

  _push(samples) {
    this._chunks.push(samples);
    const now = performance.now();
    if (now - this._lastLevel >= 50) {
      this._lastLevel = now;
      let sum = 0;
      for (let i = 0; i < samples.length; i++) sum += samples[i] * samples[i];
      this.onLevel(Math.min(1, Math.sqrt(sum / (samples.length || 1))));
    }
  }

  /** Ask for the microphone and start recording. Calling it again while it
   *  is starting or recording does nothing (the microphone opens once). */
  start() {
    if (this._starting) return this._starting;
    if (this.state === "recording" || this.state === "processing") return Promise.resolve();
    this._cancelled = false;
    this._starting = this._start().finally(() => { this._starting = null; });
    return this._starting;
  }

  async _start() {
    this._chunks = [];
    this._set("starting");
    try {
      this._stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      });
    } catch (e) {
      this._set("error");
      if (e && (e.name === "NotAllowedError" || e.name === "SecurityError")) {
        throw new QuobiError("mic_denied",
          "The browser blocked the microphone. Allow it for this page (it must be served over HTTPS or localhost).");
      }
      throw new QuobiError("mic_denied", `Couldn't open the microphone: ${e && e.message ? e.message : e}`);
    }
    if (this._cancelled) { this._release(); this._set("idle"); return; }
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      this._ctx = new Ctx();
      // Created after an await, so some browsers start it suspended (silence).
      if (this._ctx.state === "suspended") await this._ctx.resume();
      const source = this._ctx.createMediaStreamSource(this._stream);
      this._node = await this._workletNode();
      if (!this._node) {
        // No AudioWorklet, or the page's CSP blocks blob: scripts.
        this._node = this._ctx.createScriptProcessor(4096, 1, 1);
        this._node.onaudioprocess = (ev) => this._push(new Float32Array(ev.inputBuffer.getChannelData(0)));
        this._node.connect(this._ctx.destination);
      }
      source.connect(this._node);
    } catch (e) {
      this._release();
      this._set("error");
      throw new QuobiError("audio_setup", `Couldn't start recording: ${e && e.message ? e.message : e}`);
    }
    if (this._cancelled) { this._release(); this._set("idle"); return; }
    this._set("recording");
  }

  async _workletNode() {
    if (!this._ctx.audioWorklet || typeof AudioWorkletNode === "undefined") return null;
    const url = URL.createObjectURL(new Blob([WORKLET], { type: "application/javascript" }));
    try {
      await this._ctx.audioWorklet.addModule(url);
      const node = new AudioWorkletNode(this._ctx, "quobi-capture");
      node.port.onmessage = (ev) => this._push(ev.data);
      return node;
    } catch {
      return null;
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  _release() {
    if (this._node) { try { this._node.disconnect(); } catch { /* already */ } }
    if (this._stream) this._stream.getTracks().forEach((t) => t.stop());
    const rate = this._ctx ? this._ctx.sampleRate : TARGET_RATE;
    if (this._ctx) this._ctx.close();
    this._node = this._stream = this._ctx = null;
    return rate;
  }

  /** Stop recording, send the clip, resolve with the cleaned text ("" if no
   *  speech was heard). */
  async stop() {
    if (this._starting) {
      try { await this._starting; } catch { return ""; }
    }
    if (this.state !== "recording") return "";
    const rate = this._release();
    const total = this._chunks.reduce((n, c) => n + c.length, 0);
    const samples = new Float32Array(total);
    let off = 0;
    for (const c of this._chunks) { samples.set(c, off); off += c.length; }
    this._chunks = [];
    this._set("processing");
    try {
      const r = await this.api.dictate(encodeWav(samples, rate));
      this._set("idle");
      return r.text;
    } catch (e) {
      this._set("error");
      throw e;
    }
  }

  /** Stop recording and throw the clip away. */
  cancel() {
    if (this._starting) { this._cancelled = true; return; }
    if (this.state !== "recording") return;
    this._release();
    this._chunks = [];
    this._set("idle");
  }
}
