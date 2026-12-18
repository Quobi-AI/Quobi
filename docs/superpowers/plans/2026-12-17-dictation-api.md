# Quobi Dictation API Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let any app on the LAN send audio (or text) to the running Quobi daemon
over HTTPS or HTTP and get Quobi-cleaned text back. Ship it with a Settings card
and an integration guide written for coding agents.

**Architecture:** A stdlib `ThreadingHTTPServer` runs inside the existing
`voice-type` daemon. It calls a new headless `Engine`, which reuses the
daemon's loaded Parakeet recognizer, its transcribe thread pool and the current
cleanup `Formatter`. The post-transcription steps (cleanup → symbols →
corrections) move into one function that both the hotkey path and the API
share. llama-server moves to two parallel slots so API and hotkey cleanups run
at the same time. The desktop app edits a new `[api]` config section and reads
an `api-state.json` the daemon writes. This is the same pattern as
`cleanup-state.json`.

**Tech Stack:** Python 3 stdlib (`http.server`, `ssl`, `secrets`, `hmac`,
`wave`), the `openssl` CLI, sherpa-onnx (existing), llama.cpp (existing),
Tauri 2 + Rust (`toml`/`toml_edit`) and React/TypeScript. The browser module
is plain ES-module JS, tested with `node --test`.

**Spec:** `docs/superpowers/specs/2026-12-17-dictation-api-design.md`

## Global Constraints

- **The repo is public.** No real IPs, hostnames, usernames, home paths,
  tokens, certificates, device names or private app names go in code, tests or
  docs. Use placeholders: `<quobi-ip>`, `192.0.2.10`, `my-app`, `dev-console`.
- **Linux only.** On other platforms `[api]` is ignored, the server never
  starts and the Settings card is hidden.
- **Off by default:** `[api] enabled = false`. When enabled, every endpoint
  except `OPTIONS` and `GET /` requires `Authorization: Bearer <token>`.
- **Config defaults:** `host = "0.0.0.0"`, `port = 7393`, `token = ""`,
  `tls = true`, `cert = ""`, `key = ""`.
- **Never refuse for "busy".** There is no 409. Hotkey and API work run
  concurrently.
- **Limits:**
  - Audio longer than 300 s → 413.
  - Request body over 64 MiB → 413.
  - `/v1/clean` text over 12,000 chars → 413.
- **History:** every successful or failed API call is written to history with
  `source: "api"`, `client` taken from `X-Quobi-Client` (trimmed to 64 chars)
  and `audio: ""`. API audio is never written to disk. The hotkey's
  audio-saving behaviour is unchanged (it keeps the newest 50).
- **Logging:** never log the token. Never log transcript text above DEBUG.
- **The hotkey path's behaviour and output must be unchanged.**
- **Tests:** Python tests are `unittest` scripts in `voice-type/tests/`, run as
  `.venv/bin/python tests/<file>.py` from `voice-type/`. Each new test file is
  added to the `test:` target in `voice-type/Makefile`.
- **Where to work:** start from commit `421af96` (spec commit). `main` has
  unrelated uncommitted edits in `pipeline.py` and `SettingsView.tsx`. Work on
  branch `feat/dictation-api` in a separate worktree so they don't mix (see the
  handoff note).

## Review Focus

1. **A browser that hasn't trusted the self-signed certificate yet.** `fetch`
   throws a bare `TypeError`. The JS module must turn that into a
   `QuobiError("unreachable", …)` whose message tells the user to open
   `<baseUrl>/` once. Tested in Task 8.
2. **Silence or a near-silent clip** (button pressed, nothing said). The
   expected result is `200 {"text": ""}`, with no hallucinated "Thank you" and
   no history entry. Tested in Task 3.
3. **WAV at 44.1/48 kHz or stereo** (a client that ignored the 16 kHz advice).
   It should still transcribe, because chunking keeps the source parameters and
   Parakeet resamples. Tested in Task 3.
4. **Cleanup unloaded or the cleanup server crashed mid-request.** The response
   should be the raw transcript with `"cleaned": false`, not a 500. Tested in
   Task 3.
5. **A preflight from an HTTPS page carrying `Authorization`.** `OPTIONS` must
   return 204 with CORS headers without a token. Every response, errors
   included, must carry `Access-Control-Allow-Origin: *`, or the browser hides
   the real status. Tested in Task 5.

---

### Task 1: `[api]` config section and a generic section writer

**Files:**
- Modify: `voice-type/voice_type/config.py` (`DEFAULT_CONFIG`, dataclasses, `load()`, `set_cleanup_keys`)
- Test: `voice-type/tests/test_api_config.py`
- Modify: `voice-type/Makefile` (`test:` target)

**Interfaces:**
- Produces:
  - `@dataclass ApiConfig: enabled: bool = False; host: str = "0.0.0.0"; port: int = 7393; token: str = ""; tls: bool = True; cert: str = ""; key: str = ""`
  - `Config.api: ApiConfig`
  - `set_section_keys(section: str, updates: dict[str, str | int | bool], cfg_file: Path | None = None) -> None`. It formats `bool` as `true`/`false`, `int` as a bare number and `str` as a TOML basic string with `\` and `"` escaped. It appends the section at the end of the file if it is missing. `cfg_file=None` means `user_config_dir() / "config.toml"`.
  - `set_cleanup_keys(updates)` becomes a one-line wrapper over `set_section_keys("cleanup", updates)`. Its existing callers are unchanged.

- [ ] **Step 1: Write the failing tests** in `tests/test_api_config.py` (temp dir, no real config):
  - `test_defaults`: with no `[api]` in the file, `load()` gives `cfg.api.enabled is False`, `cfg.api.port == 7393`, `cfg.api.tls is True`, and `cfg.api.token == ""`.
  - `test_set_section_keys_appends_missing_section`: write a file with only `[cleanup]`, call `set_section_keys("api", {"enabled": True, "port": 8443, "token": "ab"})`, and check that `tomllib` reads `{"enabled": True, "port": 8443, "token": "ab"}` under `api` and that `[cleanup]` is unchanged.
  - `test_set_section_keys_updates_in_place_and_keeps_comments`: a file with `[api]\n# note\nport = 1\n` → after `{"port": 2}`, the text still contains `# note` and `api.port == 2`.
  - `test_string_escaping`: the value `a"b\c` round-trips exactly.
  - `test_default_config_has_api_section`: `tomllib.loads(DEFAULT_CONFIG)["api"]["enabled"] is False`.
- [ ] **Step 2: Run the tests and confirm they fail.** Run: `.venv/bin/python tests/test_api_config.py`. Expected: FAIL (`ApiConfig`/`set_section_keys` missing).
- [ ] **Step 3: Implement.**
  - Add `ApiConfig`, `Config.api` and `_apply(cfg.api, raw.get("api", {}) or {})`.
  - Add an `[api]` block to `DEFAULT_CONFIG` with one comment line per key, including "Linux only; see docs/INTEGRATION.md".
  - Generalize the line-based writer in `set_cleanup_keys` into `set_section_keys`.
- [ ] **Step 4: Run the tests and confirm they pass.** Also run `make test` and expect the existing suites to pass.
- [ ] **Step 5: Commit** with the message `feat(api): [api] config section and generic config writer`.

---

### Task 2: History records carry `source` and `client`

**Files:**
- Modify: `voice-type/voice_type/history.py`
- Test: `voice-type/tests/test_history_source.py`
- Modify: `voice-type/Makefile`

**Interfaces:**
- Produces: `History.append(raw, cleaned, duration_sec, kind="dictation", status="ok", audio="", error="", dictation_id="", source="hotkey", client="")`. The record gains `"source"` and `"client"` keys. `read_all()` backfills `source="hotkey"` and `client=""` on old lines. `kind="clean"` is a new kind used by `/v1/clean`. The existing "skip empty successful dictation" rule also applies to `kind="clean"`.
- `_NullHistory.append` in `__main__.py` already takes `*args, **kwargs`. Confirm that, and widen it if it doesn't.

- [ ] **Step 1: Write the failing tests:**
  - `test_api_record_fields`: `append("r", "c", 1.0, source="api", client="dev-console")` → the last record has `source == "api"`, `client == "dev-console"` and `audio == ""`.
  - `test_old_lines_backfilled`: a JSONL line with no `source` reads back as `source == "hotkey"` and `client == ""`.
  - `test_default_source_is_hotkey`.
- [ ] **Step 2: Run and confirm FAIL** (`unexpected keyword 'source'`).
- [ ] **Step 3: Implement** the two new parameters and the two `setdefault` backfills.
- [ ] **Step 4: Run and confirm PASS,** then run `make test`.
- [ ] **Step 5: Commit** with the message `feat(history): record dictation source and client`.

---

### Task 3: Headless `Engine` plus shared post-processing

**Files:**
- Create: `voice-type/voice_type/postprocess.py` (`postprocess`, plus `parse_corrections`/`apply_corrections` moved here from `pipeline.py`; `pipeline.py` re-imports both names so existing imports keep working)
- Create: `voice-type/voice_type/engine.py`
- Modify: `voice-type/voice_type/pipeline.py` (`_finalize` uses `postprocess`; new `transcribe_pool` and `formatter` properties)

Import direction, to avoid a cycle: `pipeline` → `postprocess`; `engine` → `postprocess` and `pipeline` (for `_is_whisper_hallucination`). `pipeline` never imports `engine`.
- Modify: `voice-type/voice_type/format.py` (per-call style)
- Test: `voice-type/tests/test_engine.py`
- Modify: `voice-type/Makefile`

**Interfaces:**
- Consumes: `History.append(..., source=, client=)` (Task 2).
- Produces, in `engine.py`:
  - `class AudioError(Exception)` (bad or undecodable WAV) and `class TooLong(Exception)`.
  - `MAX_AUDIO_SEC = 300` and `MAX_CLEAN_CHARS = 12_000`.
  - `split_wav(wav_bytes: bytes, chunk_sec: float) -> tuple[list[bytes], float]` returns the chunk WAVs and the total duration in seconds. Each chunk keeps the source's channels, sample width and rate. It raises `AudioError` if the input is not 16-bit PCM WAV or has no frames, and `TooLong` if the duration exceeds `MAX_AUDIO_SEC`.
  - `mean_amplitude(wav_bytes: bytes) -> float` is the mean absolute int16 sample, the same scale as `Recorder.mean_amplitude()`.
  - In `postprocess.py`: `postprocess(raw: str, formatter: Formatter | None, corrections: list[tuple[str, list[str]]], style: str | None = None) -> tuple[str, bool]`. It runs cleanup, catching `FormatError` and falling back to raw, then `normalize_symbols`, then `apply_corrections`. It returns `(text, cleaned)`, where `cleaned` is True only if the formatter ran and returned non-empty text.
  - `@dataclass Result: text: str; raw: str; cleaned: bool; ms: int`.
  - `class Engine`:
    - `__init__(self, cfg: Config, transcriber, pool: ThreadPoolExecutor, get_formatter: Callable[[], Formatter | None], history, style_cap: str)`.
    - `dictate(self, wav_bytes: bytes, style: str | None, client: str) -> Result`
    - `clean(self, text: str, style: str | None, client: str) -> Result`
    - `ready(self) -> dict`, which returns `{"stt": "ready", "cleanup": "loaded" | "unloaded"}`.
- Produces, in `format.py`: `Formatter.clean(raw: str, style: str | None = None) -> str`. `None` uses the constructor's style. Other values use `cleanup_prompt(style)`, cached per style on the instance.
- Produces, in `pipeline.py`: the `Pipeline.transcribe_pool -> ThreadPoolExecutor` and `Pipeline.formatter -> Formatter | None` properties.
- Behaviour pinned by the spec:
  - Style resolution: if `style` is None, use `cfg.personalize.style`. Then cap it to `style_cap` using the `_STYLE_RANK` order verbatim < tidy < formatted (move `_STYLE_RANK` into `engine.py` and import it in `__main__`). An unknown style raises `ValueError`, which the API turns into a 400.
  - `dictate`:
    1. Submit every chunk to `pool` via `transcriber.transcribe`, then collect in order using the timeout `cfg.transcribe.timeout_sec + 5`.
    2. Apply the hallucination drop from `_finalize`: if the duration is under 2.5 s, `mean_amplitude` is under 300 and `pipeline._is_whisper_hallucination(raw)`, the result is `""`.
    3. An empty raw returns `Result("", "", False, ms)` with no history entry.
    4. If every chunk failed, write history `status="failed", error=<first error>` and raise `RuntimeError`.
    5. On success, write history `status="ok", source="api", client=client, audio=""`.
  - `clean`: text over `MAX_CLEAN_CHARS` raises `TooLong`. Write history with `kind="clean"`, `duration_sec=0`.
  - Corrections come from `postprocess.parse_corrections(cfg.personalize.corrections)`, parsed once in `__init__`.

- [ ] **Step 1: Write the failing tests** in `tests/test_engine.py`. Use a `StubTranscriber` that returns a fixed string per call and records the calls, a `StubFormatter` with `clean(raw, style=None)` that returns `f"[{style}]{raw.upper()}"` or raises `FormatError` when told to, an in-memory `StubHistory`, and WAVs generated in the test with `wave` (a sine at amplitude 8000, or silence):
  - `test_split_wav_chunks_and_duration`: a 13 s 16 kHz mono WAV with `chunk_sec=6` gives 3 chunks and a duration of about 13.0.
  - `test_split_wav_keeps_48k_stereo`: a 48 kHz stereo 2 s WAV gives one chunk with `getframerate()==48000` and `getnchannels()==2`.
  - `test_split_wav_rejects_non_wav`: `b"hello"` raises `AudioError`.
  - `test_split_wav_rejects_8bit`.
  - `test_split_wav_too_long`: 301 s of silence raises `TooLong`. Build the bytes with a header and zero frames, not a 301 s loop.
  - `test_dictate_cleans_and_records_history`: `text == "[tidy]HELLO WORLD"`, `cleaned is True`, and the history has one record with `source == "api"`, `client == "t"` and `audio == ""`.
  - `test_dictate_style_capped`: `style_cap="verbatim"` with request `"formatted"` means the formatter got `style="verbatim"`.
  - `test_dictate_unknown_style_raises_value_error`.
  - `test_dictate_silence_returns_empty_no_history`: the transcriber returns `"Thank you."` for a 1 s silent WAV. Expect `text == ""` and an empty history.
  - `test_dictate_cleanup_unloaded`: `get_formatter` returns None, so `text == "hello world"` (after symbols and corrections) and `cleaned is False`.
  - `test_dictate_cleanup_error_falls_back_to_raw`: the formatter raises `FormatError`, so `cleaned is False` and the text is raw.
  - `test_dictate_all_chunks_fail`: the transcriber raises `TranscriptionError`. Expect `RuntimeError` and one history record with `status == "failed"`.
  - `test_clean_records_kind_clean` and `test_clean_too_long`.
  - `test_postprocess_matches_hotkey_order`: with corrections `"Quobi: cobi"` and a formatter returning `"cobi at example dot com"`, the result equals `apply_corrections(normalize_symbols(...))` of the same input.
- [ ] **Step 2: Run and confirm FAIL** (`No module named voice_type.engine`).
- [ ] **Step 3: Implement** `postprocess.py`, `engine.py` and the `Formatter.clean` style parameter. Then replace the inline cleanup → symbols → corrections block in `Pipeline._finalize` with `cleaned, _ = postprocess(raw, self._formatter, self._corrections)`, and add the two properties. Scratch-that, smart-cap, output and history in `_finalize` stay exactly as they are.
- [ ] **Step 4: Run and confirm PASS.** Run `make test`; `tests/test_mic_issue.py` must still pass because it exercises `_finalize`.
- [ ] **Step 5: Commit** with the message `feat(engine): headless dictate/clean engine sharing hotkey post-processing`.

---

### Task 4: Two cleanup slots in llama-server

**Files:**
- Modify: `voice-type/voice_type/local_llm.py`
- Test: `voice-type/tests/test_local_llm_cmd.py`
- Modify: `voice-type/Makefile`

**Interfaces:**
- Produces: `LocalLLMServer.build_cmd(self) -> list[str]`, extracted from `start()`, plus a module constant `PARALLEL_SLOTS = 2`. `local_ctx` keeps its meaning as context **per slot**. The server is launched with `-c str(ctx * PARALLEL_SLOTS)` and `--parallel str(PARALLEL_SLOTS)`. `--cache-ram 0 --ctx-checkpoints 1` are kept. Update the comment above them to explain two slots: one hotkey cleanup and one API cleanup run at once.

- [ ] **Step 1: Write the failing tests:**
  - `test_parallel_two_slots`: `LocalLLMServer("llama-server", "/x.gguf", ctx=4096).build_cmd()` has `"--parallel"` followed by `"2"` and `"-c"` followed by `"8192"`.
  - `test_keeps_memory_flags`: `"--cache-ram"` is followed by `"0"`, and `"--ctx-checkpoints"` by `"1"`.
  - `test_binds_loopback_only`: `"--host"` is followed by `"127.0.0.1"`.
- [ ] **Step 2: Run and confirm FAIL** (no `build_cmd`).
- [ ] **Step 3: Implement** the extraction and the slot change.
- [ ] **Step 4: Run and confirm PASS,** then `make test`.
- [ ] **Step 5: Measure and record.** With a Quill model loaded, compare llama-server memory before and after with `nvidia-smi`, `radeontop` or the llama-server log line `KV self size`. Put the delta in the commit message. Commit with the message `perf(cleanup): two llama-server slots so API and hotkey clean concurrently`.

---

### Task 5: The HTTP API server

**Files:**
- Create: `voice-type/voice_type/api.py`
- Test: `voice-type/tests/test_api_server.py`
- Modify: `voice-type/Makefile`

**Interfaces:**
- Consumes: `Engine`, `Result`, `AudioError`, `TooLong` and `MAX_AUDIO_SEC` from Task 3.
- Produces:
  - `MAX_BODY = 64 * 1024 * 1024`
  - `class ApiServer`:
    - `__init__(self, host: str, port: int, token: str, engine, version: str, ssl_context: ssl.SSLContext | None = None)`
    - `start(self) -> None` serves on a daemon thread named `"api"`.
    - `stop(self) -> None`
    - `port: int`, the actual bound port, so tests can pass 0.
- Routes:

  | Method & path | Auth | Response |
  |---|---|---|
  | `OPTIONS *` | no | 204 |
  | `GET /` | no | 200 `text/html`. A short page: "Quobi API is reachable. If you opened this to trust the certificate, you can close this tab." No token, version or host info. |
  | `GET /v1/health` | yes | 200 `{"ok": true, "version": <version>, **engine.ready()}` |
  | `POST /v1/dictate?style=` | yes | Body is the WAV. `X-Quobi-Client` is the client label, default `"unknown"`, trimmed to 64 chars. 200 `{"text","raw","cleaned","ms"}` |
  | `POST /v1/clean?style=` | yes | JSON `{"text": str}` → 200 `{"text","raw","cleaned","ms"}` |
  | anything else | — | 404 `not_found` |

- Error bodies are always `{"error": code, "message": text}`:

  | Status | Code | When |
  |---|---|---|
  | 401 | `unauthorized` | Token missing or wrong (compare with `hmac.compare_digest`) |
  | 400 | `bad_audio` | `AudioError` |
  | 400 | `bad_request` | Bad JSON, missing `text`, or a `ValueError` (unknown style) |
  | 411 | `length_required` | `Content-Length` missing on a POST |
  | 413 | `too_large` | Body over `MAX_BODY`, or `TooLong`. Check `Content-Length` before reading the body. |
  | 500 | `engine_error` | `RuntimeError`. The message is generic; details go to the log. |

- Every response, including errors and 204, carries:
  - `Access-Control-Allow-Origin: *`
  - `Access-Control-Allow-Methods: GET, POST, OPTIONS`
  - `Access-Control-Allow-Headers: Authorization, Content-Type, X-Quobi-Client`
  - `Access-Control-Max-Age: 600`
  - `Cache-Control: no-store`
- Override `log_message` so it goes to `log().debug` without query strings. Never log the `Authorization` header.
- Use `ThreadingHTTPServer` with `daemon_threads = True`. If `ssl_context` is set, wrap the listening socket with `ssl_context.wrap_socket(sock, server_side=True)`.

- [ ] **Step 1: Write the failing tests.** Use a `StubEngine` that returns a fixed `Result` or raises a chosen exception. Bind the server to `127.0.0.1` on port 0 and call it with `http.client`:
  - `test_options_preflight_no_auth`: 204 with all four CORS headers.
  - `test_root_page_no_auth`: 200, contains `"Quobi API is reachable"`, and does not contain the token.
  - `test_health_requires_token`: no header → 401 with an `unauthorized` body **and** `Access-Control-Allow-Origin: *`. Correct token → 200 `{"ok": true, "version": "test", "stt": "ready", "cleanup": "loaded"}`.
  - `test_wrong_token_401`.
  - `test_dictate_ok_passes_style_and_client`: the stub saw `style="formatted"` and `client="my-app"`.
  - `test_dictate_bad_audio_400`, `test_dictate_too_long_413`, `test_body_over_max_413`, `test_unknown_style_400`, `test_engine_error_500_generic_message` (the body doesn't contain the exception text).
  - `test_clean_ok` and `test_clean_bad_json_400`.
  - `test_unknown_path_404`.
  - `test_concurrent_requests`: the stub `dictate` sleeps 0.5 s, and 3 requests in parallel threads all return 200 within 1.4 s.
  - `test_tls_mode` is skipped if `shutil.which("openssl")` is None. Generate a throwaway cert into a temp dir with an inline `openssl req` call, start the server with an `ssl_context`, and GET `/` over `http.client.HTTPSConnection` with an unverified context → 200.
- [ ] **Step 2: Run and confirm FAIL.**
- [ ] **Step 3: Implement** `api.py`.
- [ ] **Step 4: Run and confirm PASS,** then `make test`.
- [ ] **Step 5: Commit** with the message `feat(api): LAN HTTP(S) server for dictate/clean/health`.

---

### Task 6: Token, self-signed certificate, LAN addresses, state file

**Files:**
- Create: `voice-type/voice_type/api_setup.py`
- Test: `voice-type/tests/test_api_setup.py`
- Modify: `voice-type/Makefile`

**Interfaces:**
- Consumes: `set_section_keys` (Task 1), `ApiConfig` (Task 1) and `ApiServer` (Task 5).
- Produces:
  - `lan_addresses() -> list[str]`: the non-loopback IPv4 addresses. Use a UDP `connect` to `192.0.2.1:9` (no packet is sent) for the primary one, plus `socket.getaddrinfo(socket.gethostname(), None, AF_INET)`. Deduplicate and sort, primary first. Return `[]` on failure.
  - `ensure_token(api: ApiConfig, cfg_file: Path) -> str`: if `api.token` is empty, generate `secrets.token_hex(32)`, persist it with `set_section_keys("api", {"token": t}, cfg_file)` and return it. Otherwise return the existing token.
  - `ensure_self_signed(directory: Path, hosts: list[str]) -> tuple[Path, Path]`:
    - Files are `directory/"cert.pem"`, `directory/"key.pem"` (mode 0600) and `directory/"hosts.json"`.
    - If the files exist and `hosts.json` equals `sorted(set(hosts))`, reuse them. Otherwise regenerate with `openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj /CN=Quobi -keyout key.pem -out cert.pem -addext subjectAltName=<IP:… and DNS:… entries>`.
    - `hosts` always includes `"localhost"`, `"127.0.0.1"` and `socket.gethostname()`.
    - If `openssl` is not on PATH, raise `RuntimeError("HTTPS mode needs the openssl command. Install openssl, or switch the API to HTTP mode, or set [api] cert and key.")`.
  - `start_api(cfg: Config, engine, version: str, state_dir: Path) -> ApiServer | None`:
    1. If `sys.platform` is not `"linux"` or `not cfg.api.enabled`, write state `{"state": "off"}` and return None.
    2. Otherwise call `ensure_token`.
    3. If `tls` is set, use `cfg.api.cert`/`key` when both are set, else `ensure_self_signed(config.user_data_dir() / "api", lan_addresses())`.
    4. Build the `SSLContext` (`PROTOCOL_TLS_SERVER`, `load_cert_chain`) and start the `ApiServer`.
    5. On any exception, log a warning, write state `{"state": "error", "error": str(e)}` and return None. The daemon keeps running without the API.
  - The state file is `state_dir / "api-state.json"`, written atomically like `report_cleanup`. Its shape is `{"state": "off"|"running"|"error", "scheme": "https"|"http", "port": int, "urls": ["https://<ip>:<port>", …], "error": str|null}`. It never contains the token.

- [ ] **Step 1: Write the failing tests:**
  - `test_ensure_token_generates_and_persists`: the token is 64 hex chars, and re-reading the config file gives the same token.
  - `test_ensure_token_keeps_existing`.
  - `test_ensure_self_signed_creates_and_reuses` (skip without openssl): a second call with the same hosts leaves `cert.pem`'s mtime unchanged, `key.pem` has mode `0o600`, and `openssl x509 -noout -ext subjectAltName` output contains `IP Address:192.0.2.10` when `hosts=["192.0.2.10"]`.
  - `test_ensure_self_signed_regenerates_on_host_change`.
  - `test_missing_openssl_message`: patch `shutil.which` to return None; the error is a `RuntimeError` whose message includes `"HTTP mode"`.
  - `test_start_api_disabled_writes_off`: `api-state.json` equals `{"state": "off"}` and the result is None.
  - `test_start_api_http_mode_running`: `enabled=True, tls=False, port=0` with a stub engine gives a server, and the state has `state == "running"`, `scheme == "http"` and no `token` key anywhere in the JSON text. Stop the server afterwards.
  - `test_start_api_error_is_contained`: the port is already bound, so the result is None and `state == "error"`.
- [ ] **Step 2: Run and confirm FAIL.**
- [ ] **Step 3: Implement** `api_setup.py`.
- [ ] **Step 4: Run and confirm PASS,** then `make test`.
- [ ] **Step 5: Commit** with the message `feat(api): token, self-signed cert, LAN addresses, api-state.json`.

---

### Task 7: Wire the API into the daemon

**Files:**
- Modify: `voice-type/voice_type/__main__.py`

**Interfaces:**
- Consumes: `Engine` and `_STYLE_RANK` (Task 3), `start_api` (Task 6), and `Pipeline.transcribe_pool`/`formatter` (Task 3).
- Wiring:
  - After `pipeline = Pipeline(...)`, build `Engine(cfg, whisper, pipeline.transcribe_pool, lambda: pipeline.formatter, history, style_cap=cap)`, where `cap` is the existing `_model_style_cap(cfg.cleanup.local_model)`.
  - Then call `api = start_api(cfg, engine, __version__ or the version string the daemon already reports, _state_dir())`.
  - In the existing `finally:` shutdown block, call `api.stop()` if `api` is set, before `listener.stop()`.
  - Add `api=on (<scheme>, port N)` / `api=off` to the `ready.` log line.

- [ ] **Step 1: Run the full unit suite as a baseline.** Run: `make test`. Expected: PASS.
- [ ] **Step 2: Implement the wiring.**
- [ ] **Step 3: Smoke-test in HTTP mode** using a throwaway config, without touching the user's real one. Run the daemon from the venv with `XDG_CONFIG_HOME` and `XDG_STATE_HOME` pointed at temp dirs and a config with `[api] enabled=true tls=false port=7393`. Then run:
  ```bash
  T=$(python3 -c 'import tomllib,sys;print(tomllib.load(open(sys.argv[1],"rb"))["api"]["token"])' "$XDG_CONFIG_HOME/voice-type/config.toml")
  curl -s -H "Authorization: Bearer $T" http://127.0.0.1:7393/v1/health
  curl -s -H "Authorization: Bearer $T" -H "Content-Type: audio/wav" -H "X-Quobi-Client: smoke" --data-binary @<a recorded 16k WAV> "http://127.0.0.1:7393/v1/dictate?style=tidy"
  ```
  Expected: health shows `"stt": "ready"`, dictate returns cleaned text, and `history.jsonl` in the temp state dir has a record with `"source": "api"` and `"audio": ""`.
- [ ] **Step 4: Check that the hotkey and the API run concurrently.** Start a long `curl` dictate (a 60 s WAV) and do a hotkey dictation at the same time. Both must complete and the hotkey text must paste normally. Note the two timings in the commit message.
- [ ] **Step 5: Smoke-test in HTTPS mode.** Repeat Step 3 with `tls=true` and `curl -k https://…`. `api-state.json` shows `scheme: "https"` and the LAN URLs.
- [ ] **Step 6: Commit** with the message `feat(api): start the dictation API with the daemon`.

---

### Task 8: Browser module (`quobi-mic.js`) and the integration guide

**Files:**
- Create: `sdk/js/quobi-mic.js` (plain ES module, no dependencies)
- Create: `sdk/js/quobi-mic.test.mjs` (`node --test`)
- Create: `docs/INTEGRATION.md`
- Modify: `README.md` (one line under the features/usage section, linking `docs/INTEGRATION.md`)

**Interfaces:**
- Consumes: the HTTP contract from Task 5.
- Produces, in `quobi-mic.js`:
  - `export function encodeWav(samples: Float32Array, inputRate: number, outputRate = 16000): ArrayBuffer` downmixes nothing because it takes mono. It resamples with linear interpolation, clamps to [-1, 1] and writes a 44-byte RIFF header plus PCM16 LE.
  - `export class QuobiError extends Error { code: string; status: number }`. The codes are the server's error codes plus `"unreachable"` (a `fetch` `TypeError`) and `"mic_denied"` (`getUserMedia` `NotAllowedError`/`SecurityError`). The `"unreachable"` message is exactly: `Can't reach Quobi at ${baseUrl}. Check Quobi is running with the API on, and if it uses HTTPS open ${baseUrl}/ once in this browser to trust its certificate.`
  - `export class QuobiClient`:
    - `constructor({ baseUrl, token, client = "web", style })`
    - `health(): Promise<object>`
    - `dictate(wav: ArrayBuffer | Blob, { style } = {}): Promise<{text, raw, cleaned, ms}>`
    - `clean(text, { style } = {}): Promise<{text, raw, cleaned, ms}>`
    - It sends `Authorization` and `X-Quobi-Client`, maps non-2xx responses to `QuobiError(body.error, body.message, status)` and strips a trailing `/` from `baseUrl`.
  - `export class QuobiMic`:
    - `constructor({ baseUrl, token, client, style, onState, onLevel })`
    - `start(): Promise<void>`, `stop(): Promise<string>`, `cancel(): void`
    - The states are `"idle" | "recording" | "processing" | "error"`.
    - It records mono from `getUserMedia({audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true}})`. It captures with an `AudioWorklet` loaded from a Blob URL, falling back to `ScriptProcessorNode` when `audioWorklet` is missing. `onLevel(rms 0..1)` fires about every 50 ms.
    - It stops every track on `stop`/`cancel`, so the browser's mic indicator turns off. `stop()` encodes with `encodeWav` and calls `client.dictate`. A second `start()` while recording is a no-op.
- `docs/INTEGRATION.md` follows the spec's §Integration guide items 1–6, in this order:
  1. What Quobi is, plus a quick start.
  2. Turning on the API in Settings, and HTTPS vs HTTP (which to pick).
  3. The one-time certificate trust step.
  4. Endpoint reference: every route, status and error code from Task 5, with JSON examples.
  5. The full contents of `quobi-mic.js` inline, with a note that the canonical copy lives at `sdk/js/quobi-mic.js` in the Quobi repo.
  6. The mic-button recipe as a framework-neutral DOM example: a button next to a message input; click to toggle; show recording and processing states; on success insert the text at the caret and dispatch an `input` event so frameworks notice; show errors for 4 s; disable the button while processing.
  7. Where to keep the base URL and token: an app setting or env config, never committed.
  8. Gotchas: mixed content, the secure context for the page's own mic access, CORS already handled, a firewall one-liner each for `ufw` and `firewalld`, and the 300 s limit.
  9. `curl` smoke tests for HTTP and HTTPS (`-k`).
  10. A troubleshooting table that maps each symptom to its cause and fix (unreachable, 401, 413, empty text, `cleaned: false`).

  All hosts are `<quobi-ip>` or `192.0.2.10`.

- [ ] **Step 1: Write the failing tests** in `quobi-mic.test.mjs`:
  - `encodeWav header`: for 16000 samples at 48000 Hz the output length is `44 + 2*5334` (±2), `RIFF`/`WAVE`/`fmt `/`data` are at their offsets, the rate field is 16000, and there is 1 channel at 16 bits.
  - `encodeWav clamps`: an input of `[2, -2]` gives int16 values `32767` and `-32768`.
  - `client maps error body`: with a stubbed `globalThis.fetch` returning 401 `{"error":"unauthorized","message":"x"}`, the result rejects with `QuobiError` whose `code === "unauthorized"` and `status === 401`.
  - `client maps network failure`: the stubbed fetch throws `TypeError`, so the result is `code === "unreachable"` and the message contains `"trust its certificate"`.
  - `client sends headers`: the stub sees `Authorization: Bearer t`, `X-Quobi-Client: my-app` and the URL `http://192.0.2.10:7393/v1/dictate?style=tidy` (the trailing slash in `baseUrl` is stripped).
- [ ] **Step 2: Run and confirm FAIL.** Run: `node --test sdk/js/`. Expected: module not found.
- [ ] **Step 3: Implement** `quobi-mic.js`.
- [ ] **Step 4: Run and confirm PASS.** Run: `node --test sdk/js/`.
- [ ] **Step 5: Write `docs/INTEGRATION.md`** and the README link. Then check the guide against the code:
  - Every status and error code in Task 5 appears in the endpoint reference.
  - The inline JS is byte-identical to `sdk/js/quobi-mic.js`. Check with a script that extracts the fenced block and diffs it against the file.
  - `grep -nE '([0-9]{1,3}\.){3}[0-9]{1,3}' docs/INTEGRATION.md` finds only `192.0.2.x`, `127.0.0.1` and `0.0.0.0`.
- [ ] **Step 6: Commit** with the message `docs(sdk): quobi-mic.js browser module and integration guide`.

---

### Task 9: Desktop app — Developer API card and history source

**Files:**
- Modify: `voice-type-desktop/src-tauri/src/settings.rs`
- Modify: `voice-type-desktop/src-tauri/src/lib.rs` (register commands)
- Modify: `voice-type-desktop/src-tauri/src/history.rs` (`Entry` gains fields)
- Modify: `voice-type-desktop/src/lib/api.ts`
- Modify: `voice-type-desktop/src/components/SettingsView.tsx`
- Modify: `voice-type-desktop/src/components/DictationCard.tsx`

**Interfaces:**
- Consumes: the `[api]` keys (Task 1) and `api-state.json` (Task 6).
- Produces, as Rust `#[tauri::command]`s, all editing `config.toml` with `toml_edit` the way `save_personalize` does:
  - `get_api_settings() -> ApiSettings { supported: bool /* cfg!(target_os = "linux") */, enabled: bool, tls: bool, port: u16, token: String, custom_cert: bool /* cert and key both non-empty */ }`
  - `save_api_settings(enabled: bool, tls: bool, port: u16) -> Result<(), String>`
  - `regenerate_api_token() -> Result<(), String>` sets `token = ""` so the daemon mints a new one on restart.
  - `regenerate_api_cert() -> Result<(), String>` deletes `cert.pem`, `key.pem` and `hosts.json` under the data dir's `api/`. Add `paths::data_dir()` if it doesn't exist, mirroring the Python `user_data_dir()`.
  - `get_api_state() -> Result<serde_json::Value, String>` reads `api-state.json`.
- In `history.rs`, `Entry` gains `#[serde(default = "default_source")] pub source: String` (default `"hotkey"`) and `#[serde(default)] pub client: String`.
- In TS (`api.ts`):
  - the `ApiSettings` and `ApiState` types;
  - wrappers named exactly like the commands in camelCase, with mocks for the non-Tauri dev mode;
  - `Entry` gains `source: string; client: string`.
- UI:
  - **Settings card.** A `<Section title="Developer API">`, rendered only when `supported`. Rows:
    - **On/off:** a `Toggle` that saves and calls `restartDaemon()`.
    - **Mode:** an HTTPS/HTTP segmented control, with a helper line: "Use HTTPS if your app's page is https://".
    - **Port:** a number input, 1024–65535, saved on blur.
    - **URL:** each of `state.urls` with a copy button. In HTTPS mode there's an "Open to trust certificate" link that calls the opener plugin on the URL plus `/`.
    - **Token:** masked `••••` plus the last 4 characters, with copy and regenerate buttons. Regenerating asks for inline confirmation ("Apps using the old token will stop working") and restarts the daemon.
    - **Regenerate certificate:** HTTPS mode with `!custom_cert` only. It restarts the daemon.
    - **Error line:** shown when `state.state === "error"`, as `state.error`.

    Reuse the existing `Section`, `Row` and `Toggle` components and styles.
  - **Dictation card.** If `entry.source === "api"`, show a small mono label next to the time: `entry.client || "api"`, using the same classes as the time gutter text.
- Verification is by type-check and build; the repo has no frontend unit tests.

- [ ] **Step 1: Implement the Rust commands and register them.** Run: `cd voice-type-desktop/src-tauri && cargo check`. Expected: no errors.
- [ ] **Step 2: Implement the TS bindings, the Settings card and the card label.** Run: `cd voice-type-desktop && npx tsc --noEmit`. Expected: no errors.
- [ ] **Step 3: Check it by hand in the dev app** (`npm run tauri dev`).
  - Toggle the API on: after the restart, the URL list shows and the token shows its last 4 characters. `curl` with the copied token returns 200.
  - Switch to HTTP: the URLs change to `http://`.
  - Regenerate the token: the old token now gets 401.
  - Make a console/curl dictation: it appears in History with the client label.
- [ ] **Step 4: Commit** with the message `feat(desktop): Developer API settings card and history source label`.

---

### Task 10: Final verification

- [ ] **Step 1:** From `voice-type/`, run `make test`, then `node --test sdk/js/`, then `cargo check` and `npx tsc --noEmit`. All must pass.
- [ ] **Step 2: Public-repo scan.** Run `git diff 421af96 --stat` and then `git diff 421af96 | grep -nE '/home/|192\.168\.|10\.[0-9]+\.[0-9]+\.[0-9]+|\.local/share/[a-z]' | grep -v '^.*192\.0\.2\.'`. Expected: no hits other than generic `~/.local/...` documentation paths. Fix any hit.
- [ ] **Step 3: End-to-end from a second LAN machine,** if one is available:
  - Open the app's HTTPS URL, trust the certificate, then serve a scratch HTML page that imports `quobi-mic.js` over HTTPS or `localhost`.
  - Record a sentence and check that the cleaned text arrives and appears in Quobi's History with the client label.
  - If no second machine is available, use the same page on this machine and say so in the report.
