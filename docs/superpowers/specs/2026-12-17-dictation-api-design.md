# Quobi Dictation API (SDK foundation) — Design

Date: 2026-12-17
Status: approved — ready for implementation plan

## Intent

Quobi can only be used one way today. You hold the hotkey on this machine, talk
into this machine's mic, and the text is pasted into the focused window. The
maintainers want other software to plug into Quobi's engine (Parakeet speech-to-text,
then Quill cleanup), and this API is the foundation of a future Quobi SDK.

It is a **LAN service**: any app on any machine on the LAN can use it, not just
one console. The first consumer is a **development web UI console** in the browser. It is
opened in a browser, often **from another computer on the LAN**. On that computer
the hotkey can't help: it lives on the Quobi box and listens to the Quobi box's
mic. The goal is a **mic button next to the console's message pill** that
works like the voice button in ChatGPT or Claude. You press it, talk, and clean
text lands in the message box.

## Deliverables (scope)

1. **A local HTTP API inside the running `voice-type` daemon**: audio in, clean text out.
2. **An on/off switch with port and token** in the desktop app's Settings.
3. **An integration guide** (`docs/INTEGRATION.md`) written for *another coding
   agent* to read. The maintainer hands it to the console's agent (or any other app's agent), and that agent
   wires the button into the console on its own. The guide must be complete
   enough that the agent needs nothing else. That means copy-paste browser code
   for recording, converting to WAV, calling the API and handling errors.

**Not in scope:** touching the console's code. Quobi builds the API and the guide
only.

## Goals

- A browser on another LAN machine can record from its own mic and get cleaned
  text back in about the time the hotkey path takes (under 1s for STT, plus
  about 1s for cleanup on a typical clip).
- The API reuses the models the daemon has already loaded: no second copy, no
  extra RAM or VRAM.
- The output matches hotkey dictation: same cleanup, same spoken-symbol
  normalization, same personal corrections.
- It is off by default. When it is on, every request needs a token.

## Non-goals (for this pass)

- Streaming or partial results, and remote start/stop of the daemon's own
  recording. Both come later on the same front door.
- An embeddable Python/native library.
- Windows and macOS. This API is **Linux-only** (decision). On other
  platforms the `[api]` section is ignored and the Settings card is hidden.
- Saving audio from API dictations (decision: history yes, audio no).
- Server-side audio decoding (no ffmpeg). The client sends WAV.

## Repo constraint

This repo is public. Nothing machine-specific goes into it: no real IPs,
hostnames, usernames, home paths, tokens, certificates or names of private apps.
Examples use placeholders such as `<quobi-ip>`, `192.0.2.10` (documentation
range) and `my-app`. Generated certs and tokens live only under the user's data
dir and are covered by `.gitignore` if ever written inside the repo.

## Anti-goals (failure even if it "works")

- Anything that changes the hotkey path's behaviour, or makes a hotkey dictation
  fail or be refused because an API request is running (and vice versa).
- An API that is on, or open without a token, by default.
- Loading a second Parakeet or llama-server instance.
- A guide that leaves the console agent guessing (audio format, CORS, auth
  header, error shapes).

## Approaches considered

| Approach | Trade-off | Verdict |
|---|---|---|
| **A. HTTP server inside the existing daemon** | Reuses the loaded Parakeet + llama-server; one process; small code | **Picked** |
| B. Separate `quobi-server` process | Clean separation, but a second copy of both models fights the daemon for memory/GPU and the llama port | Rejected |
| C. Browser calls llama-server directly + separate STT | Exposes the raw LLM, splits the pipeline, and duplicates cleanup logic in every client | Rejected |

## Design

### Server

- A stdlib `http.server.ThreadingHTTPServer` on a daemon thread, started from
  `__main__.main()` after the pipeline is built. No new dependencies.
- Config, as a new `[api]` section in `config.toml`:
  ```toml
  [api]
  enabled = false
  host = "0.0.0.0"     # LAN-reachable when enabled
  port = 7393
  token = ""           # generated on first enable; never logged
  tls = true           # true = HTTPS mode, false = HTTP mode
  cert = ""            # optional: your own PEM cert; empty = Quobi's self-signed
  key = ""             # optional: matching PEM key
  ```
- **Two modes (decision: both).**
  - **HTTPS mode (the default when enabled).** This is required for any app served
    over `https://`, including a typical web console: an HTTPS page can't call a
    plain-HTTP API, because browsers block it as mixed content. If `cert`/`key`
    are empty, Quobi generates a self-signed certificate on first enable by
    running the `openssl` CLI. The certificate is valid for 10 years, and its
    SAN covers the machine's LAN IPs, its hostname and `localhost`. It is stored
    under `~/.local/share/voice-type/api/`. When the LAN IP changes, Settings
    offers "Regenerate certificate". Each browser has to trust the certificate
    once, by opening `https://<quobi-ip>:<port>/` and accepting the warning. That
    `/` page needs no token and only says the certificate is accepted, with a
    link back. The guide spells this out.
  - **HTTP mode.** This is for apps served over plain `http://` and for
    non-browser clients such as scripts or servers. There is no certificate step.
- If `openssl` is missing, enabling HTTPS mode with no `cert`/`key` fails with a
  clear message in Settings, not a silent fallback to HTTP.
- Turning it on or off, or changing the port or token, restarts the daemon. That
  is the same restart path the desktop app already uses. No live reload is needed.
- The server calls a new **headless** pipeline entry point, so no recorder,
  indicator, output or paste is involved. Refactor the post-transcription steps
  of `Pipeline._finalize` (cleanup → `normalize_symbols` → `apply_corrections`)
  into a shared function that both the hotkey path and the API call. The hotkey
  path must behave exactly as before.
- **Style per request:** `Formatter`'s style is fixed by the system prompt it is
  built with. Keep a `Formatter` per style (they are cheap: a prompt string and an
  HTTP session), all pointing at the same llama-server. If cleanup is unloaded
  (`set_formatter(None)`), the API returns the raw transcript with
  `"cleaned": false`.
- **Concurrency (decision: everything runs at once, no "busy").** Hotkey
  dictations and any number of API requests run side by side. Nothing is
  refused; work is shared at a fine grain:
  - **Speech-to-text.** `ParakeetTranscriber` serializes decodes behind its own
    lock today, and decodes are short because Parakeet runs at more than 20× real
    time. The API splits uploaded audio into the same `chunk_sec` chunks the
    hotkey recorder uses and submits them to the shared transcribe pool. Hotkey
    and API chunks then interleave, and a long API clip can't hold the recognizer
    for long. The lock stays.
  - **Cleanup.** llama-server is launched with `--parallel 1` today, so cleanups
    queue. Change it to `--parallel 2` and double `-c` from 4096 to 8192, so each
    slot keeps today's 4096-token context. Two cleanups then generate at once
    (for example, a hotkey dictation and a console message). A third waits
    inside llama-server, which queues requests; that is a wait, never a refusal.
    The extra KV cache costs a few hundred MB of VRAM at most for the Quill
    sizes. Record the actual figure in the plan.
  - The speed of the hotkey path when nothing else is running must not change.
- **History (decision).** Every dictation that goes through Quobi is saved
  to history, whatever the source. Add a `source` field to history records:
  `"hotkey"` (the default for old records) or `"api"`, plus an optional
  `client` label taken from an `X-Quobi-Client` request header (for example
  `"dev-console"`). The History view shows the source. **API audio is never
  saved:** API records have `audio: ""`, so they have no retry button. `/v1/clean`
  calls are saved as well, with `kind` set to `"clean"`.
- **CORS:** the console is served from a different origin and sends an
  `Authorization` header, so the server must answer `OPTIONS` preflight and send
  `Access-Control-Allow-Origin: *` plus `Access-Control-Allow-Headers:
  Authorization, Content-Type`. The token is what controls access, so the origin
  doesn't need to.
- **Limits:** reject audio longer than 5 minutes (about 9.6 MB of 16 kHz mono
  16-bit WAV) with 413. Five minutes keeps the cleaned text inside one 4096-token
  slot. Reject `/v1/clean` text over 12,000 characters.

### Endpoints (v1)

All endpoints except `OPTIONS` require `Authorization: Bearer <token>`. If the
token is missing or wrong, the response is `401 {"error": "unauthorized"}`.

**`GET /v1/health`**
```json
{ "ok": true, "version": "0.2.0", "stt": "ready", "cleanup": "loaded" | "unloaded" }
```

**`POST /v1/dictate?style=tidy`**
- Body: `Content-Type: audio/wav`, 16-bit PCM, mono, 16 kHz. The server also
  accepts other sample rates or stereo if Parakeet's loader handles them, but the
  guide tells clients to send 16 kHz mono.
- `style` is `verbatim`, `tidy` or `formatted`, and is optional. If omitted, the
  user's configured style is used.
- `200`:
  ```json
  { "text": "Cleaned text.", "raw": "cleaned text um", "cleaned": true, "ms": 1240 }
  ```
- If no speech is detected, the response is `200` with `"text": ""`. That is not
  an error, because the user may have pressed the button and said nothing.
- `400` for audio that is not WAV or can't be decoded, `413` for audio over 5
  minutes, and `503` while the daemon is still loading Parakeet. There is no
  "busy" error.

**`POST /v1/clean?style=tidy`** (cheap to add, and requested)
- Body: `{ "text": "..." }`. Response: `{ "text": "...", "cleaned": true }`.

Errors always come back as `{ "error": "<code>", "message": "<human text>" }`.

### Desktop app (Settings)

A new "Developer API" card in `SettingsView.tsx` with:

- an on/off toggle;
- an HTTPS / HTTP mode switch;
- the LAN URL, `https://<lan-ip>:<port>` or `http://…`, with a copy button and
  an "Open to trust certificate" link in HTTPS mode;
- "Regenerate certificate" (HTTPS mode, self-signed only);
- the token, masked, with copy and regenerate buttons;
- the port field.

Rust commands go in `settings.rs`, following the existing `toml_edit` pattern.
When the API is enabled and `token` is empty, the **daemon** generates a token
(32 random bytes, hex-encoded) at startup and writes it to `config.toml`;
"regenerate" in Settings clears the token and restarts the daemon. The daemon
writes `api-state.json` (state, scheme, LAN URLs, error; never the token) for
Settings to display.

### Integration guide (`docs/INTEGRATION.md`)

The guide is written for a coding agent. It contains:

1. What Quobi is in one paragraph, and the base URL and token (where to find them
   in Settings).
2. The endpoint reference above.
3. **A drop-in browser module** (plain ES module, no build step, no
   dependencies) with this API:
   `QuobiMic({ baseUrl, token, style })` → `start()`, `stop() → Promise<string>`,
   `cancel()`, and `onLevel` / `onState` callbacks. It records with
   `getUserMedia`, captures PCM through an `AudioWorklet` (or
   `ScriptProcessor` as a fallback), downsamples to 16 kHz mono 16-bit WAV in the
   browser, and POSTs it.
4. A recipe for the button: put a mic button next to the message input; a click
   toggles start/stop; show a recording state; on stop, insert the text at the
   cursor; show errors briefly.
5. A gotchas section:
   - Pick the mode to match the page: an `https://` app must use Quobi's HTTPS
     mode (mixed content), and an `http://` app can use either mode. 
     one-time certificate trust step goes here, along with the symptom when it
     is skipped: `fetch` fails with a generic network error, not a 4xx.
   - The browser only grants mic access to the app's own page in a secure
     context (HTTPS or `localhost`).
   - Send `X-Quobi-Client: <app-name>` so history shows which app the dictation
     came from.
   - Where to keep the base URL and token: in the app's own settings or
     environment config, never in source control. Recommend a user-editable
     setting stored in the app's backend or `localStorage`.
   - Explain CORS and the token, and say not to commit the token.
   - Quobi must be running with the API enabled.
   - Binding `0.0.0.0` can be blocked by ufw or firewalld. Give the one-line
     command to open the port for each.
6. A `curl` smoke test:
   `curl -H "Authorization: Bearer $T" --data-binary @clip.wav -H "Content-Type: audio/wav" https://host:7393/v1/dictate` (add `-k` for the self-signed certificate,
   or `--cacert`).

## Testing

- pytest, using a stub transcriber and formatter, for these cases:
  - auth (401);
  - CORS preflight;
  - an oversize body (413);
  - a bad WAV (400);
  - empty speech returning `""`;
  - style selection;
  - cleanup unloaded returning raw text;
  - the shared post-processing producing identical output to the hotkey path;
  - concurrent hotkey + API requests both completing, with no refusal;
  - history records carrying `source`/`client` and never an audio path for API calls;
  - an HTTPS-mode server started with a generated self-signed certificate.
- A real-model check: start the daemon with the API on in both modes, POST a
  recorded clip with `curl`, and run a hotkey dictation during the request.

## Left to the builder

- The exact module layout (for example, `voice_type/api.py`).
- Logging. Never log the token or the transcript text at info level.
- How the desktop app finds the LAN IP to display.
- Whether to keep the browser module as a separate file in the repo as well as
  inlining it in the guide. Inlining is required; a separate file is optional.
