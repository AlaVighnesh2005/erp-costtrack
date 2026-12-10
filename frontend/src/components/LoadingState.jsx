import { AlertCircle, Loader2 } from "lucide-react";
import { useEffect, useRef } from "react";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/common";

export function LoadingPanel({ message, error, onRetry }) {
  return (
    <div className="cb-card p-4 sm:p-6">
      {error ? (
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div role="alert" className="flex max-w-2xl items-start gap-2 text-sm">
            <AlertCircle className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden="true" />
            <div>
              <p className="font-semibold">This page couldn’t load its data</p>
              <p className="mt-1 text-muted-foreground">{error}</p>
            </div>
          </div>
          <Button type="button" variant="outline" onClick={onRetry}>Retry</Button>
        </div>
      ) : (
        <>
          <p role="status" className="flex items-center gap-2 text-sm font-semibold text-muted-foreground">
            <Loader2 className="size-4 shrink-0 text-primary motion-safe:animate-spin" aria-hidden="true" />
            {message}
          </p>
          <div aria-hidden="true" className="mt-5 grid gap-3 sm:grid-cols-3">
            {[0, 1, 2].map((card) => (
              <div key={card} className="space-y-3 rounded-md border bg-secondary p-4">
                <div className="h-2.5 w-2/5 rounded-full bg-primary/10 motion-safe:animate-pulse" />
                <div className="h-3 w-4/5 rounded-full bg-muted motion-safe:animate-pulse" />
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

export function PageLoading({ title, message, error, onRetry }) {
  return (
    <section data-testid="page-data-placeholder">
      <PageHeader title={title} />
      <LoadingPanel message={message || `Loading ${title}…`} error={error} onRetry={onRetry} />
    </section>
  );
}

export function WorkspaceOpening({ message = "Opening your workspace…", error, action, focus = false, signInPage = false }) {
  const main = useRef(null);
  useEffect(() => { if (focus) main.current?.focus(); }, [focus, message, error]);
  return (
    <div className={signInPage ? "cb-sign-in-opening min-h-screen" : "min-h-screen bg-background"} data-testid="workspace-opening">
      <header className="cb-topbar flex items-center gap-3 px-4 sm:px-6">
        <span className="cb-brand-mark" aria-hidden="true">CB</span>
        <span className="text-lg font-bold tracking-tight">CostBridge</span>
      </header>
      <main ref={main} tabIndex={focus ? -1 : undefined} className="mx-auto w-full max-w-lg px-4 py-12 sm:py-20">
        {error ? (
          <div className="cb-card p-6">
            <div role="alert">
              <h1 className="text-xl font-bold">{message}</h1>
              <p className="mt-2 text-sm text-muted-foreground">{error}</p>
            </div>
            {action && <div className="mt-5">{action}</div>}
          </div>
        ) : <>
          <LoadingPanel message={message} />
          {action && <div className="mt-4">{action}</div>}
        </>}
      </main>
    </div>
  );
}
