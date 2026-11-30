import type { ReactNode } from "react";

/** Source and translation side by side, each with its language tag. */
export function Bilingual(props: { srcLabel: string; tgtLabel: string; src: ReactNode; tgt: ReactNode }) {
  return (
    <div className="bilingual">
      <div>
        <div className="lang-tag">Source · {props.srcLabel}</div>
        <div className="diff">{props.src}</div>
      </div>
      <div>
        <div className="lang-tag">Translation · {props.tgtLabel}</div>
        <div className="diff">{props.tgt}</div>
      </div>
    </div>
  );
}
