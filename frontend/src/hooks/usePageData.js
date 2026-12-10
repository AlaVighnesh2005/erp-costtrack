import { useCallback, useEffect, useRef, useState } from "react";
import { errMsg } from "@/lib/api";

export function usePageData(load) {
  const [result, setResult] = useState(null);
  const controller = useRef(null);
  const latest = useRef(load);
  const active = useRef(false);
  latest.current = load;

  const reload = useCallback(async () => {
    if (!active.current) return;
    const read = latest.current;
    controller.current?.abort();
    const request = new AbortController();
    controller.current = request;
    setResult({ read, data: null, error: "" });
    try {
      const data = await read(request.signal);
      if (!request.signal.aborted) setResult({ read, data, error: "" });
    } catch (error) {
      if (!request.signal.aborted) setResult({ read, data: null, error: errMsg(error) });
    }
  }, []);

  useEffect(() => {
    active.current = true;
    reload();
    return () => {
      active.current = false;
      controller.current?.abort();
    };
  }, [load, reload]);

  // A filter change invalidates the displayed rows even before the effect runs.
  return { data: result?.read === load ? result.data : null,
    error: result?.read === load ? result.error : "", reload };
}
