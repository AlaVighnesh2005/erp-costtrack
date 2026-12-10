import { Copy } from "lucide-react";
import { toast } from "sonner";

export function oracleReference(cost) {
  // Prefer the API's string field so an Oracle ID never loses integer precision.
  const reference = cost?.oracle_unprocessed_reference ?? cost?.response?.body?.UnprocessedTransactionReferenceId;
  return reference === undefined || reference === null || reference === "" ? null : String(reference);
}

export function CopyReference({ value, label = "reference", testid }) {
  if (!value) return null;
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(String(value));
      toast.success(`${label} copied`);
    } catch {
      toast.error("Couldn't copy automatically. Select and copy the reference.");
    }
  };
  return (
    <span className="inline-flex max-w-full items-center gap-1.5">
      <span className="num select-all break-all text-xs" data-testid={testid}>{value}</span>
      <button type="button" onClick={copy} className="shrink-0 rounded p-1 text-muted-foreground hover:bg-accent hover:text-warning focus-visible:outline focus-visible:outline-2 focus-visible:outline-amber-400"
        aria-label={`Copy ${label} ${value}`} title={`Copy ${label}`}><Copy className="h-3.5 w-3.5" aria-hidden="true" /></button>
    </span>
  );
}

export default function OracleReference({ cost, testid }) {
  const reference = oracleReference(cost);
  if (reference) return <CopyReference value={reference} label="Oracle reference" testid={testid} />;
  const pending = ["queued", "processing"].includes(cost?.status);
  return <span className="text-xs text-muted-foreground" data-testid={testid}>
    {pending ? "Awaiting Oracle" : cost?.kind === "return_to_store" || cost?.status === "sample" ? "—" : "Not returned"}
  </span>;
}
