// Typed wrappers over the Rust commands. The web layer only ever calls these
// — it has no filesystem or network access of its own.
//
// When NOT running inside Tauri (e.g. opened in a plain browser for design
// preview), these return mock data so the UI can be developed/screenshotted
// without the full Rust + daemon stack.
import { invoke } from "@tauri-apps/api/core";
import { writeText } from "@tauri-apps/plugin-clipboard-manager";

export interface Status {
  daemon_running: boolean;
  hotkey: string;
  hotkey_mode: string;
  model: string;
  cleanup_enabled: boolean;
  output_mode: string;
  session: string;
}

export interface Entry {
  id: string;
  ts: string;
  kind: string;
  status: string;
  duration: number;
  raw: string;
  cleaned: string;
  audio: string;
  error: string;
  source: string;   // "hotkey" | "api"
  client: string;   // the app that sent an API dictation
}

const inTauri = typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

export const getStatus = (): Promise<Status> =>
  inTauri ? invoke<Status>("get_status") : Promise.resolve(MOCK_STATUS);

export const getHistory = (): Promise<Entry[]> =>
  inTauri ? invoke<Entry[]>("get_history") : Promise.resolve(MOCK_HISTORY);

export const startDaemon = (): Promise<void> =>
  inTauri ? invoke<void>("start_daemon") : Promise.resolve();

export const copyText = (text: string): Promise<void> =>
  inTauri ? writeText(text) : Promise.resolve(void navigator.clipboard?.writeText(text));

export const saveHotkey = (key: string, mode: string): Promise<void> =>
  inTauri ? invoke<void>("save_hotkey", { key, mode }) : Promise.resolve();

// Model download (first-time use of a model that isn't present yet).
export interface DownloadProgress {
  state: "idle" | "downloading" | "done" | "error";
  model: string;
  pct: number;
  error: string;
}
// Browser-preview: track which models are "cached" and fake a download ramp.
const mockCached = new Set<string>();
let mockDl: DownloadProgress = { state: "idle", model: "", pct: 0, error: "" };
export const downloadProgress = (): Promise<DownloadProgress> =>
  inTauri ? invoke<DownloadProgress>("download_progress") : Promise.resolve(mockDl);

export interface Personalize {
  style: string;
  corrections: string;
}
let mockPersonalize: Personalize = { style: "verbatim", corrections: "" };
export const getPersonalize = (): Promise<Personalize> =>
  inTauri ? invoke<Personalize>("get_personalize") : Promise.resolve(mockPersonalize);
export const savePersonalize = (style: string, corrections: string): Promise<void> =>
  inTauri
    ? invoke<void>("save_personalize", { style, corrections })
    : Promise.resolve((mockPersonalize = { style, corrections }, void 0));
// On-device cleanup model selection + GPU/CPU acceleration.
export interface CleanupSettings {
  local_model: string;
  local_accel: "auto" | "gpu" | "cpu";
}
let mockCleanup: CleanupSettings = { local_model: "", local_accel: "auto" };
export const getCleanupSettings = (): Promise<CleanupSettings> =>
  inTauri ? invoke<CleanupSettings>("get_cleanup_settings") : Promise.resolve(mockCleanup);
export const saveCleanupSettings = (s: CleanupSettings): Promise<void> =>
  inTauri
    ? invoke<void>("save_cleanup_settings", {
        localModel: s.local_model, localAccel: s.local_accel,
      })
    : Promise.resolve((mockCleanup = s, void 0));

export type CleanupRuntime = {
  state: "loaded" | "unloaded" | "loading" | "unloading" | "error";
  error?: string | null;
};
let mockRuntime: CleanupRuntime = { state: "loaded" };
export const getCleanupState = (): Promise<CleanupRuntime> =>
  inTauri ? invoke("get_cleanup_state") : Promise.resolve(mockRuntime);
export const setCleanupEnabled = async (enabled: boolean): Promise<void> => {
  if (inTauri) await invoke("set_cleanup_enabled", { enabled });
  else mockRuntime = { state: enabled ? "loaded" : "unloaded" };
};

// Quill cleanup-model tiers, hosted public on quobi/quill (Apache 2.0).
export interface QuillTier {
  tier: "0.8b" | "2b" | "4b";
  label: string;
  size: string;
  blurb: string;
}
export const QUILL_TIERS: QuillTier[] = [
  { tier: "0.8b", label: "Quill 0.8B", size: "505 MB", blurb: "Fast, runs on any CPU. Recommended." },
  { tier: "2b", label: "Quill 2B", size: "1.2 GB", blurb: "Sharper cleanup; modest GPU helps." },
  { tier: "4b", label: "Quill 4B", size: "2.6 GB", blurb: "Best quality; needs a GPU." },
];
export const isCleanupDownloaded = (tier: string): Promise<boolean> =>
  inTauri ? invoke<boolean>("is_cleanup_downloaded", { tier }) : Promise.resolve(mockCached.has(tier));
export const startCleanupDownload = (tier: string): Promise<void> => {
  if (inTauri) return invoke<void>("start_cleanup_download", { tier });
  mockDl = { state: "downloading", model: tier, pct: 0, error: "" };
  const t = setInterval(() => {
    mockDl.pct += 7;
    if (mockDl.pct >= 100) { mockDl = { state: "done", model: tier, pct: 100, error: "" }; mockCached.add(tier); clearInterval(t); }
  }, 200);
  return Promise.resolve();
};

// NVIDIA Parakeet STT (sherpa-onnx ONNX bundle), in-process on CPU. Two model
// variants: "english" (v2, best English, default) and "multilingual" (v3, 25
// languages). The download-progress model id differs per variant, so callers
// match on parakeetModelId(variant).
export type ParakeetVariant = "english" | "multilingual";
export const parakeetModelId = (v: ParakeetVariant): string =>
  v === "multilingual" ? "parakeet-tdt-0.6b-v3" : "parakeet-tdt-0.6b-v2";
export const isParakeetDownloaded = (variant: ParakeetVariant): Promise<boolean> =>
  inTauri ? invoke<boolean>("is_parakeet_downloaded", { variant }) : Promise.resolve(mockCached.has(`parakeet-${variant}`));
export const startParakeetDownload = (variant: ParakeetVariant): Promise<void> => {
  if (inTauri) return invoke<void>("start_parakeet_download", { variant });
  const id = parakeetModelId(variant);
  mockDl = { state: "downloading", model: id, pct: 0, error: "" };
  const t = setInterval(() => {
    mockDl.pct += 6;
    if (mockDl.pct >= 100) { mockDl = { state: "done", model: id, pct: 100, error: "" }; mockCached.add(`parakeet-${variant}`); clearInterval(t); }
  }, 200);
  return Promise.resolve();
};
export const getParakeetVariant = (): Promise<ParakeetVariant> =>
  inTauri ? invoke<ParakeetVariant>("get_parakeet_variant") : Promise.resolve("english");
export const setParakeetVariant = (variant: ParakeetVariant): Promise<void> =>
  inTauri ? invoke<void>("set_parakeet_variant", { variant }) : Promise.resolve();

export const restartDaemon = (): Promise<void> =>
  inTauri ? invoke<void>("restart_daemon") : Promise.resolve();

// Developer API: lets other apps on the LAN send audio/text to Quobi. Linux
// only. The daemon owns the token and certificate; these edit config.toml
// ([api]) and read the api-state.json the daemon writes. Apply = restart.
export interface ApiSettings {
  supported: boolean;
  enabled: boolean;
  tls: boolean;
  port: number;
  token: string;
  custom_cert: boolean;
}
export interface ApiState {
  state: "off" | "running" | "error";
  scheme?: "https" | "http";
  port?: number;
  urls?: string[];
  error?: string | null;
}
const mockApi: ApiSettings = {
  supported: true, enabled: false, tls: true, port: 7393, token: "", custom_cert: false,
};
export const getApiSettings = (): Promise<ApiSettings> =>
  inTauri ? invoke<ApiSettings>("get_api_settings") : Promise.resolve({ ...mockApi });
export const saveApiSettings = (enabled: boolean, tls: boolean, port: number): Promise<void> => {
  if (inTauri) return invoke<void>("save_api_settings", { enabled, tls, port });
  Object.assign(mockApi, { enabled, tls, port, token: mockApi.token || "0123456789abcdef" });
  return Promise.resolve();
};
export const regenerateApiToken = (): Promise<void> =>
  inTauri ? invoke<void>("regenerate_api_token") : Promise.resolve();
export const regenerateApiCert = (): Promise<void> =>
  inTauri ? invoke<void>("regenerate_api_cert") : Promise.resolve();
export const getApiState = (): Promise<ApiState> =>
  inTauri
    ? invoke<ApiState>("get_api_state")
    : Promise.resolve(
        mockApi.enabled
          ? { state: "running", scheme: mockApi.tls ? "https" : "http", port: mockApi.port,
              urls: [`${mockApi.tls ? "https" : "http"}://192.0.2.10:${mockApi.port}`], error: null }
          : { state: "off" },
      );

// "Start dictation on login" — writes/removes the autostart entry so the daemon
// comes back after a reboot.
export const getAutostart = (): Promise<boolean> =>
  inTauri ? invoke<boolean>("get_autostart") : Promise.resolve(true);
export const setAutostart = (enabled: boolean): Promise<void> =>
  inTauri ? invoke<void>("set_autostart", { enabled }) : Promise.resolve();

// Every .gguf under the models dir (recursive). Drop a model in -> it appears.
export const discoverLocalModels = (): Promise<string[]> =>
  inTauri ? invoke<string[]>("discover_local_models") : Promise.resolve([]);

// Emergency unstick: release every key in the compositor if the evdev grab
// ever leaves one stuck.
export const resetKeyboard = (): Promise<void> =>
  inTauri ? invoke<void>("reset_keyboard") : Promise.resolve();

// ---- system readiness ------------------------------------------------------
// Detects fresh-install environment problems (input-group membership, ydotoold,
// missing packages) and exposes one-click fixes. See src-tauri/src/readiness.rs.
export interface ReadinessProblem {
  code: string;      // "install" | "input_group" | "relogin" | "uinput" | "ydotoold" | "daemon" | "mic"
  severity: "error" | "warn" | "relogin";
  title: string;
  detail: string;
  fix: string;       // "input_group" | "ydotoold" | "install:pkg,pkg" | "relogin" | "copy:<cmd>" | ""
}
export interface Readiness {
  platform: string;
  session: string;
  de: string;
  input_group_configured: boolean;
  input_group_active: boolean;
  uinput_writable: boolean;
  has_ydotool: boolean;
  has_wl_clipboard: boolean;
  ydotoold_running: boolean;
  package_manager: string;
  daemon_ok: boolean | null;
  daemon_error_code: string | null;
  daemon_error_message: string | null;
  daemon_output_backend: string | null;
  mic_issue: boolean;               // latest dictation came back silent
  mic_issue_device: string | null;  // input it recorded from, if known
  problems: ReadinessProblem[];
}
// Browser-preview: an all-clear snapshot so the panel renders empty (its normal
// healthy state). Flip MOCK_READINESS.problems to exercise the cards in preview.
const MOCK_READINESS: Readiness = {
  platform: "linux", session: "wayland", de: "kde",
  input_group_configured: true, input_group_active: true, uinput_writable: true,
  has_ydotool: true, has_wl_clipboard: true, ydotoold_running: true,
  package_manager: "pacman",
  daemon_ok: true, daemon_error_code: null, daemon_error_message: null,
  daemon_output_backend: "wayland-ydotool",
  mic_issue: false, mic_issue_device: null, problems: [],
};
export const getReadiness = (): Promise<Readiness> =>
  inTauri ? invoke<Readiness>("get_readiness") : Promise.resolve(MOCK_READINESS);
export const fixInputGroup = (): Promise<void> =>
  inTauri ? invoke<void>("fix_input_group") : Promise.resolve();
export const startYdotoold = (): Promise<void> =>
  inTauri ? invoke<void>("start_ydotoold") : Promise.resolve();
export const installPackages = (packages: string[]): Promise<void> =>
  inTauri ? invoke<void>("install_packages", { packages }) : Promise.resolve();

// ---- preview mocks ---------------------------------------------------------

const MOCK_STATUS: Status = {
  daemon_running: true,
  hotkey: "grave",
  hotkey_mode: "hold",
  model: "Quill 4B",
  cleanup_enabled: true,
  output_mode: "paste",
  session: "wayland",
};

function ago(mins: number): string {
  const d = new Date(Date.now() - mins * 60_000);
  // produce an ISO-ish string with offset, like the daemon writes
  return d.toString();
}

const MOCK_HISTORY: Entry[] = [
  {
    id: "1", ts: ago(3), kind: "dictation", status: "ok", duration: 4.2,
    raw: "um so basically I think we should ship the the beta on friday you know",
    cleaned: "So basically, I think we should ship the beta on Friday.",
    audio: "/x.wav", error: "", source: "hotkey", client: "",
  },
  {
    id: "2", ts: ago(28), kind: "dictation", status: "ok", duration: 2.1,
    raw: "send him the file at john dot doe at gmail dot com",
    cleaned: "Send him the file at john.doe@gmail.com.",
    audio: "", error: "", source: "api", client: "dev-console",
  },
  {
    id: "3", ts: ago(55), kind: "dictation", status: "failed", duration: 3.6,
    raw: "", cleaned: "", audio: "/x.wav", error: "no speech detected", source: "hotkey", client: "",
  },
  {
    id: "4", ts: ago(60 * 26), kind: "dictation", status: "ok", duration: 6.8,
    raw: "let's meet tuesday no wednesday at five to go over the the numbers",
    cleaned: "Let's meet Wednesday at five to go over the numbers.",
    audio: "/x.wav", error: "", source: "hotkey", client: "",
  },
  {
    id: "5", ts: ago(60 * 50), kind: "dictation", status: "ok", duration: 1.4,
    raw: "this is honestly really clean now", cleaned: "This is honestly really clean now.",
    audio: "", error: "", source: "hotkey", client: "",
  },
  {
    id: "6", ts: ago(60 * 72), kind: "dictation", status: "ok", duration: 9.1,
    raw: "the path is home slash user slash projects new line thanks",
    cleaned: "The path is home/user/projects\nThanks.",
    audio: "/x.wav", error: "", source: "hotkey", client: "",
  },
];
