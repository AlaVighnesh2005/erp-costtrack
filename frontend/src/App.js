import { useState, useEffect } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { Show, SignIn, SignUp } from "@clerk/react";
import { Toaster } from "@/components/ui/sonner";
import ClerkAuthProvider from "@/components/auth/ClerkAuthProvider";
import OracleSignIn from "@/components/auth/OracleSignIn";
import SignInPanel from "@/components/auth/SignInPanel";
import { AppProvider, isEntryPath, isLightWorkspace, useApp } from "@/context/AppContext";
import { clearOracleSession, errMsg, ORACLE_LOGIN_KEY, restoreOracleLogin } from "@/lib/api";
import Layout, { pageLabel, pagePermission } from "@/components/Layout";
import { LoadingPanel, PageLoading, WorkspaceOpening } from "@/components/LoadingState";
import { Button } from "@/components/ui/button";
import Dashboard from "@/pages/Dashboard";
import Planning from "@/pages/Planning";
import UsageEntry from "@/pages/UsageEntry";
import MaterialEntry from "@/pages/MaterialEntry";
import Approvals from "@/pages/Approvals";
import RateCards from "@/pages/RateCards";
import Setup from "@/pages/Setup";
import Reports from "@/pages/Reports";
import ErpSync from "@/pages/ErpSync";
import Users from "@/pages/Users";
import Pending from "@/pages/Pending";
import MasterData from "@/pages/MasterData";
import MasterList from "@/pages/MasterList";
import MyWork from "@/components/MyWork";

const AuthBrand = () => (
  <div className="flex items-center gap-3">
    <span className="cb-brand-mark size-10 text-sm" aria-hidden="true">CB</span>
    <div>
      <p className="text-xl font-bold leading-tight tracking-tight">CostBridge</p>
      <p className="text-sm font-medium opacity-90">by Edvenswa</p>
    </div>
  </div>
);

const AuthShell = ({ children, signIn = false }) => (
  <div className="grid min-h-dvh bg-background lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
    <aside className="cb-auth-photo hidden flex-col justify-between gap-20 p-10 text-white lg:flex xl:p-14">
      <AuthBrand />
      <div className="max-w-lg">
        <p className="text-4xl font-bold leading-tight tracking-tight xl:text-5xl">Track your site costs</p>
        <p className="mt-3 max-w-sm text-base leading-relaxed text-white/90">Record labor, equipment, and materials for review and Oracle Fusion project costing.</p>
      </div>
    </aside>
    {signIn ? <SignInPanel>{children}</SignInPanel> : (
      <main className="flex min-w-0 flex-col items-center justify-center px-4 py-6 sm:p-8">
        <div className="mb-5 w-full max-w-md lg:hidden"><AuthBrand /></div>
        <div className="flex w-full max-w-md justify-center">{children}</div>
      </main>
    )}
  </div>
);

const Gate = ({ k, children }) => {
  const { can } = useApp();
  return can(k) ? children : <Navigate to="/" replace />;
};

const Protected = () => {
  const { me, master, masterComplete, masterError, reloadMaster, error, reloadAccount, can, ensureEntryProjects } = useApp();
  const location = useLocation();
  const entryPage = isEntryPath(location.pathname);
  const permission = pagePermission(location.pathname);
  const myWork = location.pathname.replace(/\/$/, "") === "/my-work";
  const compactPage = entryPage || isLightWorkspace(location.pathname);
  const forbidden = permission && !can(permission);
  useEffect(() => {
    if (!me || me.role === "pending" || forbidden) return;
    if (entryPage || myWork) ensureEntryProjects?.();
    if (!entryPage && !myWork && !masterComplete && !masterError) reloadMaster();
  }, [me, forbidden, entryPage, myWork, masterComplete, masterError, reloadMaster, ensureEntryProjects]);
  if (error) {
    return (
      <WorkspaceOpening message="Could not load your account" error={errMsg(error)}
        action={(
          <div className="flex flex-wrap gap-2">
            <Button type="button" onClick={reloadAccount}>Retry</Button>
            <Button type="button" variant="outline" onClick={() => {
              clearOracleSession();
              window.location.href = "/sign-in";
            }}>Return to sign-in</Button>
          </div>
        )} />
    );
  }
  if (!me) return <WorkspaceOpening />;
  if (me.role === "pending") return <Pending />;
  if (forbidden) return <Navigate to="/" replace />;
  const waitingForMaster = !master || (!compactPage && !masterComplete);
  const catalogError = masterError && "CostBridge couldn’t load the latest reference data.";
  return (
    <Layout>
      {waitingForMaster ? (
        <PageLoading title={pageLabel(location.pathname)} message="Loading reference data…" error={catalogError} onRetry={reloadMaster} />
      ) : (
        <>
          {catalogError && !entryPage && !myWork && <div className="mb-4"><LoadingPanel error={catalogError} onRetry={reloadMaster} /></div>}
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/my-work" element={<MyWork />} />
            <Route path="/planning" element={<Gate k="planning"><Planning key={location.search} /></Gate>} />
            <Route path="/labor" element={<Gate k="labor"><UsageEntry key={"labor" + location.search} type="labor" /></Gate>} />
            <Route path="/equipment" element={<Gate k="equipment"><UsageEntry key={"equipment" + location.search} type="equipment" /></Gate>} />
            <Route path="/material" element={<Gate k="material"><MaterialEntry key={location.search} /></Gate>} />
            <Route path="/approvals" element={<Gate k="approvals"><Approvals /></Gate>} />
            <Route path="/rate-cards" element={<Gate k="rates"><RateCards /></Gate>} />
            <Route path="/setup" element={<Gate k="setup"><Setup /></Gate>} />
            <Route path="/reports" element={<Gate k="reports"><Reports /></Gate>} />
            <Route path="/erp" element={<Gate k="erp"><ErpSync key={location.search} /></Gate>} />
            <Route path="/users" element={<Gate k="users"><Users /></Gate>} />
            <Route path="/master" element={<Gate k="master"><MasterData /></Gate>} />
            <Route path="/master/:entity" element={<Gate k="master"><MasterList /></Gate>} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </>
      )}
    </Layout>
  );
};

function FusionLaunch({ onLoginSuccess }) {
  const navigate = useNavigate();
  const [error, setError] = useState("");
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const jwt = params.get("jwt");
    const user = params.get("user");
    if (!jwt && !user) {
      navigate("/sign-in", { replace: true });
      return;
    }
    const apiBase = process.env.REACT_APP_BACKEND_URL || "";
    fetch(`${apiBase}/api/auth/fusion/launch`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ jwt, user, cookie_only: true }),
    })
      .then(async (res) => {
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw new Error(err.detail || "Fusion launch failed");
        }
        return res.json();
      })
      .then((data) => {
        try {
          sessionStorage.setItem(ORACLE_LOGIN_KEY, JSON.stringify(data));
        } catch {
          // ignore storage errors
        }
        onLoginSuccess(data);
      })
      .catch((err) => {
        setError(err.message || "Unable to sign in from Oracle Fusion");
        setTimeout(() => navigate("/sign-in", { replace: true }), 2000);
      });
  }, [navigate, onLoginSuccess]);

  return (
    <div className="flex min-h-screen items-center justify-center bg-background p-6 text-center">
      <div className="space-y-2">
        <p className="text-sm font-medium text-foreground">
          {error ? error : "Signing you into CostBridge from Oracle Fusion..."}
        </p>
        {error && <p className="text-xs text-muted-foreground">Redirecting to sign-in...</p>}
      </div>
    </div>
  );
}

function AppRoutes() {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const [showClerk, setShowClerk] = useState(false);
  const [oracleLogin, setOracleLogin] = useState(restoreOracleLogin);
  const signInPage = pathname.startsWith("/sign-in");
  const signUpPage = pathname.startsWith("/sign-up");
  const fusionLaunchPage = pathname.startsWith("/fusion-launch");
  useEffect(() => {
    const label = signInPage ? "Sign in" : signUpPage ? "Sign up" : pageLabel(pathname);
    document.title = `${label} | CostBridge`;
  }, [pathname, signInPage, signUpPage]);
  useEffect(() => {
    if (!oracleLogin) return undefined;
    const onStorage = (event) => {
      if (event.key !== ORACLE_LOGIN_KEY || event.newValue === oracleLogin) return;
      if (event.newValue) window.location.reload();
      else window.location.replace("/sign-in");
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [oracleLogin]);
  const showOracleSignIn = () => {
    setShowClerk(false);
    navigate("/sign-in", { replace: true });
  };

  return (
      <ClerkAuthProvider bypass={!!oracleLogin || fusionLaunchPage || (!showClerk && signInPage)}
        onBackToOracle={showOracleSignIn} signInPage={signInPage}>
        <Routes>
          <Route path="/fusion-launch" element={
            <FusionLaunch onLoginSuccess={(login) => {
              setOracleLogin(login);
              navigate("/my-work", { replace: true });
            }} />
          } />
          <Route path="/sign-in/*" element={
            <AuthShell signIn>
              {showClerk ? (
                <div>
                  <SignIn routing="path" path="/sign-in" signUpUrl="/sign-up" forceRedirectUrl="/my-work" withSignUp />
                  <div className="mt-4 text-center">
                    <Button variant="link"
                      type="button"
                      onClick={() => setShowClerk(false)}
                    >
                      Back to Oracle Fusion sign-in
                    </Button>
                  </div>
                </div>
              ) : (
                <OracleSignIn
                  onLoginSuccess={(login) => {
                    setOracleLogin(login);
                    navigate("/my-work", { replace: true });
                  }}
                  onSwitchToClerk={() => setShowClerk(true)}
                />
              )}
            </AuthShell>
          } />
          <Route path="/sign-up/*" element={<AuthShell><SignUp routing="path" path="/sign-up" signInUrl="/sign-in" forceRedirectUrl="/my-work" /></AuthShell>} />
          <Route path="/*" element={
            oracleLogin ? (
              <AppProvider><Protected /></AppProvider>
            ) : (
              <>
                <Show when="signed-in"><AppProvider><Protected /></AppProvider></Show>
                <Show when="signed-out"><Navigate to="/sign-in" replace /></Show>
              </>
            )
          } />
        </Routes>
        <Toaster theme="light" richColors position="top-right" />
      </ClerkAuthProvider>
  );
}

export default function App() {
  return <BrowserRouter><AppRoutes /></BrowserRouter>;
}
