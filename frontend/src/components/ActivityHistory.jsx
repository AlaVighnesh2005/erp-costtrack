import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { errMsg, useApi } from "@/lib/api";

const timestamp = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "medium" });

export function ActivityTime({ value, fallback = "—" }) {
  const date = value && new Date(value);
  if (!date || !Number.isFinite(date.getTime())) return <span className="text-muted-foreground">{fallback}</span>;
  return <time className="whitespace-nowrap tabular-nums" dateTime={date.toISOString()} title={date.toISOString()}>{timestamp.format(date)}</time>;
}

export default function ActivityHistory({ path, refreshKey, empty = "No activity recorded." }) {
  const api = useApi();
  const [events, setEvents] = useState(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    setError("");
    setEvents(null);
    api.get(path).then(({ data }) => { if (active) setEvents(data); })
      .catch((error) => { if (active) setError(errMsg(error)); });
    return () => { active = false; };
  }, [api, path, refreshKey, attempt]);

  if (error) return <div className="flex flex-wrap items-center gap-2 text-sm text-destructive" role="alert">
    <span>{error}</span><Button size="sm" variant="outline" onClick={() => setAttempt((value) => value + 1)}>Reload history</Button>
  </div>;
  if (events === null) return <p className="text-sm text-muted-foreground" role="status">Loading history…</p>;
  if (!events.length) return <p className="text-sm text-muted-foreground">{empty}</p>;
  return <ol className="space-y-2 border-l border-border pl-4">
    {events.map((event) => <li key={event.id} className="text-sm">
      <div className="first-letter:uppercase">{event.action}</div>
      <div className="text-xs text-muted-foreground"><ActivityTime value={event.at} />{event.by && ` · ${event.by}`}</div>
    </li>)}
  </ol>;
}
