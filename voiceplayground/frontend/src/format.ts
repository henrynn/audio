export const pct = (v: number | null | undefined, digits = 1) =>
  v == null ? "–" : `${(v * 100).toFixed(digits)}%`;

export const ms = (v: number | null | undefined) => {
  if (v == null) return "–";
  if (v >= 10000) return `${(v / 1000).toFixed(1)} s`;
  if (v >= 1000) return `${(v / 1000).toFixed(2)} s`;
  return `${Math.round(v)} ms`;
};

export const num = (v: number | null | undefined, digits = 3) => (v == null ? "–" : v.toFixed(digits));

export const bytes = (v: number) =>
  v > 1e6 ? `${(v / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(v / 1e3))} KB`;

export const when = (t: number) => new Date(t * 1000).toLocaleString();
