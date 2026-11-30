import type { Normalization, Status } from "../types";

const STATUS_TEXT: Record<Status, string> = {
  pending: "Pending",
  running: "Running",
  done: "Done",
  error: "Failed",
};

/** Status always ships as dot + text, never color alone. */
export function StatusIcon({ status, text }: { status: Status; text?: string }) {
  return (
    <span className={`status-icon status-${status}`}>
      <span className="dot" aria-hidden />
      {text ?? STATUS_TEXT[status]}
    </span>
  );
}

export function NormalizationForm(props: { value: Normalization; onChange: (n: Normalization) => void }) {
  const v = props.value;
  const set = (patch: Partial<Normalization>) => props.onChange({ ...v, ...patch });
  return (
    <div className="stack">
      <div className="row">
        <label className="check"><input type="checkbox" checked={v.lowercase} onChange={(e) => set({ lowercase: e.target.checked })} />Lowercase</label>
        <label className="check"><input type="checkbox" checked={v.remove_punctuation} onChange={(e) => set({ remove_punctuation: e.target.checked })} />Remove punctuation</label>
        <label className="check"><input type="checkbox" checked={v.nfkc} onChange={(e) => set({ nfkc: e.target.checked })} />Full/half width (NFKC)</label>
        <label className="check" title="um/uh/嗯/呃… — use when comparing clean vs verbatim outputs">
          <input type="checkbox" checked={v.remove_fillers} onChange={(e) => set({ remove_fillers: e.target.checked })} />Ignore filler words
        </label>
      </div>
      <div className="row">
        <span className="small muted">Tokenizer</span>
        <div className="seg">
          {(["auto", "word", "char"] as const).map((t) => (
            <button key={t} className={v.tokenizer === t ? "on" : ""} onClick={() => set({ tokenizer: t })}>
              {t === "auto" ? "Auto (WER/CER/MER)" : t === "word" ? "Word (WER)" : "Char (CER)"}
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}
