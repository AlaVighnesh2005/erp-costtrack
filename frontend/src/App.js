import { useState, useEffect } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { Show, SignIn, SignUp } from "@clerk/react";
import { Toaster } from "@/components/ui/sonner";
import ClerkAuthProvider from "@/components/auth/ClerkAuthProvider";
import OracleSignIn from "@/components/auth/OracleSignIn";
import SignInPanel from "@/components/auth/SignInPanel";
import { AppProvider, isEntryPath, isLightWorkspace, useApp } from "@/context/AppContext";
import { clearOracleSession, errMsg, oracleSsoMember, ORACLE_LOGIN_KEY, restoreOracleLogin, startOracleSession } from "@/lib/api";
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

function AppRoutes() {
  const navigate = useNavigate();
  const { pathname, search } = useLocation();
  const [showClerk, setShowClerk] = useState(false);
  const [clerkSignedIn, setClerkSignedIn] = useState(false);
  const ssoResult = new URLSearchParams(search).get("oracle-sso");
  const completingLaunch = pathname === "/my-work" && ssoResult === "launched";
  const completingSso = completingLaunch || (pathname === "/my-work" && ssoResult === "complete");
  const launchStatusPage = pathname === "/oracle-launch-status";
  const [oracleLogin, setOracleLogin] = useState(() => completingSso ? null : restoreOracleLogin());
  const signInPage = pathname.startsWith("/sign-in");
  const signUpPage = pathname.startsWith("/sign-up");
  useEffect(() => {
    if (!completingSso) return undefined;
    const controller = new AbortController();
    oracleSsoMember(controller.signal).then((member) => {
      if (controller.signal.aborted) return;
      restoreOracleLogin(); // Remove obsolete browser tokens before rotating the UI marker.
      setOracleLogin(startOracleSession(member.csrf_token));
      navigate("/my-work", { replace: true });
    }).catch(() => {
      if (controller.signal.aborted) return;
      clearOracleSession();
      setOracleLogin(null);
      navigate(completingLaunch ? "/oracle-launch-status" : "/sign-in?oracle-sso=failed", { replace: true });
    });
    return () => controller.abort();
  }, [completingLaunch, completingSso, navigate]);
  useEffect(() => {
    const label = launchStatusPage ? "Oracle launch" : signInPage ? "Sign in" : signUpPage ? "Sign up" : pageLabel(pathname);
    document.title = `${label} | CostBridge`;
  }, [pathname, launchStatusPage, signInPage, signUpPage]);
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
  const restoringClerk = !oracleLogin && !completingSso && !launchStatusPage && !showClerk && !signInPage && !signUpPage && !clerkSignedIn;
  const oracleForm = <OracleSignIn
    ssoFailed={ssoResult === "failed"}
    onLoginSuccess={(login) => {
      setOracleLogin(login);
      navigate("/my-work", { replace: true });
    }}
    onSwitchToClerk={() => {
      setShowClerk(true);
      if (!signInPage) navigate("/sign-in", { replace: true });
    }}
  />;

  return (
    <>
      {restoringClerk && <AuthShell signIn>{oracleForm}</AuthShell>}
      <ClerkAuthProvider bypass={!!oracleLogin || completingSso || launchStatusPage || (!showClerk && signInPage)}
        onBackToOracle={showOracleSignIn} signInPage={signInPage}
        restoring={restoringClerk} onSessionChange={setClerkSignedIn}>
        <Routes>
          <Route path="/oracle-launch-status" element={
            <WorkspaceOpening focus message="Could not open CostBridge from Oracle"
              error="Return to the Oracle tab, confirm you are signed in, and open CostBridge again. If this keeps happening, contact your CostBridge administrator."
              action={<Button type="button" variant="outline" onClick={showOracleSignIn}>Open regular sign-in</Button>} />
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
              ) : oracleForm}
            </AuthShell>
          } />
          <Route path="/sign-up/*" element={<AuthShell><SignUp routing="path" path="/sign-up" signInUrl="/sign-in" forceRedirectUrl="/my-work" /></AuthShell>} />
          <Route path="/*" element={
            completingSso ? <WorkspaceOpening message="Verifying your Oracle sign-in…" /> : oracleLogin ? (
              <AppProvider><Protected /></AppProvider>
            ) : (
              <>
                <Show when="signed-in"><AppProvider><Protected /></AppProvider></Show>
                <Show when="signed-out"><Navigate to="/sign-in" replace /></Show>
              </>
            )
          } />
        </Routes>
      </ClerkAuthProvider>
      <Toaster theme="light" richColors position="top-right" />
    </>
  );
}

export default function App() {
  return <BrowserRouter><AppRoutes /></BrowserRouter>;
}
