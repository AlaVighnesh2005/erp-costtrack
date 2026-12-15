import { StatusBadge } from "@/components/common";
import EntryActivity from "@/components/EntryActivity";
import ValidationPanel from "@/components/ValidationPanel";
import { num, usd } from "@/lib/api";

const Lines = ({ tx, showCosts, itemNumber }) => (
  <div className="cb-card overflow-x-auto">
    <table className="w-full">
      <thead><tr>
        {tx.type === "material" ? (
          <><th className="cb-th">Item</th><th className="cb-th text-right">Issued</th><th className="cb-th text-right">Wasted</th>
            <th className="cb-th text-right">Returned</th><th className="cb-th">Reason</th></>
        ) : (
          <><th className="cb-th">Resource</th><th className="cb-th">Hour type</th><th className="cb-th text-right">Planned</th>
            <th className="cb-th text-right">Actual</th><th className="cb-th">Reason / status</th></>
        )}
        {showCosts && <th className="cb-th text-right">Cost</th>}
      </tr></thead>
      <tbody>
        {tx.lines.map((l, i) => (
          <tr key={i} className={itemNumber && l.item_number === itemNumber ? "cb-row bg-accent" : "cb-row"}>
            {tx.type === "material" ? (
              <><td className="cb-td">{l.item_name} <span className="num text-xs text-muted-foreground">{l.item_number}</span>
                {itemNumber && l.item_number === itemNumber && <span className="block text-xs font-semibold">Budget item</span>}</td>
                <td className="cb-td num text-right">{num(l.qty_issued)} {l.uom}</td><td className="cb-td num text-right">{num(l.qty_wasted)}</td>
                <td className="cb-td num text-right">{num(l.qty_returned)}</td><td className="cb-td text-xs">{l.reason_code || "-"}</td></>
            ) : (
              <><td className="cb-td">{l.resource_name} <span className="num text-xs text-muted-foreground">{l.resource_number}</span></td>
                <td className="cb-td">{l.hour_type}</td><td className="cb-td num text-right">{l.planned_hours ?? "-"}</td>
                <td className="cb-td num text-right">{l.present === false ? "absent" : num(l.hours)}</td>
                <td className="cb-td text-xs">{l.reason_code || (l.tolerance_status && <StatusBadge status={l.tolerance_status} />)}</td></>
            )}
            {showCosts && <td className="cb-td num text-right">{usd(l.cost)}</td>}
          </tr>
        ))}
      </tbody>
    </table>
  </div>
);

export default function TxDetail({ tx, showCosts = tx.totals?.cost != null, itemNumber }) {
  return (
    <div className="space-y-5" data-testid="tx-detail">
      <div className="flex flex-wrap items-center gap-3">
        <span className="num text-sm">{tx.ref}</span><StatusBadge status={tx.status} />
        <span className="text-sm text-muted-foreground">{tx.project_number} / {tx.task_number} · Work date {tx.date}</span>
        {tx.mode === "plan" && <span className="text-xs text-warning">From plan</span>}
      </div>
      <Lines tx={tx} showCosts={showCosts} itemNumber={itemNumber} />
      <ValidationPanel tx={tx} />
      <EntryActivity entry={tx} />
    </div>
  );
}
