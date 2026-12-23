export const API_URL =
  process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000";
export const WS_URL =
  process.env.NEXT_PUBLIC_WS_URL ?? "ws://127.0.0.1:8000";

export type PetMood = "idle" | "thinking" | "concerned" | "celebrating";

const MOODS: PetMood[] = ["idle", "thinking", "concerned", "celebrating"];

export function safeMood(value: unknown): PetMood {
  return MOODS.includes(value as PetMood) ? (value as PetMood) : "idle";
}

export function getToken(): string {
  try {
    return localStorage.getItem("axyym-token") || "";
  } catch {
    return "";
  }
}

export function clearToken() {
  try {
    localStorage.removeItem("axyym-token");
    localStorage.removeItem("axyym-user");
  } catch {
    /* storage unavailable */
  }
}

type ApiOptions = {
  method?: string;
  body?: BodyInit | null;
  json?: unknown;
  token?: string;
  onUnauthorized?: () => void;
};

/**
 * Fetch wrapper: attaches Bearer token, routes JSON bodies, and invokes
 * onUnauthorized on any 401 so the app can clear the token and show login.
 */
export async function apiFetch(path: string, options: ApiOptions = {}): Promise<Response> {
  const headers = new Headers();
  const token = options.token ?? getToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);

  let body: BodyInit | null | undefined = options.body ?? null;
  if (options.json !== undefined) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(options.json);
  }

  const res = await fetch(`${API_URL}${path}`, {
    method: options.method || "GET",
    headers,
    body,
  });

  if (res.status === 401) {
    clearToken();
    options.onUnauthorized?.();
  }
  return res;
}

export async function apiJson<T = any>(path: string, options: ApiOptions = {}): Promise<T> {
  const res = await apiFetch(path, options);
  const text = await res.text();
  let data: any = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { raw: text };
  }
  if (!res.ok) {
    const message = data?.detail || `Request failed (${res.status})`;
    throw new Error(typeof message === "string" ? message : "Request failed");
  }
  return data as T;
}

export function shortHash(hash?: string | null): string {
  if (!hash) return "unknown";
  return hash.length > 12 ? `${hash.slice(0, 5)}…${hash.slice(-4)}` : hash;
}

export function fmtNum(value: unknown, digits = 3): string {
  if (value === null || value === undefined || value === "") return "—";
  const n = Number(value);
  if (Number.isNaN(n)) return String(value);
  if (n !== 0 && Math.abs(n) < 0.001) return n.toExponential(2);
  return n.toFixed(digits).replace(/\.?0+$/, "");
}
