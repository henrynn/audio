/* Catch-up playback: speed up translated speech while the listener is behind, without changing pitch.

   Policy (mirrored in backend app/metrics/translation_score.py, catchup_rate):
     backlog < 0.5 s  -> 1.0x
     otherwise        -> 1 + 0.1 x backlog_seconds, capped at maxRate (default 1.25x)
   Time-stretch: WSOLA (waveform-similarity overlap-add), 30 ms Hann frames, 50% overlap, +-10 ms search. */

export const CATCHUP_MIN_BACKLOG_S = 0.5;
export const CATCHUP_GAIN = 0.1;
export const CATCHUP_MAX_RATE = 1.25;

export function catchupRate(backlogS: number, maxRate = CATCHUP_MAX_RATE): number {
  if (backlogS < CATCHUP_MIN_BACKLOG_S) return 1;
  return Math.min(maxRate, 1 + CATCHUP_GAIN * backlogS);
}

/** Returns x played `rate` times faster with the same pitch (output length = len / rate). */
export function timeStretch(x: Float32Array, rate: number, sampleRate = 16000): Float32Array {
  if (rate <= 1.001) return x;
  const N = Math.round(0.03 * sampleRate); // frame
  const Hs = Math.floor(N / 2); // synthesis hop (50% overlap; Hann windows sum to 1)
  const Ha = Math.round(Hs * rate); // analysis hop
  const tol = Math.round(0.01 * sampleRate);
  if (x.length < N + 2 * tol + Ha) return x;
  const outLen = Math.floor(x.length / rate);
  const out = new Float32Array(outLen + N);
  const win = new Float32Array(N);
  for (let i = 0; i < N; i++) win[i] = 0.5 - 0.5 * Math.cos((2 * Math.PI * i) / N);
  let prev = 0;
  for (let k = 0; ; k++) {
    const ideal = k * Ha;
    const o = k * Hs;
    if (ideal + N >= x.length || o >= outLen) break;
    let best = ideal;
    if (k > 0) {
      // the frame that would naturally follow the previous one; pick the candidate most similar to it
      const nat = prev + Hs;
      let bestC = -Infinity;
      for (let d = -tol; d <= tol; d += 2) {
        const p = ideal + d;
        if (p < 0 || p + N > x.length || nat + Hs > x.length) continue;
        let c = 0;
        for (let i = 0; i < Hs; i++) c += x[p + i] * x[nat + i];
        if (c > bestC) { bestC = c; best = p; }
      }
    }
    for (let i = 0; i < N; i++) out[o + i] += x[best + i] * win[i];
    prev = best;
  }
  // first half-frame only got one (rising) window: copy the original there to avoid a fade-in
  for (let i = 0; i < Hs && i < outLen; i++) out[i] = x[i];
  return out.subarray(0, outLen);
}
