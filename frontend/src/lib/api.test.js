import axios from "axios";
import { API, clearOracleSession, createApiClient, oracleSsoMember, ORACLE_LOGIN_KEY, resolveApiBase, restoreOracleLogin, signOutOracle, startOracleSession } from "./api";

jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));
const LEGACY_KEY = "cb_oracle_session";
const originalAdapter = axios.defaults.adapter;
const marker = () => localStorage.getItem(ORACLE_LOGIN_KEY);
const member = { auth: "oracle", csrf_token: "session-csrf" };
const ok = (config, data = {}, headers = {}, status = 200) => ({ config, data, headers, status, statusText: "OK" });
const unauthorized = (config, detail = "Session expired or invalid", status = 401) => new axios.AxiosError(
  detail, "ERR_BAD_REQUEST", config, null, { config, status, data: { detail }, headers: {} },
);
let adapter, expired;
const client = () => createApiClient(jest.fn(), { onSessionExpired: expired });

beforeAll(() => {
  Object.defineProperty(window, "crypto", { configurable: true, value: require("crypto").webcrypto });
});

beforeEach(() => {
  clearOracleSession();
  localStorage.clear(); sessionStorage.clear();
  adapter = jest.fn();
  axios.defaults.adapter = adapter;
  expired = jest.fn();
});
afterEach(() => { axios.defaults.adapter = originalAdapter; });

test("local API uses the browser's hostname so session cookies remain same-site", () => {
  expect(resolveApiBase("http://127.0.0.1:8001", "localhost")).toBe("http://localhost:8001/api");
  expect(resolveApiBase("http://localhost:8001/", "127.0.0.1")).toBe("http://127.0.0.1:8001/api");
  expect(resolveApiBase("https://api.example.com", "localhost")).toBe("https://api.example.com/api");
  expect(resolveApiBase("/")).toBe("/api");
});

test("Oracle SSO checks the new cookie before replacing a previous login marker", async () => {
  const previous = startOracleSession("old-csrf");
  adapter.mockImplementation(async (config) => ok(config, { ...member, oracle_sso: true }));
  const confirmed = await oracleSsoMember();
  expect(adapter.mock.calls[0][0]).toMatchObject({ url: `${API}/me`, withCredentials: true });
  expect(adapter.mock.calls[0][0].headers.get("Authorization")).toBeUndefined();
  expect(marker()).toBe(previous);
  startOracleSession(confirmed.csrf_token);
  expect(marker()).not.toBe(previous);
  await client().post("/auth/logout");
  expect(adapter.mock.calls[1][0].headers.get("X-CSRF-Token")).toBe(member.csrf_token);
});

test("a completed-SSO URL cannot promote a password session to a verified SSO session", async () => {
  adapter.mockImplementation(async (config) => ok(config, member));
  await expect(oracleSsoMember()).rejects.toThrow("could not be verified");
  expect(marker()).toBeNull();
});

test("the browser uses the Oracle cookie and ignores a returned bearer token", async () => {
  startOracleSession(member.csrf_token);
  adapter.mockImplementation(async (config) => ok(config, {}, { "x-costbridge-token": "unused-token" }));
  const api = client();
  await api.post("/erp/push");
  await api.get("/erp/batches");
  for (const [config] of adapter.mock.calls) {
    expect(config.withCredentials).toBe(true);
    expect(config.headers.get("Authorization")).toBeUndefined();
  }
  expect(adapter.mock.calls[0][0].headers.get("X-CSRF-Token")).toBe(member.csrf_token);
  expect(localStorage.getItem(LEGACY_KEY)).toBeNull();
  expect(Object.values(localStorage)).toEqual([marker()]);
  expect(sessionStorage.getItem("cb_csrf")).toBeNull();
  expect(adapter.mock.calls.filter(([c]) => c.url === "/erp/push")).toHaveLength(1);
});

test("an upgraded browser removes the old token and gets its CSRF value during startup", async () => {
  localStorage.setItem(LEGACY_KEY, '{"token":"old-token"}');
  sessionStorage.setItem("cb_csrf", "old-csrf");
  expect(restoreOracleLogin()).toBe(marker());
  expect(marker()).toBeTruthy();
  expect(localStorage.getItem(LEGACY_KEY)).toBeNull();
  expect(sessionStorage.getItem("cb_csrf")).toBeNull();
  adapter.mockImplementation(async (config) => ok(config, config.url === "/bootstrap" ? { me: member } : {}));
  const api = client();
  await api.get("/bootstrap");
  await api.post("/erp/push");
  expect(adapter.mock.calls.map(([config]) => config.url)).toEqual(["/bootstrap", "/erp/push"]);
  expect(adapter.mock.calls[1][0].headers.get("X-CSRF-Token")).toBe(member.csrf_token);
});

test("email sign-in continues using the Clerk token", async () => {
  adapter.mockImplementation(async (config) => ok(config));
  await createApiClient(async () => "clerk-token").get("/bootstrap");
  expect(adapter.mock.calls[0][0].headers.get("Authorization")).toBe("Bearer clerk-token");
});

test("cookie recovery retries a rejected push only for the same session", async () => {
  startOracleSession(member.csrf_token);
  let attempts = 0;
  adapter.mockImplementation(async (config) => {
    if (config.url === `${API}/me`) {
      expect(config.headers.get("Authorization")).toBeUndefined();
      expect(config.withCredentials).toBe(true);
      return ok(config, member);
    }
    if (++attempts === 1) throw unauthorized(config);
    return ok(config, { status: "running" }, {}, 202);
  });
  expect((await client().post("/erp/push")).status).toBe(202);
  expect(attempts).toBe(2);
  expect(expired).not.toHaveBeenCalled();
});

test("concurrent failed requests share one cookie check", async () => {
  startOracleSession(member.csrf_token);
  let finishRecovery, recoveryConfig;
  const recovery = new Promise((resolve) => { finishRecovery = resolve; });
  adapter.mockImplementation(async (config) => {
    if (config.url === `${API}/me`) { recoveryConfig = config; return recovery; }
    if (!config._oracleSessionRetried) throw unauthorized(config);
    return ok(config);
  });
  const pending = Promise.all([client().get("/erp/batches"), client().get("/erp/status")]);
  for (let i = 0; i < 20 && !recoveryConfig; i += 1) await Promise.resolve();
  expect(recoveryConfig).toBeDefined();
  finishRecovery(ok(recoveryConfig, member));
  await pending;
  expect(adapter.mock.calls.filter(([c]) => c.url === `${API}/me`)).toHaveLength(1);
  expect(expired).not.toHaveBeenCalled();
});

test("a revoked cookie fails recovery, clears the login, and redirects once", async () => {
  startOracleSession(member.csrf_token);
  adapter.mockImplementation(async (config) => { throw unauthorized(config); });
  await expect(client().get("/erp/status")).rejects.toMatchObject({ response: { status: 401 } });
  expect(marker()).toBeNull();
  expect(adapter).toHaveBeenCalledTimes(2);
  expect(expired).toHaveBeenCalledTimes(1);
});

test("temporary network and upstream Oracle failures preserve the login", async () => {
  const login = startOracleSession(member.csrf_token);
  adapter.mockImplementationOnce(async (config) => { throw unauthorized(config); })
    .mockImplementationOnce(async (config) => { throw unauthorized(config, "Service unavailable", 503); })
    .mockImplementationOnce(async (config) => { throw unauthorized(config, "Oracle authorization failed"); });
  await expect(client().get("/erp/status")).rejects.toMatchObject({ response: { status: 503 } });
  await expect(client().get("/oracle/my-projects")).rejects.toMatchObject({ response: { status: 401 } });
  expect(adapter.mock.calls.map(([config]) => config.url)).toEqual(["/erp/status", `${API}/me`, "/oracle/my-projects"]);
  expect(marker()).toBe(login);
  expect(expired).not.toHaveBeenCalled();
});

test("a rejected push is never replayed under a different Oracle cookie", async () => {
  startOracleSession(member.csrf_token);
  adapter.mockImplementation(async (config) => {
    if (config.url === `${API}/me`) return ok(config, { ...member, csrf_token: "other-session-csrf" });
    throw unauthorized(config);
  });
  await expect(client().post("/erp/push")).rejects.toThrow("Your Oracle sign-in changed");
  expect(adapter.mock.calls.filter(([c]) => c.url === "/erp/push")).toHaveLength(1);
});

test("a response from before sign-out cannot recreate the login", async () => {
  startOracleSession(member.csrf_token);
  let finish;
  adapter.mockImplementation((config) => new Promise((resolve) => {
    finish = () => resolve(ok(config, { me: member }));
  }));
  const pending = client().get("/bootstrap");
  for (let i = 0; i < 10 && !finish; i += 1) await Promise.resolve();
  clearOracleSession();
  finish(); await pending;
  expect(marker()).toBeNull();
});

test("a late authentication failure from a previous login cannot clear the current login", async () => {
  startOracleSession(member.csrf_token);
  let rejectOld;
  adapter.mockImplementation((config) => new Promise((resolve, reject) => {
    rejectOld = () => reject(unauthorized(config));
  }));
  const pending = client().get("/erp/status");
  for (let i = 0; i < 10 && !rejectOld; i += 1) await Promise.resolve();
  const current = startOracleSession("new-login-csrf");
  rejectOld();
  await expect(pending).rejects.toMatchObject({ response: { status: 401 } });
  expect(marker()).toBe(current);
  expect(expired).not.toHaveBeenCalled();
});

test("an unconfirmed sign-out keeps the login available for a retry", async () => {
  const login = startOracleSession(member.csrf_token);
  const post = jest.fn().mockRejectedValue(new Error("network unavailable"));
  await signOutOracle({ post });
  expect(post).toHaveBeenCalledWith("/auth/logout");
  expect(marker()).toBe(login);
});

test("identical concurrent reads are shared across clients without caching later reads", async () => {
  startOracleSession(member.csrf_token);
  let finish;
  adapter.mockImplementationOnce((config) => new Promise((resolve) => { finish = () => resolve(ok(config)); }));
  const first = client().get("/master"), second = client().get("/master");
  for (let i = 0; i < 10 && !finish; i += 1) await Promise.resolve();
  expect(adapter).toHaveBeenCalledTimes(1);
  finish(); await Promise.all([first, second]);
  adapter.mockImplementation(async (config) => ok(config));
  await client().get("/master");
  expect(adapter).toHaveBeenCalledTimes(2);
});

test("failed reads are removed from the shared request map", async () => {
  startOracleSession(member.csrf_token);
  adapter.mockImplementationOnce(async (config) => { throw unauthorized(config, "Database unavailable", 503); });
  await expect(client().get("/master")).rejects.toMatchObject({ response: { status: 503 } });
  adapter.mockImplementation(async (config) => ok(config));
  await client().get("/master");
  expect(adapter).toHaveBeenCalledTimes(2);
});

test("requests with different filters are never shared", async () => {
  startOracleSession(member.csrf_token);
  adapter.mockImplementation(async (config) => ok(config));
  await Promise.all([client().get("/erp/cost-transactions", { params: { status: "sent" } }),
    client().get("/erp/cost-transactions", { params: { status: "error" } })]);
  expect(adapter).toHaveBeenCalledTimes(2);
});
