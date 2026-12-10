import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { useApi, clearOracleSession, today } from "@/lib/api";
import { useEntryProjects } from "@/hooks/useEntryContext";

const Ctx = createContext(null);
export const useApp = () => useContext(Ctx);
export const isEntryPath = (path) => /^\/(labor|equipment|material)\/?$/.test(path);
export const isLightWorkspace = (path) => ["/my-work", "/erp"].includes(path.replace(/\/$/, ""));

export const NAV_ROLES = {
  dashboard: ["admin", "master_data_admin", "cost_controller", "project_manager", "store_manager", "foreman"],
  planning: ["admin", "project_manager", "foreman", "store_manager"],
  labor: ["admin", "project_manager", "foreman"],
  equipment: ["admin", "project_manager", "foreman"],
  material: ["admin", "store_manager", "foreman"],
  approvals: ["admin", "project_manager", "cost_controller"],
  rates: ["admin", "master_data_admin", "cost_controller", "project_manager"],
  setup: ["admin"],
  reports: ["admin", "cost_controller", "project_manager", "store_manager", "foreman"],
  erp: ["admin", "cost_controller"],
  users: ["admin"],
  master: ["admin", "master_data_admin", "cost_controller", "project_manager", "store_manager", "foreman"],
};

export function AppProvider({ children }) {
  const api = useApi();
  const [me, setMe] = useState(null);
  const [master, setMaster] = useState(null);
  const [masterComplete, setMasterComplete] = useState(false);
  const [masterError, setMasterError] = useState(null);
  const [error, setError] = useState(null);
  const [accountAttempt, setAccountAttempt] = useState(0);
  const initialEntry = useRef(isEntryPath(window.location.pathname) ? window.location.pathname.split("/")[1] : null);
  const initialWork = useRef(window.location.pathname.replace(/\/$/, "") === "/my-work");
  const [needsProjects, setNeedsProjects] = useState(!!initialEntry.current || initialWork.current);
  const [workDefault, setWorkDefault] = useState(null);
  const ensureEntryProjects = useCallback(() => setNeedsProjects(true), []);
  const masterRequest = useRef(null);
  const projectStartup = useRef(null);

  // The signed-in workspace owns the live project choices across all entry pages.
  const takeProjectStartup = useCallback(() => {
    const pending = projectStartup.current;
    projectStartup.current = null;
    if (!pending || pending.controller.signal.aborted) return null;
    return { ...pending,
      completedAt: () => pending.finishedAt,
      complete: () => { pending.consumed = true; },
      release: () => {
        if (pending.consumed || pending.controller.signal.aborted || projectStartup.current) return;
        // Strict Mode replays the entry effect synchronously. Let its replacement
        // claim the same live request before cancelling a genuine abandoned read.
        projectStartup.current = pending;
        Promise.resolve().then(() => {
          if (projectStartup.current === pending) {
            projectStartup.current = null;
            pending.controller.abort();
          }
        });
      },
    };
  }, []);

  const reloadMaster = useCallback(async () => {
    if (masterRequest.current) return masterRequest.current;
    setMasterError(null);
    const pending = Promise.resolve().then(() => api.get("/master")).then(({ data }) => {
      setMaster(data); setMasterComplete(true);
    }).catch((err) => {
      setMasterError(err);
    }).finally(() => { if (masterRequest.current === pending) masterRequest.current = null; });
    masterRequest.current = pending;
    return pending;
  }, [api]);

  const mergeTasks = useCallback((projectNumber, tasks) => {
    setMaster((current) => current ? { ...current, tasks: [
      ...(current.tasks || []).filter((task) => task.project_number !== projectNumber), ...tasks,
    ] } : current);
  }, []);

  const mergeOracleWorker = useCallback((worker, assignment) => {
    setMaster((current) => {
      if (!current) return current;
      const employees = current.employees || [];
      const existing = employees.find((row) => row.number === worker.number);
      return { ...current, employees: [...employees.filter((row) => row.number !== worker.number), { ...existing, ...worker }],
        project_team_members: assignment ? [...(current.project_team_members || []).filter((row) =>
          row.project_number !== assignment.project_number || String(row.team_member_id) !== assignment.team_member_id), assignment]
          : current.project_team_members };
    });
  }, []);

  const mergeWorkHeader = useCallback(({ project, tasks }) => {
    setMaster((current) => current?.projects ? { ...current,
      projects: [...current.projects.filter((row) => row.number !== project.number), project],
      tasks: [...(current.tasks || []).filter((row) => row.project_number !== project.number), ...tasks],
    } : current);
  }, []);

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    setError(null);
    const cancelProjects = () => {
      controller.abort();
      if (projectStartup.current?.controller === controller) projectStartup.current = null;
    };
    (async () => {
      try {
        const startup = api.get("/bootstrap", { params: { entry_only: !!initialEntry.current,
          workspace: isLightWorkspace(window.location.pathname), work_date: today(),
          ...(initialEntry.current ? { entry_type: initialEntry.current } : {}) } });
        if ((initialEntry.current || initialWork.current) && accountAttempt === 0) {
          const promise = api.get("/entry/projects", { signal: controller.signal });
          const pending = { promise, controller, finishedAt: null };
          // The form consumes failures too; do not let an early rejection become
          // unhandled while bootstrap is still pending.
          promise.then(() => { pending.finishedAt = Date.now(); }, () => { pending.finishedAt = Date.now(); });
          projectStartup.current = pending;
        }
        const { data } = await startup;
        if (!active) return;
        if (data.me.role === "pending" || (initialEntry.current && !NAV_ROLES[initialEntry.current]?.includes(data.me.role))) {
          cancelProjects();
          setNeedsProjects(false);
        }
        setMe(data.me);
        setMaster(data.master);
        setMasterComplete(data.master_complete);
        setWorkDefault(data.work_default || null);
      } catch (e) {
        cancelProjects();
        if (!active) return;
        if (e?.response?.status === 401) {
          clearOracleSession();
          if (!window.location.pathname.startsWith("/sign-in")) {
            window.location.replace("/sign-in");
            return;
          }
        }
        setError(e);
      }
    })();
    return () => { active = false; cancelProjects(); };
  }, [api, accountAttempt]);

  const can = (key) => !!me && NAV_ROLES[key]?.includes(me.role);
  const taskName = (p, t) => master?.tasks?.find((x) => x.project_number === p && x.number === t)?.name || t;
  const entryProjects = useEntryProjects(takeProjectStartup, !!me && me.role !== "pending" && needsProjects);

  return <Ctx.Provider value={{ me, master, masterComplete, masterError, reloadMaster, mergeTasks, mergeOracleWorker, mergeWorkHeader,
    entryProjects, ensureEntryProjects, workDefault, setWorkDefault, can, error, taskName, reloadAccount: () => {
      setMe(null);
      setAccountAttempt((attempt) => attempt + 1);
    } }}>{children}</Ctx.Provider>;
}
