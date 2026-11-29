import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { api, clearSession, getToken, getUser, saveSession } from "./api";

interface AuthUser {
  user_id: number;
  username: string;
}

interface AuthCtx {
  user: AuthUser | null;
  login: (username: string, password: string) => Promise<void>;
  register: (username: string, password: string) => Promise<void>;
  logout: () => void;
  ready: boolean;
}

const Ctx = createContext<AuthCtx | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [ready, setReady] = useState(false);

  // 刷新/重连：用本地令牌向后端校验，恢复登录态
  useEffect(() => {
    const token = getToken();
    const cached = getUser();
    if (!token || !cached) {
      setReady(true);
      return;
    }
    api
      .me()
      .then((me) => setUser({ user_id: me.user_id, username: me.username }))
      .catch(() => clearSession())
      .finally(() => setReady(true));
  }, []);

  const login = useCallback(async (username: string, password: string) => {
    const out = await api.login(username, password);
    saveSession(out.token, out.user_id, out.username);
    setUser({ user_id: out.user_id, username: out.username });
  }, []);

  const register = useCallback(async (username: string, password: string) => {
    const out = await api.register(username, password);
    saveSession(out.token, out.user_id, out.username);
    setUser({ user_id: out.user_id, username: out.username });
  }, []);

  const logout = useCallback(() => {
    clearSession();
    setUser(null);
  }, []);

  const value = useMemo(
    () => ({ user, login, register, logout, ready }),
    [user, login, register, logout, ready],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useAuth(): AuthCtx {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useAuth 必须在 AuthProvider 内使用");
  return ctx;
}
