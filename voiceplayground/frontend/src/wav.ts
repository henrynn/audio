/** Decode any browser-supported audio file and re-encode it as 16 kHz mono PCM16 WAV.
    The backend's realtime pacer reads WAV only (no ffmpeg dependency). */
export async function toWav16kMono(file: File): Promise<File> {
  const buf = await file.arrayBuffer();
  const decoded = await new AudioContext().decodeAudioData(buf);
  const rate = 16000;
  const frames = Math.ceil(decoded.duration * rate);
  const ctx = new OfflineAudioContext(1, frames, rate); // downmix + resample
  const src = ctx.createBufferSource();
  src.buffer = decoded;
  src.connect(ctx.destination);
  src.start();
  const rendered = await ctx.startRendering();
  const pcm = rendered.getChannelData(0);

  const out = new DataView(new ArrayBuffer(44 + pcm.length * 2));
  const str = (o: number, s: string) => [...s].forEach((c, i) => out.setUint8(o + i, c.charCodeAt(0)));
  str(0, "RIFF");
  out.setUint32(4, 36 + pcm.length * 2, true);
  str(8, "WAVE");
  str(12, "fmt ");
  out.setUint32(16, 16, true);
  out.setUint16(20, 1, true); // PCM
  out.setUint16(22, 1, true); // mono
  out.setUint32(24, rate, true);
  out.setUint32(28, rate * 2, true);
  out.setUint16(32, 2, true);
  out.setUint16(34, 16, true);
  str(36, "data");
  out.setUint32(40, pcm.length * 2, true);
  for (let i = 0; i < pcm.length; i++) {
    const v = Math.max(-1, Math.min(1, pcm[i]));
    out.setInt16(44 + i * 2, v < 0 ? v * 0x8000 : v * 0x7fff, true);
  }
  const base = file.name.replace(/\.[^.]+$/, "");
  return new File([out.buffer], `${base}.16k.wav`, { type: "audio/wav" });
}
