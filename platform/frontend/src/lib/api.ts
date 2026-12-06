const TOKEN_KEY = "annotator_token";

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}

export function isGuest(): boolean {
  try {
    const payload = getToken()?.split(".")[1];
    return !!payload && JSON.parse(atob(payload.replace(/-/g, "+").replace(/_/g, "/"))).guest === true;
  } catch {
    return false;
  }
}

export function setToken(token: string | null) {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

export async function api<T = any>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const headers = new Headers(init.headers || {});
  if (!headers.has("Content-Type") && init.body)
    headers.set("Content-Type", "application/json");
  const token = getToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const res = await fetch(path, { ...init, headers });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || res.statusText);
  }
  if (init.method && init.method !== "GET") window.dispatchEvent(new Event("pixcell-edit"));
  if (res.status === 204) return undefined as T;
  const ct = res.headers.get("content-type") || "";
  if (ct.includes("application/json")) return res.json();
  return res as unknown as T;
}

export function uid(): string {
  return crypto.randomUUID();
}

// Keep conditional state in the owning workspace, never in a cross-user cache.
export async function conditionalGet(path: string, etag?: string) {
  const headers = new Headers();
  const token = getToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (etag) headers.set("If-None-Match", etag);
  const response = await fetch(path, { headers, cache: "no-store" });
  if (response.status === 304) return { etag, data: undefined };
  if (!response.ok)
    throw new Error((await response.text()) || response.statusText);
  return {
    etag: response.headers.get("etag") || undefined,
    data: await response.json(),
  };
}
