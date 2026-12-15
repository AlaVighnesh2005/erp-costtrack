import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Field } from "@/components/common";
import TxDetail from "@/components/TxDetail";
import OracleReference, { CopyReference } from "@/components/OracleReference";
import CostStatusBadge from "@/components/CostStatusBadge";
import { usd } from "@/lib/api";

export default function TransactionDetailSheet({ entry, onClose, showCosts, itemNumber }) {
  return (
    <Sheet open={!!entry} onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" className="w-full overflow-y-auto border-border bg-background sm:max-w-3xl">
        <SheetHeader>
          <SheetTitle className="font-display">Transaction detail</SheetTitle>
          <SheetDescription>{itemNumber ? `Full entry with ${itemNumber} highlighted.` : "Entry lines and approval history."}</SheetDescription>
        </SheetHeader>
        {entry && (
          <div className="mt-4 space-y-6">
            <TxDetail tx={entry} showCosts={showCosts} itemNumber={itemNumber} />
            {showCosts && <div>
              <div className="cb-eyebrow mb-2">ERP cost lines</div>
              {entry.cost_transactions.length === 0 ? <p className="text-sm text-muted-foreground">Created once the entry is fully approved.</p> :
                entry.cost_transactions.map((cost) => (
                  <div key={cost.id} className="space-y-2 border-t border-border py-3 text-sm">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="num text-xs">{cost.ref} · {cost.kind.replace(/_/g, " ")}</span>
                      <span className="num">{usd(cost.amount)}</span>
                      <CostStatusBadge status={cost.oracle_status || cost.status} oracleDetails={cost.response} />
                    </div>
                    <Field label="Oracle Unprocessed Transaction Reference">
                      <OracleReference cost={cost} testid={`report-oracle-reference-${cost.ref}`} />
                    </Field>
                    {cost.oracle_final_reference && <Field label="Final Oracle Project Cost">
                      <CopyReference value={cost.oracle_final_reference} label="Oracle project cost reference" />
                    </Field>}
                    {cost.oracle_check_error && <p className="text-xs text-warning">{cost.oracle_check_error}</p>}
                  </div>
                ))}
            </div>}
            <div>
              <div className="cb-eyebrow mb-2">Audit trail</div>
              {entry.audit.map((event) => <div key={event.id} className="text-xs text-muted-foreground">
                {new Date(event.at).toLocaleString()} - {event.by}: {event.action}
              </div>)}
            </div>
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}
