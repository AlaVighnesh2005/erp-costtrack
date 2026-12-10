import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ClerkProvider, useAuth } from "@clerk/react";
import { WorkspaceOpening } from "@/components/LoadingState";
import { Button } from "@/components/ui/button";
import { ApiTokenContext } from "@/context/ApiTokenContext";

const appearance = { variables: { colorPrimary: "#5f222d", borderRadius: "0.5rem", fontFamily: '"Source Sans 3", "Segoe UI", sans-serif' } };

const BACKEND_URL = process.env.REACT_APP_BACKEND_URL || "http://127.0.0.1:8001";

function TokenBridge({ children, fallback }) {
  const { getToken, isLoaded } = useAuth();
  return <ApiTokenContext.Provider value={getToken}>{isLoaded === false ? fallback : children}</ApiTokenContext.Provider>;
}

export default function ClerkAuthProvider({ children, bypass = false, onBackToOracle, signInPage = false }) {
  const navigate = useNavigate();
  const [config, setConfig] = useState(null);
  const [unavailable, setUnavailable] = useState(false);

  useEffect(() => {
    if (bypass) return undefined;
    let cancelled = false;
    let timer;
    let request;
    const load = async (attempt = 0) => {
      request = new AbortController();
      const deadline = setTimeout(() => request.abort(), 5000);
      try {
        const response = await fetch(`${BACKEND_URL}/api/clerk/config`, { signal: request.signal });
        if (!response.ok) throw new Error("Clerk configuration request failed");
        const cfg = await response.json();
        if (cancelled) return;
        if (cfg.enabled === false) {
          setUnavailable(true);
          return;
        }
        if (cfg.enabled && cfg.publishable_key) {
          setConfig(cfg);
          setUnavailable(false);
          return;
        }
      } catch {} finally { clearTimeout(deadline); }
      if (cancelled) return;
      if (attempt >= 2) return setUnavailable(true);
      timer = setTimeout(() => load(attempt + 1), 1500);
    };
    setConfig(null);
    setUnavailable(false);
    load();
    return () => { cancelled = true; clearTimeout(timer); request?.abort(); };
  }, [bypass]);

  if (bypass) return children;
  const back = onBackToOracle && <Button type="button" variant="outline" onClick={onBackToOracle}>Back to Oracle Fusion sign-in</Button>;
  const opening = <WorkspaceOpening message="Opening email sign-in…" action={back} focus signInPage={signInPage} />;
  if (unavailable) {
    return <WorkspaceOpening message="Email sign-in is unavailable" error="Use your Oracle Fusion account or try email sign-in again later." focus signInPage={signInPage}
      action={back || <Button type="button" onClick={() => navigate("/sign-in", { replace: true })}>Return to sign-in</Button>} />;
  }
  if (!config) return opening;
  return (
    <ClerkProvider
      publishableKey={config.publishable_key}
      proxyUrl={config.proxy_url || undefined}
      appearance={appearance}
      routerPush={(to) => navigate(to)}
      routerReplace={(to) => navigate(to, { replace: true })}
      signInUrl="/sign-in"
      signUpUrl="/sign-up"
      signInFallbackRedirectUrl="/"
      signUpFallbackRedirectUrl="/"
      afterSignOutUrl="/"
    >
      <TokenBridge fallback={opening}>{children}</TokenBridge>
    </ClerkProvider>
  );
}
