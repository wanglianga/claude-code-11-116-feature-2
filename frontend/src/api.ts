import type {
  ActionInput,
  GameState,
  RoomOut,
  RuleErrorDetail,
  TokenOut,
  VersionConflictDetail,
} from "./types";

const TOKEN_KEY = "ccg_token";
const USER_KEY = "ccg_user";

export function saveSession(token: string, userId: number, username: string) {
  localStorage.setItem(TOKEN_KEY, token);
  localStorage.setItem(USER_KEY, JSON.stringify({ user_id: userId, username }));
}

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}

export function getUser(): { user_id: number; username: string } | null {
  const raw = localStorage.getItem(USER_KEY);
  return raw ? (JSON.parse(raw) as { user_id: number; username: string }) : null;
}

export function clearSession() {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(USER_KEY);
}

export class ApiError extends Error {
  status: number;
  ruleCode?: string;
  conflictState?: GameState;

  constructor(status: number, detail: unknown) {
    const d = detail as { code?: string; message?: string; current_state?: GameState };
    super(d?.message || `请求失败 (HTTP ${status})`);
    this.status = status;
    if (d?.code === "version_conflict") {
      this.ruleCode = "version_conflict";
      this.conflictState = d.current_state;
    } else if (d?.code) {
      this.ruleCode = d.code;
    }
  }
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(options.headers as Record<string, string> | undefined),
  };
  const token = getToken();
  if (token) headers["Authorization"] = `Bearer ${token}`;

  const resp = await fetch(path, { ...options, headers });
  if (resp.status === 401) {
    clearSession();
  }
  let body: unknown = null;
  const text = await resp.text();
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = text;
    }
  }
  if (!resp.ok) {
    const detail = (body as { detail?: unknown })?.detail ?? body;
    throw new ApiError(resp.status, detail);
  }
  return body as T;
}

// ---------------------------------------------------------------- 账号

export const api = {
  register: (username: string, password: string) =>
    request<TokenOut>("/api/auth/register", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    }),

  login: (username: string, password: string) =>
    request<TokenOut>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    }),

  me: () => request<{ user_id: number; username: string }>("/api/auth/me"),

  // ---------------------------------------------------------------- 房间

  createRoom: (rulesVersion: string) =>
    request<RoomOut>("/api/rooms", {
      method: "POST",
      body: JSON.stringify({ rules_version: rulesVersion }),
    }),

  joinRoom: (code: string, rulesVersion: string) =>
    request<RoomOut>("/api/rooms/join", {
      method: "POST",
      body: JSON.stringify({ code, rules_version: rulesVersion }),
    }),

  confirmRoom: (code: string, rulesVersion: string) =>
    request<RoomOut>(`/api/rooms/${code}/confirm`, {
      method: "POST",
      body: JSON.stringify({ rules_version: rulesVersion }),
    }),

  getRoom: (code: string) => request<RoomOut>(`/api/rooms/${code}`),

  getState: (code: string) =>
    request<GameState>(`/api/rooms/${code}/state`),

  pollState: (code: string, afterVersion: number) =>
    request<GameState>(
      `/api/rooms/${code}/poll?after_version=${afterVersion}`,
    ),

  // ---------------------------------------------------------------- 动作

  submitAction: (code: string, action: ActionInput) =>
    request<GameState>(`/api/rooms/${code}/actions`, {
      method: "POST",
      body: JSON.stringify(action),
    }),
};

// 每个动作生成唯一请求号：同一意图重试时复用，保证服务端幂等
export function newRequestId(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID();
  }
  return `req-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

export function isConflict(err: unknown): err is ApiError {
  return err instanceof ApiError && err.ruleCode === "version_conflict";
}

export function ruleDetail(err: unknown): RuleErrorDetail | null {
  if (err instanceof ApiError && err.ruleCode && err.ruleCode !== "version_conflict") {
    return { code: err.ruleCode, message: err.message };
  }
  return null;
}

export function conflictDetail(err: unknown): VersionConflictDetail | null {
  if (isConflict(err) && err.conflictState) {
    return {
      code: "version_conflict",
      message: err.message,
      current_state: err.conflictState,
    };
  }
  return null;
}
