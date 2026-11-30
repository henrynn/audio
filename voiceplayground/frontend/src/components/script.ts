// Mirrors backend app/metrics/normalize.py _CHAR_SCRIPT_RANGES (tokens rendered without spaces).
const RANGES: [number, number][] = [
  [0x3040, 0x30ff], [0x3400, 0x4dbf], [0x4e00, 0x9fff], [0xf900, 0xfaff], [0x20000, 0x2fa1f],
  [0xac00, 0xd7af], [0x1100, 0x11ff], [0x0e00, 0x0e7f], [0x0e80, 0x0eff], [0x1000, 0x109f], [0x1780, 0x17ff],
];

export function isCharScript(tok: string): boolean {
  if (!tok) return false;
  const cp = tok.codePointAt(0)!;
  return [...tok].length === 1 && RANGES.some(([lo, hi]) => cp >= lo && cp <= hi);
}
