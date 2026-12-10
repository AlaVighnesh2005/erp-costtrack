import { UserButton } from "@clerk/react";
import { ShieldAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useApp } from "@/context/AppContext";
import { signOutOracle, useApi } from "@/lib/api";
import { useEffect, useRef } from "react";

export default function Pending() {
  const { me, reloadAccount } = useApp();
  const api = useApi();
  const signInStatus = useRef(null);
  useEffect(() => { signInStatus.current?.focus(); }, []);
  return (
    <div className="cb-grid-bg flex min-h-screen items-center justify-center p-6">
      <div className="cb-card max-w-md p-8 text-center cb-rise" data-testid="pending-access">
        <ShieldAlert className="mx-auto mb-4 h-10 w-10 text-amber-500" />
        <h1 ref={signInStatus} tabIndex={-1} className="text-2xl font-bold">Awaiting access</h1>
        <p className="mt-3 text-sm text-muted-foreground">
          You're signed in as <span className="text-foreground">{me?.email}</span>. An administrator needs to assign you a role
          (Foreman, Store Manager, Project Manager or Cost Controller) before you can use CostBridge.
        </p>
        <div className="mt-6 flex flex-wrap justify-center gap-2">
          <Button type="button" onClick={reloadAccount}>Check again</Button>
          {me?.auth === "oracle" ? <Button type="button" variant="outline" onClick={() => signOutOracle(api)}>Sign out</Button> : <UserButton />}
        </div>
      </div>
    </div>
  );
}
