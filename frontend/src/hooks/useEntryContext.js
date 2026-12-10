import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { errMsg, useApi } from "@/lib/api";

const empty = { tasks: [], crews: [], resources: [], messages: [], ready: false };
const POLL_MS = 60000;
const FOCUS_COOLDOWN_MS = 30000;
export const entryScopeKey = (header) => JSON.stringify([header.project_number || "", header.task_number || "", header.crew_id || "", header.date || ""]);
export const planLoadKey = (scope, plan) => plan ? JSON.stringify([scope, plan.id, plan.published_at]) : null;

export function useEntryContext(type, header, enabled = true, reuseDate = false) {
  const api = useApi();
  const key = header.plan_id ? JSON.stringify([entryScopeKey(header), header.plan_id]) : entryScopeKey(header);
  const cache = useMemo(() => ({ api, type, dates: new Map() }), [api, type]);
  const dateCache = cache.dates;
  const [state, setState] = useState({ data: empty, key: "", loading: false, error: null });
  const generation = useRef(0), request = useRef(null);
  const lastFinished = useRef(null), scheduleNext = useRef(null);
  const refresh = useCallback(async (force = true) => {
    if (!enabled || !header.project_number || !header.date) return null;
    if (request.current?.key === key) return request.current.promise;
    if (force) dateCache.clear();
    const version = ++generation.current;
    setState((old) => ({ ...old, loading: true, error: null }));
    const controller = new AbortController();
    const promise = cache.api.get("/entry/context", { params: { type: cache.type, project_number: header.project_number,
      task_number: header.task_number || "", crew_id: header.crew_id || "", date: header.date,
      ...(header.plan_id ? { plan_id: header.plan_id } : {}), ...(force ? { refresh: true } : {}) }, signal: controller.signal })
      .then(({ data }) => {
        if (version !== generation.current) return null;
        const at = Date.now();
        const next = { data, cache, key, project: header.project_number, at, loading: false, error: null };
        lastFinished.current = { key, at };
        if (reuseDate) {
          dateCache.delete(key);
          dateCache.set(key, next);
          if (dateCache.size > 32) dateCache.delete(dateCache.keys().next().value);
        }
        setState(next);
        return data;
      }).catch((error) => {
        if (version === generation.current) {
          lastFinished.current = null;
          dateCache.clear();
          setState({ data: empty, cache, key, loading: false, error: errMsg(error) });
        }
        return null;
      }).finally(() => {
        if (request.current?.version === version) request.current = null;
        if (version === generation.current) {
          scheduleNext.current?.();
        }
      });
    request.current = { key, promise, controller, version };
    return promise;
  }, [cache, key, enabled, header.project_number, header.task_number, header.crew_id, header.date, header.plan_id, dateCache, reuseDate]);

  useEffect(() => {
    if (!enabled) return undefined;
    let stopped = false, timer;
    const schedule = () => {
      clearTimeout(timer);
      if (!stopped) timer = setTimeout(refresh, POLL_MS);
    };
    scheduleNext.current = schedule;
    const previous = dateCache.get(key);
    if (previous && Date.now() - previous.at < FOCUS_COOLDOWN_MS) {
      lastFinished.current = { key, at: previous.at };
      setState(previous);
      timer = setTimeout(refresh, Math.max(0, POLL_MS - (Date.now() - previous.at)));
    } else if (header.project_number && header.date) refresh(false);
    const focused = () => {
      if (document.visibilityState !== "hidden" && (lastFinished.current?.key !== key
        || Date.now() - lastFinished.current.at >= FOCUS_COOLDOWN_MS)) refresh(false);
    };
    window.addEventListener("focus", focused);
    document.addEventListener("visibilitychange", focused);
    return () => {
      stopped = true; clearTimeout(timer); window.removeEventListener("focus", focused);
      document.removeEventListener("visibilitychange", focused);
      if (scheduleNext.current === schedule) scheduleNext.current = null;
      generation.current += 1;
      request.current?.controller.abort(); request.current = null;
    };
  }, [refresh, key, enabled, header.project_number, header.date, dateCache]);
  const previous = dateCache.get(key);
  const current = state.cache === cache && state.key === key ? state
    : previous && Date.now() - previous.at < FOCUS_COOLDOWN_MS ? previous : null;
  const previousPickers = state.cache === cache && state.project === header.project_number && !state.error
    ? { task_options: state.data.task_options, crew_options: state.data.crew_options } : {};
  return { ...(current?.data || { ...empty, ...previousPickers }), loading: enabled && !!header.project_number && !!header.date && (!current || (current.loading && !current.at)),
    refreshing: !!(enabled && current?.at && current.loading), scope: header, error: current?.error || null,
    refresh, key, available: !!(enabled && current?.data.ready && !current.error) };
}

export function useEntryProjects(takeProjectStartup, enabled = true) {
  const api = useApi();
  const [state, setState] = useState({ projects: [], loading: true, error: null });
  const trigger = useRef(null);
  useEffect(() => {
    if (!enabled) {
      trigger.current = null;
      setState({ projects: [], loading: true, error: null });
      return undefined;
    }
    let active = true, timer, running = false;
    let lastFinished = null;
    const controller = new AbortController();
    let startup = takeProjectStartup?.();
    const startupLease = startup;
    const canRefresh = () => document.visibilityState !== "hidden"
      && /^\/(my-work|labor|equipment|material)\/?$/.test(window.location.pathname);
    const schedule = () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        if (canRefresh()) load();
        else schedule();
      }, !canRefresh() || lastFinished === null ? POLL_MS : Math.max(0, POLL_MS - (Date.now() - lastFinished)));
    };
    const load = async () => {
      if (running || !active) return;
      running = true; clearTimeout(timer);
      try {
        const first = startup;
        startup = null;
        let response = await (first?.promise || api.get("/entry/projects", { signal: controller.signal }));
        let finishedAt = first?.completedAt?.() ?? Date.now();
        // A slow account/bootstrap must not extend the existing refresh window.
        // If its prefetched read has aged out, obtain a fresh list before use.
        if (active && first && Date.now() - finishedAt >= POLL_MS) {
          first.complete?.();
          response = await api.get("/entry/projects", { signal: controller.signal });
          finishedAt = Date.now();
        }
        const { data } = response;
        if (active) {
          first?.complete?.();
          lastFinished = finishedAt;
          setState({ ...data, loading: false, error: null });
        }
      } catch (error) {
        if (active) {
          startupLease?.complete?.();
          lastFinished = null;
          setState((old) => ({ ...old, loading: false, error: errMsg(error) }));
        }
      } finally { running = false; schedule(); }
    };
    trigger.current = load;
    const focus = () => {
      if (canRefresh() && (lastFinished === null
        || Date.now() - lastFinished >= FOCUS_COOLDOWN_MS)) load();
    };
    window.addEventListener("focus", focus);
    document.addEventListener("visibilitychange", focus);
    load();
    return () => {
      active = false; clearTimeout(timer); controller.abort();
      if (startupLease?.release) startupLease.release();
      else startupLease?.controller.abort();
      window.removeEventListener("focus", focus);
      document.removeEventListener("visibilitychange", focus);
    };
  }, [api, takeProjectStartup, enabled]);
  const refresh = useCallback(() => trigger.current?.(), []);
  return { ...state, refresh };
}
