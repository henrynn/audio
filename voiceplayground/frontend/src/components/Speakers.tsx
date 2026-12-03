import { pct } from "../format";
import type { EngineRun, Run } from "../types";

/* Speaker diarization: metrics columns + a speaker-labelled transcript. */

export const hasDiarization = (run: Run) => run.engines.some((e) => e.metrics?.diarization);
const hasGroundTruth = (run: Run) => run.engines.some((e) => e.metrics?.diarization?.speakers_reference != null);

export function DiarHeads({ run }: { run: Run }) {
  if (!hasDiarization(run)) return null;
  const withRef = hasGroundTruth(run);
  return (
    <>
      <th title="Distinct speaker labels the engine returned (/ speakers in the sample's ground truth)">Speakers</th>
      {withRef && (
        <th title="Share of speech attributed to the wrong speaker, after the best one-to-one label mapping (the confusion term of DER). Lower is better">
          Spk confusion
        </th>
      )}
      {withRef && <th title="Ground-truth turns whose dominant label maps to the right speaker">Turns OK</th>}
    </>
  );
}

export function DiarCells({ run, engine }: { run: Run; engine: EngineRun }) {
  if (!hasDiarization(run)) return null;
  const withRef = hasGroundTruth(run);
  const d = engine.metrics?.diarization;
  return (
    <>
      <td>{d ? (d.speakers_reference != null ? `${d.speakers_detected} / ${d.speakers_reference}` : d.speakers_detected) : "–"}</td>
      {withRef && <td>{d?.speaker_confusion != null ? pct(d.speaker_confusion) : "–"}</td>}
      {withRef && <td>{d?.turns_total ? `${d.turns_correct} / ${d.turns_total}` : "–"}</td>}
    </>
  );
}

interface Line { speaker: string; text: string; start: number | null }

const CJK_END = /[㐀-鿿　-〿＀-￯]$/;

function lines(engine: EngineRun): Line[] {
  const att = engine.attempts.find((a) => a.status === "done") ?? engine.attempts[0];
  const raw: Line[] = att?.result?.segments
    ? att.result.segments.filter((s) => s.speaker).map((s) => ({ speaker: s.speaker as string, text: s.text, start: s.start_ms }))
    : (att?.rt?.events ?? [])
        .filter((e) => e.kind === "final" && e.speaker && e.text.trim())
        .map((e) => ({ speaker: e.speaker as string, text: e.text, start: e.seg_start_ms }));
  const out: Line[] = [];
  for (const l of raw) {
    const last = out[out.length - 1];
    if (last && last.speaker === l.speaker) last.text += (CJK_END.test(last.text) ? "" : " ") + l.text;
    else out.push({ ...l });
  }
  return out;
}

const clock = (v: number | null) =>
  v == null ? "" : `${Math.floor(v / 60000)}:${String(Math.floor((v % 60000) / 1000)).padStart(2, "0")}`;

/** Transcript grouped into speaker turns; label colors follow the order speakers first appear. */
export function SpeakerTranscript({ engine }: { engine: EngineRun }) {
  const ls = lines(engine);
  if (!ls.length) return null;
  const order: string[] = [];
  for (const l of ls) if (!order.includes(l.speaker)) order.push(l.speaker);
  const refOf: Record<string, string> = {};
  for (const [r, h] of Object.entries(engine.metrics?.diarization?.mapping ?? {})) refOf[h] = r;
  return (
    <div className="speaker-lines">
      {ls.map((l, i) => (
        <div key={i}>
          <span className="small muted mono">{clock(l.start)}</span>{" "}
          <span className={`spk spk-${order.indexOf(l.speaker) % 6}`}
            title={refOf[l.speaker] ? `matched to ground-truth speaker ${refOf[l.speaker]}` : undefined}>
            {l.speaker}
          </span>
          {l.text}
        </div>
      ))}
    </div>
  );
}
