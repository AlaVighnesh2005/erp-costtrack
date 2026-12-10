export const MANUAL_CREW = "__manual__";
export const ENTRY_PERIODS = [
  { value: "day", label: "Day" },
  { value: "week", label: "Week" },
  { value: "custom", label: "Custom dates" },
];

export function crewSelected(header) {
  return header.crew_id === null || Boolean(header.crew_id);
}

export function workScopeReady(header = {}) {
  return Boolean(header.project_number && header.task_number && crewSelected(header));
}

export function selectionLink(path, selection, extra = {}) {
  const query = new URLSearchParams({ ...extra });
  for (const field of ["project_number", "task_number", "date", "period", "start_date", "end_date"]) {
    if (selection[field]) query.set(field, selection[field]);
  }
  if (crewSelected(selection)) query.set("crew_id", selection.crew_id || MANUAL_CREW);
  for (const day of selection.included || []) query.append("work_date", day);
  return query.size ? `${path}?${query}` : path;
}

export function linkedSelection(search) {
  const query = new URLSearchParams(search);
  if (!query.get("project_number")) return null;
  const crew = query.get("crew_id");
  const dates = query.getAll("work_date");
  return {
    project_number: query.get("project_number"), task_number: query.get("task_number") || "",
    crew_id: query.has("crew_id") ? (crew && crew !== MANUAL_CREW ? crew : null) : "",
    date: query.get("date") || undefined, plan_id: query.get("plan_id") || undefined,
    period: ENTRY_PERIODS.some(({ value }) => value === query.get("period")) ? query.get("period") : "day",
    start_date: query.get("start_date") || undefined, end_date: query.get("end_date") || undefined,
    ...(dates.length ? { included: dates } : {}),
  };
}
