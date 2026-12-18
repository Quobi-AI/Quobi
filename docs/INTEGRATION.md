# Quobi integration guide

This guide is for developers and coding agents adding Quobi dictation to an
app: a web console, an internal tool, a script. Everything needed is here: the
HTTP contract, a drop-in browser module, a mic-button recipe and the gotchas.

## What Quobi is

Quobi is on-device dictation for Linux. The Quobi daemon runs NVIDIA Parakeet
speech-to-text on the CPU, then a small cleanup model (Quill, via llama.cpp)
that strips filler words, fixes punctuation and repairs false starts. With its
**dictation API** turned on, any app on the same network can send it audio (or
text) and get the cleaned text back. Nothing leaves the Quobi machine: no
cloud, no account.

Quick start:

1. On the Quobi machine, open Quobi → **Settings → Developer API**, turn it on,
   and pick **HTTPS** or **HTTP** (see below).
2. Copy the **URL** (for example `https://<quobi-ip>:7393`) and the **token**.
3. In the browser that will use it, open `https://<quobi-ip>:7393/` once and
   accept the certificate warning (HTTPS mode only).
4. Add the mic button using the module and recipe below.

The API is Linux-only and off by default.

## Turning it on, and HTTPS vs HTTP

Settings → Developer API shows:

- **On/off.** The daemon restarts when you change it.
- **Mode.**
  - **HTTPS** (default): required when your app's page is served over
    `https://`. Browsers block an `https://` page from calling a plain
    `http://` API ("mixed content").
  - **HTTP**: for apps served over plain `http://` and for scripts or servers.
- **URL(s).** One per network address of the Quobi machine. Use the one your
  app's machine can reach.
- **Token.** Every request must send it. **Regenerate** invalidates the old one.
- **Port.** 7393 by default.

Pick the mode to match the page: an `https://` page must use HTTPS mode. An
`http://` page can use either.

## One-time certificate trust (HTTPS mode)

Quobi makes its own self-signed certificate, valid for the machine's network
addresses, its hostname and `localhost`. Browsers don't trust it until you say
so, once per browser:

1. Open `https://<quobi-ip>:7393/` in that browser.
2. Accept the warning ("Advanced → Proceed" or similar).
3. The page says **"Quobi API is reachable"**. Close it.

If you skip this, every request fails in `fetch` with a bare network error
(not an HTTP status). `quobi-mic.js` turns that into a `QuobiError` with code
`unreachable` and a message telling the user to open that URL.

If the Quobi machine's address changes, use **Settings → Regenerate
certificate** and trust it again. You can also supply your own certificate:
set `[api] cert` and `key` to PEM files in Quobi's `config.toml`.

## API reference

Base URL: `https://<quobi-ip>:7393` (or `http://` in HTTP mode).

Every endpoint except `OPTIONS` and `GET /` requires:

```
Authorization: Bearer <token>
```

Optional on every request: `X-Quobi-Client: <app-name>` (up to 64 characters).
It labels the dictation in Quobi's History. Without it the label is `unknown`.

CORS is handled for you: every response carries
`Access-Control-Allow-Origin: *`, and preflight (`OPTIONS`) is answered without
a token. The token is what controls access.

### `GET /v1/health`

```json
{ "ok": true, "version": "0.3.0", "stt": "ready", "cleanup": "loaded" }
```

`cleanup` is `"unloaded"` when the cleanup model is turned off in Quobi; text
then comes back uncleaned (`"cleaned": false`).

### `POST /v1/dictate?style=<style>`

- Body: a WAV file. Send **16-bit PCM, mono, 16 kHz**. Other sample rates and
  stereo are accepted, but 16 kHz mono is smallest and fastest.
- Header: `Content-Type: audio/wav`.
- `style` (optional): `verbatim`, `tidy` or `formatted`. Without it Quobi uses
  the user's own style. A style above what the loaded model supports is
  lowered to the model's highest.
  - `verbatim`: the exact words; only filler, punctuation and capitals change.
  - `tidy`: light grammar fixes, merged fragments, same meaning.
  - `formatted`: tidy, plus lists and paragraphs when dictated.
- Limit: 5 minutes of audio per request.

Response `200`:

```json
{ "text": "Let's ship it on Friday.", "raw": "um let's ship it on friday", "cleaned": true, "ms": 412 }
```

`text` is the result to insert. `raw` is the speech-to-text output before
cleanup. `ms` is Quobi's processing time. If no speech was heard, the response
is still `200` with `"text": ""`: treat it as "nothing to insert", not an error.

### `POST /v1/clean?style=<style>`

Clean text you already have.

- Body: `{ "text": "um so we we should ship it" }`, with
  `Content-Type: application/json`.
- Limit: 12,000 characters.

Response `200`: same shape as `/v1/dictate`.

### `GET /`

No token. A small HTML page used for the certificate trust step.

### Errors

Errors are JSON: `{ "error": "<code>", "message": "<text for people>" }`.

| Status | `error` | Meaning |
|---|---|---|
| 400 | `bad_audio` | The body isn't a readable 16-bit PCM WAV, or has no audio. |
| 400 | `bad_request` | Bad JSON, missing `text`, an unknown `style`, or a body cut short. |
| 401 | `unauthorized` | Token missing or wrong. |
| 404 | `not_found` | No such endpoint. |
| 411 | `length_required` | A POST without `Content-Length`. Browsers always send it. |
| 413 | `too_large` | Audio over 5 minutes, text over 12,000 characters, or a body over 64 MiB. |
| 500 | `engine_error` | Quobi failed to process the request. Details are in Quobi's log. |

Requests are never refused because Quobi is busy. Hotkey dictations and API
requests run at the same time.

Quobi closes connections that stall: the TLS handshake and headers must
arrive within 10 seconds, and the body within 120 seconds. Each client address
can hold up to 8 connections at once. Browsers handle this on their own.

### Smoke test with curl

```sh
T=<token>
# HTTPS mode, trusting Quobi's certificate for this one call (-k):
curl -k -H "Authorization: Bearer $T" https://<quobi-ip>:7393/v1/health
curl -k -H "Authorization: Bearer $T" -H "Content-Type: audio/wav" \
     -H "X-Quobi-Client: curl" --data-binary @clip.wav \
     "https://<quobi-ip>:7393/v1/dictate?style=tidy"
curl -k -H "Authorization: Bearer $T" -H "Content-Type: application/json" \
     -d '{"text":"um so we we should ship it friday"}' https://<quobi-ip>:7393/v1/clean

# HTTP mode:
curl -H "Authorization: Bearer $T" http://<quobi-ip>:7393/v1/health
```

Instead of `-k` you can pass `--cacert cert.pem`, using the certificate from
`~/.local/share/voice-type/api/cert.pem` on the Quobi machine.

## The browser module: `quobi-mic.js`

Copy this file into your app as `quobi-mic.js`. It is a plain ES module with
no dependencies and no build step. The canonical copy is
`sdk/js/quobi-mic.js` in the Quobi repository.

It exports:

- `QuobiMic({ baseUrl, token, client, style, onState, onLevel })`: records
  from the microphone.
  - `start()` asks for the mic and starts recording.
  - `stop()` sends the clip and resolves with the cleaned text (`""` when no
    speech was heard).
  - `cancel()` throws the recording away.
  - `onState(state)` reports `"idle" | "starting" | "recording" | "processing" | "error"`.
    `"starting"` covers the permission prompt; clicking again then does nothing.
  - `onLevel(rms)` reports the input level, 0 to 1, about every 50 ms.
- `QuobiClient({ baseUrl, token, client, style })`, with `health()`,
  `dictate(wav)` and `clean(text)`: the raw API.
- `QuobiError`, which has `code` (an API error code, or `unreachable` /
  `mic_denied` / `audio_setup` / `http_<status>`) and `status`.
- `encodeWav(samples, inputRate)`: mono float samples to a 16 kHz WAV.

The module records raw PCM with an `AudioWorklet`. It falls back to
`ScriptProcessorNode` when there's no worklet support, or when the page's
Content-Security-Policy blocks `blob:` scripts. It converts the recording to
16 kHz mono 16-bit WAV in the browser and posts it. It stops the microphone
when recording ends, is cancelled, or fails to start, so the browser's mic
indicator turns off.

```js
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
```

## Recipe: a mic button next to a message box

This is framework-neutral DOM code. Adapt it to React, Vue or anything else:
the same states apply.

```html
<div class="composer">
  <textarea id="message" rows="3"></textarea>
  <button id="mic" type="button" aria-label="Dictate">🎤</button>
  <span id="mic-status" role="status"></span>
</div>
```

```js
import { QuobiMic } from "./quobi-mic.js";

// Base URL and token come from your app's settings, never from source code.
const settings = JSON.parse(localStorage.getItem("quobi") || "{}"); // { baseUrl, token }

const input = document.getElementById("message");
const button = document.getElementById("mic");
const status = document.getElementById("mic-status");
let errorTimer;

const mic = new QuobiMic({
  baseUrl: settings.baseUrl,
  token: settings.token,
  client: "my-app",
  onState(state) {
    button.dataset.state = state;           // style [data-state="recording"] etc.
    button.disabled = state === "processing";
    button.setAttribute("aria-pressed", String(state === "recording"));
    if (state === "starting") status.textContent = "Opening microphone…";
    else if (state === "recording") status.textContent = "Listening…";
    else if (state === "processing") status.textContent = "Cleaning up…";
    else if (state === "idle") status.textContent = "";
  },
  onLevel(rms) {
    button.style.setProperty("--level", rms.toFixed(2)); // optional level meter
  },
});

function insertAtCaret(el, text) {
  if (!text) return;
  const start = el.selectionStart ?? el.value.length;
  const end = el.selectionEnd ?? el.value.length;
  const before = el.value.slice(0, start);
  const sep = before && !/\s$/.test(before) ? " " : "";
  el.value = before + sep + text + el.value.slice(end);
  const caret = start + sep.length + text.length;
  el.setSelectionRange(caret, caret);
  el.dispatchEvent(new Event("input", { bubbles: true })); // let frameworks see it
  el.focus();
}

function showError(message) {
  status.textContent = message;
  clearTimeout(errorTimer);
  errorTimer = setTimeout(() => { status.textContent = ""; }, 4000);
}

button.addEventListener("click", async () => {
  try {
    if (mic.state === "recording" || mic.state === "starting") {
      insertAtCaret(input, await mic.stop());
    } else {
      await mic.start();
    }
  } catch (e) {
    showError(e.message);
  }
});

// Optional: Escape cancels a recording.
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && (mic.state === "recording" || mic.state === "starting")) mic.cancel();
});
```

Behaviour to keep:

- A click toggles recording on and off.
- While recording, show it (the `data-state` attribute, and "Listening…").
- While processing, disable the button and show "Cleaning up…".
- On success, insert the text at the caret and fire an `input` event so
  React/Vue state picks it up.
- Show errors for about 4 seconds. `QuobiError.message` is already written
  for people.

## Where to keep the URL and token

- Keep them in the app's own settings (a settings screen saved in its backend
  or `localStorage`) or in environment config.
- **Never commit the token to source control.** Anyone with the token and
  network access to the Quobi machine can use its API.
- If the token leaks, use **Regenerate** in Quobi's Settings. The old token
  stops working right away.

## Gotchas

- **Mixed content.** An `https://` page can only call Quobi in HTTPS mode.
- **Certificate not trusted yet.** The symptom is `QuobiError` with code
  `unreachable` (a bare network error in `fetch`). Fix: open `<baseUrl>/` once
  in that browser.
- **Microphone permission.** Browsers only give a page the microphone in a
  secure context: the page itself must be `https://` or `localhost`. That is
  about your app's page, not about Quobi.
- **Firewall.** If other machines can't reach the port, open it on the Quobi
  machine:
  - ufw: `sudo ufw allow 7393/tcp`
  - firewalld: `sudo firewall-cmd --add-port=7393/tcp --permanent && sudo firewall-cmd --reload`
- **Quobi must be running** with the API on. `GET /v1/health` is a cheap check
  at startup.
- **Length.** Up to 5 minutes of audio per request. For longer recordings,
  split them and send the pieces in order.
- **The first request after Quobi starts is slower** (several seconds) while
  the cleanup model warms up. After that a short dictation takes well under a
  second.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `unreachable` | Certificate not trusted; Quobi not running; API off; firewall; wrong address | Open `<baseUrl>/` in the browser; check Settings → Developer API shows a URL; open the port |
| `401 unauthorized` | Token missing, mistyped or regenerated | Copy the token again from Settings |
| `413 too_large` | Over 5 minutes of audio, or over 12,000 characters of text | Split the input |
| `mic_denied` | The page isn't `https://`/`localhost`, or the user blocked the mic | Serve the page securely; allow the mic in the browser's site settings |
| `audio_setup` | The browser opened the mic but couldn't set up audio capture | Reload the page; try another browser |
| `"text": ""` | No speech was heard | Check the input level (`onLevel`) and the browser's chosen microphone |
| `"cleaned": false` | Quobi's cleanup model is off or failed | Turn cleanup on in Quobi's Settings; the raw text is still returned |
