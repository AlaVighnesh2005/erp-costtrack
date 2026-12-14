import React, { act, useContext } from "react";
import { createRoot } from "react-dom/client";
import ClerkAuthProvider from "./ClerkAuthProvider";
import { ApiTokenContext } from "@/context/ApiTokenContext";

let mockClerkAllowed = false;
let mockSessionState = {};
const mockGetToken = jest.fn(async () => "clerk-test-token");

jest.mock("react-router-dom", () => ({ useNavigate: () => jest.fn() }));
jest.mock("@clerk/react", () => ({
  ClerkProvider: ({ children }) => {
    if (!mockClerkAllowed) throw new Error("Oracle sign-in must not initialize Clerk");
    return children;
  },
  useAuth: () => {
    if (!mockClerkAllowed) throw new Error("Oracle transport must not request Clerk tokens");
    return { getToken: mockGetToken, ...mockSessionState };
  },
}));

test("Oracle login/session renders immediately without Clerk configuration or scripts", async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  const original = global.fetch;
  global.fetch = jest.fn();
  const host = document.createElement("div"), root = createRoot(host);
  try {
    await act(async () => root.render(<ClerkAuthProvider bypass><p>Oracle form</p></ClerkAuthProvider>));
    expect(host.textContent).toBe("Oracle form");
    expect(global.fetch).not.toHaveBeenCalled();
  } finally {
    await act(async () => root.unmount());
    global.fetch = original;
  }
});

test("Clerk sign-in still supplies Clerk tokens to the API transport", async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  const original = global.fetch;
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ enabled: true, publishable_key: "pk_test_fixture" }) }));
  mockClerkAllowed = true;
  mockGetToken.mockResolvedValue("clerk-test-token");
  let supplied;
  function Child() {
    supplied = useContext(ApiTokenContext);
    return <p>Clerk form</p>;
  }
  const host = document.createElement("div"), root = createRoot(host);
  try {
    await act(async () => root.render(<ClerkAuthProvider><Child /></ClerkAuthProvider>));
    expect(host.textContent).toBe("Clerk form");
    expect(await supplied()).toBe("clerk-test-token");
    expect(global.fetch).toHaveBeenCalledTimes(1);
  } finally {
    await act(async () => root.unmount());
    global.fetch = original;
    mockClerkAllowed = false;
  }
});

test("a disabled email sign-in configuration shows the Oracle option without retrying", async () => {
  const original = global.fetch;
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ enabled: false }) }));
  const host = document.createElement("div"), root = createRoot(host);
  const back = jest.fn();
  try {
    await act(async () => root.render(<ClerkAuthProvider onBackToOracle={back}><p>Account</p></ClerkAuthProvider>));
    expect(host.textContent).toContain("Email sign-in is unavailable");
    expect(global.fetch).toHaveBeenCalledTimes(1);
    await act(async () => host.querySelector("button").click());
    expect(back).toHaveBeenCalledTimes(1);
  } finally {
    await act(async () => root.unmount());
    global.fetch = original;
  }
});

test("background Clerk startup reports a verified session without displaying a loader", async () => {
  const original = global.fetch;
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ enabled: true, publishable_key: "pk_test_fixture" }) }));
  mockClerkAllowed = true;
  mockSessionState = { isLoaded: false };
  const host = document.createElement("div"), root = createRoot(host);
  const onSessionChange = jest.fn();
  const render = () => act(async () => root.render(
    <ClerkAuthProvider restoring onSessionChange={onSessionChange}><p>Workspace</p></ClerkAuthProvider>
  ));
  try {
    await render();
    expect(host.textContent).toBe("");
    expect(onSessionChange).not.toHaveBeenCalled();
    mockSessionState = { isLoaded: true, isSignedIn: true };
    await render();
    expect(onSessionChange).toHaveBeenCalledWith(true);
    expect(host.textContent).toBe("");
  } finally {
    await act(async () => root.unmount());
    global.fetch = original;
    mockClerkAllowed = false;
    mockSessionState = {};
  }
});
