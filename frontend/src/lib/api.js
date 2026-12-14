import axios from "axios";
import { useContext, useMemo } from "react";
import { toast } from "sonner";
import { ApiTokenContext } from "@/context/ApiTokenContext";

export function resolveApiBase(backendUrl, browserHostname = window.location.hostname) {
  if (backendUrl === "/") return "/api";
  const url = new URL(backendUrl);
  const loopback = new Set(["localhost", "127.0.0.1"]);
  // Keep local cookies same-site: localhost and 127.0.0.1 are different sites.
  if (loopback.has(browserHostname) && loopback.has(url.hostname)) url.hostname = browserHostname;
  return `${url.toString().replace(/\/$/, "")}/api`;
}

export const API = resolveApiBase(process.env.REACT_APP_BACKEND_URL || "http://127.0.0.1:8001");

export const ORACLE_LOGIN_KEY = "cb_oracle_login";
const LEGACY_ORACLE_KEY = "cb_oracle_session";
const SAFE_METHODS = new Set(["get", "head", "options"]);
const SESSION_ERRORS = new Set(["Session expired or invalid", "Not signed in", "Unknown user"]);
let loginInMemory = null;
let oracleCsrf = null;
let sessionRecovery = null;
const pendingGets = new Map();

function readOracleLogin() {
  try { return localStorage.getItem(ORACLE_LOGIN_KEY); } catch { return loginInMemory; }
}

function saveOracleLogin(login) {
  loginInMemory = login;
  try {
    if (login) localStorage.setItem(ORACLE_LOGIN_KEY, login);
    else localStorage.removeItem(ORACLE_LOGIN_KEY);
  } catch {}
}

export function startOracleSession(csrfToken) {
  // This value only identifies this login to the UI and request de-duplication.
  const login = window.crypto.getRandomValues(new Uint32Array(4)).join("-");
  saveOracleLogin(login);
  oracleCsrf = csrfToken ? { login, token: csrfToken } : null;
  return login;
}

export function restoreOracleLogin() {
  let legacy;
  try {
    legacy = localStorage.getItem(LEGACY_ORACLE_KEY) !== null;
    localStorage.removeItem(LEGACY_ORACLE_KEY);
  } catch {}
  try { sessionStorage.removeItem("cb_csrf"); } catch {}
  // An upgraded browser can bootstrap against its existing HttpOnly cookie.
  return readOracleLogin() || (legacy ? startOracleSession() : null);
}

export async function oracleSsoMember(signal) {
  const { data } = await axios.get(`${API}/me`, { withCredentials: true, signal, timeout: 20000 });
  if (data?.auth !== "oracle" || data.oracle_sso !== true || !data.csrf_token) {
    throw new Error("Oracle single sign-on could not be verified.");
  }
  return data;
}

function rememberOracleCsrf(login, member) {
  if (login && login === readOracleLogin() && member?.auth === "oracle" && member.csrf_token) {
    if (oracleCsrf?.login === login && oracleCsrf.token !== member.csrf_token) {
      throw new Error("Your Oracle sign-in changed. Reload the page to continue.");
    }
    oracleCsrf = { login, token: member.csrf_token };
    return member.csrf_token;
  }
  return null;
}

function recoverCookieSession(login) {
  if (sessionRecovery?.login !== login) {
    const recovery = { login };
    recovery.promise = axios.get(`${API}/me`, { withCredentials: true, timeout: 120000 })
      .then(({ data }) => {
        const token = rememberOracleCsrf(login, data);
        if (!token) throw new Error("Could not verify your Oracle session. Please sign in again.");
        return token;
      })
      .finally(() => { if (sessionRecovery === recovery) sessionRecovery = null; });
    sessionRecovery = recovery;
  }
  return sessionRecovery.promise;
}

export const clearOracleSession = () => {
  oracleCsrf = null;
  saveOracleLogin(null);
};

const isSessionFailure = (error) =>
  error?.response?.status === 401 && SESSION_ERRORS.has(error.response.data?.detail);

export async function signOutOracle(api) {
  const login = readOracleLogin();
  try {
    await api.post("/auth/logout");
  } catch (error) {
    if (!isSessionFailure(error)) {
      toast.error("Could not confirm sign-out. Please try again.");
      return;
    }
  }
  if (readOracleLogin() && readOracleLogin() !== login) return;
  clearOracleSession();
  window.location.href = "/sign-in";
}

export function createApiClient(getToken, { onSessionExpired = () => {
  if (!window.location.pathname.startsWith("/sign-in")) window.location.replace("/sign-in");
} } = {}) {
    // Oracle browser sessions use HttpOnly cookies. Clerk supplies its own token.
    const inst = axios.create({ baseURL: API, withCredentials: true, timeout: 120000 });
    inst.interceptors.request.use(async (c) => {
      const login = readOracleLogin();
      if (c._oracleLogin && c._oracleLogin !== login) throw new Error("Your Oracle sign-in changed. Please try again.");
      if (login) {
        c._oracleLogin = login;
        if (!SAFE_METHODS.has(c.method)) {
          c.headers["X-CSRF-Token"] = oracleCsrf?.login === login ? oracleCsrf.token : await recoverCookieSession(login);
        }
        return c;
      }
      try {
        const t = await getToken();
        if (t) c.headers.Authorization = `Bearer ${t}`;
      } catch {}
      return c;
    });
    inst.interceptors.response.use(
      (r) => {
        const { url, _oracleLogin } = r.config;
        if (url === "/bootstrap") rememberOracleCsrf(_oracleLogin, r.data?.me);
        if (url === "/me") rememberOracleCsrf(_oracleLogin, r.data);
        return r;
      },
      async (e) => {
        const config = e.config;
        const login = config?._oracleLogin;
        // An upstream Oracle 401 is an integration failure, not an app logout.
        if (!isSessionFailure(e) || !login || readOracleLogin() !== login) throw e;
        if (!config._oracleSessionRetried) {
          try {
            await recoverCookieSession(login);
            return inst.request({ ...config, _oracleSessionRetried: true });
          } catch (recoveryError) {
            // A temporary network/server failure is not proof the session ended.
            if (!isSessionFailure(recoveryError)) throw recoveryError;
          }
        }
        if (readOracleLogin() === login) {
          clearOracleSession();
          onSessionExpired();
        }
        throw e;
      },
    );
    const get = inst.get.bind(inst);
    inst.get = (url, config = {}) => {
      const login = readOracleLogin();
      // Share only simultaneous identical Oracle-session reads. Never cache a
      // completed response or share an abortable request with another caller.
      if (!login || config.signal || config.cancelToken || config.adapter || config.paramsSerializer || config.validateStatus || config.transformResponse || config.auth
        || (config.params && Object.getPrototypeOf(config.params) !== Object.prototype)) return get(url, config);
      const params = Object.entries(config.params || {}).sort(([a], [b]) => a.localeCompare(b));
      const key = JSON.stringify([API, url, params, login, config.headers || {}, config.responseType || "json", config.timeout ?? 120000, config.withCredentials ?? true]);
      if (!pendingGets.has(key)) {
        const pending = get(url, config).finally(() => { if (pendingGets.get(key) === pending) pendingGets.delete(key); });
        pendingGets.set(key, pending);
      }
      return pendingGets.get(key);
    };
    return inst;
}

export function useApi() {
  const getToken = useContext(ApiTokenContext);
  return useMemo(() => createApiClient(getToken), [getToken]);
}

export const errMsg = (e) => {
  const d = e?.response?.data?.detail;
  if (Array.isArray(d)) return d.map((x) => `${x.loc?.slice(-1)[0] || ""} ${x.msg}`).join("; ");
  if (d && typeof d === "object") return d.message || d.title || JSON.stringify(d);
  if (!e?.response && e?.code === "ERR_NETWORK") return "Cannot reach the CostBridge API. Check that the backend is running and its URL and allowed origins match this page. If a push started, check the batch log before retrying.";
  return d || e?.message || "Something went wrong";
};

export const usd = (n) =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 2 }).format(Number(n || 0));
export const num = (n, d = 1) => (n === null || n === undefined || n === "" ? "-" : Number(n).toLocaleString("en-US", { maximumFractionDigits: d }));
export const today = () => {
  const date = new Date();
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
};

export const ROLE_LABEL = {
  admin: "Admin", master_data_admin: "Master Data Admin", cost_controller: "Cost Controller", project_manager: "Project Manager",
  store_manager: "Store Manager", foreman: "Foreman", pending: "Awaiting access",
};
