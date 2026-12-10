import { useEffect } from "react";

const AREAS = ["labor", "equipment", "material", "planning"];
const storageKey = (user) => "cb:recent-project:" + user;

export function rememberProject(user, number) {
  const area = window.location.pathname.replace(/^\/|\/$/g, "");
  if (!user || !number || !AREAS.includes(area)) return;
  try { localStorage.setItem(storageKey(user), JSON.stringify({ area, number })); }
  catch { /* Browser storage may be disabled. */ }
}

export function useRememberWork(user, area, header, context, visible = true, kind) {
  const { project_number, task_number, crew_id, date, start_date, end_date, period } = header;
  const projectName = context?.project?.name;
  const taskName = context?.selection?.task?.name || context?.tasks?.find((task) => task.number === task_number)?.name;
  const crewName = (context?.crew_options || context?.crews)?.find((crew) => crew.id === crew_id)?.name;
  useEffect(() => {
    if (!user || !visible || !project_number) return undefined;
    const remember = () => {
      try {
        localStorage.setItem(storageKey(user), JSON.stringify({ area, number: project_number, task_number, crew_id,
          date, start_date, end_date, period, kind, project_name: projectName, task_name: taskName,
          crew_name: crewName || (crew_id === null ? "Manual entry" : undefined), last_activity_at: new Date().toISOString() }));
      } catch { /* Browser storage may be disabled. */ }
    };
    remember();
    window.addEventListener("pagehide", remember);
    return () => {
      window.removeEventListener("pagehide", remember);
      remember();
    };
  }, [user, area, project_number, task_number, crew_id, date, start_date, end_date, period, kind, projectName, taskName, crewName, visible]);
}

export function recentProject(user) {
  if (!user) return null;
  try {
    const project = JSON.parse(localStorage.getItem(storageKey(user)));
    return AREAS.includes(project?.area) && typeof project.number === "string" ? project : null;
  } catch {
    return null;
  }
}

