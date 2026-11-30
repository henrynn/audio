import type { Op } from "../types";
import { isCharScript } from "./script";

/** Renders the alignment from the hypothesis' point of view:
    correct = plain, substitution = hyp with struck ref, deletion = struck ref, insertion = highlighted hyp. */
export function DiffView({ ops }: { ops: Op[] }) {
  const parts = ops.map(([op, ref, hyp], i) => {
    const tok = (op === "D" ? ref : hyp) ?? "";
    const prev = i > 0 ? (ops[i - 1][0] === "D" ? ops[i - 1][1] : ops[i - 1][2]) ?? "" : "";
    const space = i > 0 && !(isCharScript(tok) && isCharScript(prev)) ? " " : "";
    if (op === "C") return <span key={i}>{space}{tok}</span>;
    if (op === "S")
      return (
        <span key={i}>{space}<span className="S" title={`substitution: ${ref} → ${hyp}`}>{hyp}<span className="ref">{ref}</span></span></span>
      );
    if (op === "D")
      return <span key={i}>{space}<span className="D" title={`deletion: ${ref}`}>{ref}</span></span>;
    return <span key={i}>{space}<span className="I" title={`insertion: ${hyp}`}>{hyp}</span></span>;
  });
  return <div className="diff">{parts}</div>;
}

export function DiffLegend() {
  return (
    <div className="diff-legend">
      <span className="S" style={{ background: "var(--diff-sub-bg)" }}>substitution (hyp + <s>ref</s>)</span>
      <span style={{ background: "var(--diff-del-bg)", textDecoration: "line-through" }}>deletion</span>
      <span style={{ background: "var(--diff-ins-bg)" }}>insertion</span>
      <span className="muted">Comparison is on normalized text.</span>
    </div>
  );
}
