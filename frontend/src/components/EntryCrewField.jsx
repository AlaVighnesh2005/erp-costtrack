import { Field, Sel } from "@/components/common";
import { MANUAL_CREW } from "@/lib/workSelection";

export default function EntryCrewField({ context, header, onChange, disabled, testid }) {
  return <Field label="Crew / Team">
    <Sel aria-label="Crew / Team" data-testid={testid} placeholder="Select crew or manual entry"
      options={[
        { value: MANUAL_CREW, label: "Manual entry" },
        ...(context.crew_options || context.crews || []).map((crew) => ({ value: crew.id, label: crew.name })),
      ]}
      value={header.crew_id === null ? MANUAL_CREW : header.crew_id || ""}
      disabled={disabled || !header.task_number || (context.loading && !context.crew_options && !header.crew_id)}
      onChange={(event) => onChange(event.target.value === MANUAL_CREW ? null : event.target.value)} />
  </Field>;
}
