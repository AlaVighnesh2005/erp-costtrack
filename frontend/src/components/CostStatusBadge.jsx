import React, { useState } from 'react';
import {
  FileEdit,
  Clock,
  ShieldAlert,
  CloudUpload,
  CheckCircle2,
  XCircle,
  ChevronDown,
  ChevronUp,
  RotateCcw,
} from 'lucide-react';

/**
 * Normalizes backend/Oracle status strings into canonical UI states.
 */
export function normalizeCostStatus(rawStatus, approvalStep = null, isSpecialApproval = false) {
  const s = String(rawStatus || 'DRAFT').trim().toUpperCase();

  if (s === 'DRAFT') return 'DRAFT';
  if (s === 'APPROVED') return 'APPROVED';
  if (s === 'REJECTED') return 'REJECTED';
  if (['REJECTED_ORACLE', 'ORACLE_REJECTED', 'NEEDS_CORRECTION'].includes(s)) return 'REJECTED_ORACLE';
  if (['UNCONFIRMED', 'UNCONFIRMED_ORACLE', 'UNKNOWN_OUTCOME'].includes(s)) return 'UNCONFIRMED_ORACLE';
  if (['ERROR', 'CHECK_UNAVAILABLE', 'NEEDS_ATTENTION'].includes(s)) return 'NEEDS_ATTENTION';
  if (s === 'QUEUED') return 'QUEUED_ORACLE';
  if (s === 'PROCESSING') return 'PROCESSING_ORACLE';
  if (s === 'RECORDED' || s === 'LOCAL_ONLY') return 'RECORDED';
  if (s === 'POSTED_ORACLE' || s === 'POSTED' || s === 'IMPORTED') return 'POSTED_ORACLE';
  if (['STAGED_ORACLE', 'STAGED', 'SENT', 'PUSHED', 'RECEIVED'].includes(s)) return 'STAGED_ORACLE';

  if (s.includes('SPECIAL') || isSpecialApproval) return 'PENDING_SPECIAL';
  if (s === 'PENDING_STEP_2' || s === 'PENDING_STEP2' || approvalStep === 2) return 'PENDING_STEP_2';
  if (s.startsWith('PENDING') || s === 'SUBMITTED' || approvalStep === 1) return 'PENDING_STEP_1';

  return 'UNKNOWN';
}

const STATUS_CONFIG = {
  DRAFT: {
    label: 'Draft',
    icon: FileEdit,
    tone: 'neutral',
  },
  APPROVED: {
    label: 'Approved in CostBridge',
    icon: CheckCircle2,
    tone: 'approved',
  },
  REJECTED: {
    label: 'Changes requested',
    icon: XCircle,
    tone: 'error',
  },
  PENDING_STEP_1: {
    label: 'Awaiting first approval',
    icon: Clock,
    tone: 'warning',
  },
  PENDING_STEP_2: {
    label: 'Awaiting final approval',
    icon: Clock,
    tone: 'warning',
  },
  PENDING_SPECIAL: {
    label: 'Awaiting additional review',
    icon: ShieldAlert,
    tone: 'info',
  },
  STAGED_ORACLE: {
    label: 'Received by Oracle · awaiting processing',
    icon: CloudUpload,
    tone: 'received',
  },
  POSTED_ORACLE: {
    label: 'Available in Oracle Project Costs',
    icon: CheckCircle2,
    tone: 'success',
  },
  REJECTED_ORACLE: {
    label: 'Oracle needs a correction',
    icon: XCircle,
    tone: 'error',
  },
  QUEUED_ORACLE: {
    label: 'Ready to send to Oracle',
    icon: Clock,
    tone: 'neutral',
  },
  PROCESSING_ORACLE: {
    label: 'Sending to Oracle',
    icon: CloudUpload,
    tone: 'info',
  },
  UNCONFIRMED_ORACLE: {
    label: 'Oracle receipt unconfirmed',
    icon: ShieldAlert,
    tone: 'warning',
  },
  NEEDS_ATTENTION: {
    label: 'Oracle status needs checking',
    icon: ShieldAlert,
    tone: 'warning',
  },
  RECORDED: {
    label: 'Recorded in CostBridge',
    icon: CheckCircle2,
    tone: 'neutral',
  },
  UNKNOWN: {
    label: 'Status unavailable',
    icon: Clock,
    tone: 'neutral',
  },
};

export default function CostStatusBadge({
  status,
  approvalStep = null,
  isSpecialApproval = false,
  oracleErrorCode = null,
  oracleErrorMessage = null,
  oracleInterfaceId = null,
  rejectionReason = null,
  oracleDetails = null,
  onRetryFix = null,
  defaultExpanded = false,
  compact = false,
}) {
  const [expanded, setExpanded] = useState(defaultExpanded);
  const issue = oracleDetails?.parsed_issue || {};
  const uncertain = oracleDetails?.outcome_unknown || ['ORACLE_RESULT_UNKNOWN', 'ORACLE_REFERENCE_CHECK_UNAVAILABLE'].includes(issue.code);
  const state = normalizeCostStatus(status, approvalStep, isSpecialApproval);
  const canonical = uncertain && ['NEEDS_ATTENTION', 'UNKNOWN'].includes(state) ? 'UNCONFIRMED_ORACLE' : state;
  const config = STATUS_CONFIG[canonical] || STATUS_CONFIG.UNKNOWN;
  const Icon = config.icon;
  const isRejected = canonical === 'REJECTED_ORACLE';
  const needsAttention = ['REJECTED_ORACLE', 'UNCONFIRMED_ORACLE', 'NEEDS_ATTENTION'].includes(canonical);
  const code = oracleErrorCode || issue.code;
  const message = oracleErrorMessage || issue.message;

  return (
    <div className="inline-flex min-w-0 flex-col items-start gap-1.5" data-status-tone={config.tone}>
      <div className="inline-flex flex-wrap items-center gap-1.5">
        <span className="cb-badge py-1">
          <Icon className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <span>{config.label}</span>
          {['STAGED_ORACLE', 'POSTED_ORACLE'].includes(canonical) && oracleInterfaceId && (
            <span className="ml-1 rounded bg-card px-1.5 font-mono text-[10px]">
              #{oracleInterfaceId}
            </span>
          )}
        </span>

        {needsAttention && !compact && (
          <button
            type="button"
            onClick={() => setExpanded((prev) => !prev)}
            aria-expanded={expanded}
            className="inline-flex min-h-7 items-center gap-1 rounded-md border border-input bg-card px-2 text-xs font-medium text-link hover:bg-muted"
          >
            <span>View details</span>
            {expanded ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
          </button>
        )}
      </div>

      {canonical === 'REJECTED' && rejectionReason && <p className="max-w-md text-xs text-destructive">{rejectionReason}</p>}
      {needsAttention && expanded && (
        <div role="alert" className="cb-status-details w-full max-w-md rounded-lg border p-3 text-xs shadow-sm">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-current/20 pb-1.5">
            <span className="font-mono font-semibold">
              {code ? `Message code: ${code}` : config.label}
            </span>
            {oracleInterfaceId && (
              <span className="font-mono text-[11px]">
                Oracle reference: {oracleInterfaceId}
              </span>
            )}
          </div>
          <p className="mt-1.5 leading-relaxed">
            {message || (isRejected
              ? 'Oracle reported a problem with this cost. Review its details before correcting it; do not send a second copy.'
              : canonical === 'UNCONFIRMED_ORACLE'
                ? 'Oracle may already have received this cost. Check its original reference in Oracle.'
                : 'The latest Oracle result could not be confirmed. Check the delivery details before retrying.')}
          </p>
          {typeof onRetryFix === 'function' && (
            <button
              type="button"
              onClick={onRetryFix}
              className="mt-2.5 inline-flex items-center gap-1.5 rounded-md border border-input bg-card px-2.5 py-1 text-xs font-medium text-link hover:bg-muted"
            >
              <RotateCcw className="h-3 w-3" />
              Review correction
            </button>
          )}
        </div>
      )}
    </div>
  );
}

