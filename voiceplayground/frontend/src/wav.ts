/** Decode any browser-supported audio file and re-encode it as 16 kHz mono PCM16 WAV.
    The backend's realtime pacer reads WAV only (no ffmpeg dependency). */
export type WavProgress = { stage: "reading" | "decoding" | "resampling" | "encoding"; percent?: number };

export async function toWav16kMono(file: File, onProgress?: (progress: WavProgress) => void): Promise<File> {
  onProgress?.({ stage: "reading" });
  const buf = await file.arrayBuffer();
  onProgress?.({ stage: "decoding" });
  const decoder = new AudioContext();
  let decoded: AudioBuffer;
  try {
    decoded = await decoder.decodeAudioData(buf);
  } finally {
    await decoder.close();
  }
  onProgress?.({ stage: "resampling" });
  const rate = 16000;
  const frames = Math.ceil(decoded.duration * rate);
  const ctx = new OfflineAudioContext(1, frames, rate); // downmix + resample
  const src = ctx.createBufferSource();
  src.buffer = decoded;
  src.connect(ctx.destination);
  src.start();
  const rendered = await ctx.startRendering();
  const pcm = rendered.getChannelData(0);

  onProgress?.({ stage: "encoding", percent: 0 });
  await new Promise<void>((resolve) => setTimeout(resolve, 0));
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
  const chunkSize = 262144;
  for (let start = 0; start < pcm.length; start += chunkSize) {
    const end = Math.min(start + chunkSize, pcm.length);
    for (let i = start; i < end; i++) {
      const v = Math.max(-1, Math.min(1, pcm[i]));
      out.setInt16(44 + i * 2, v < 0 ? v * 0x8000 : v * 0x7fff, true);
    }
    onProgress?.({ stage: "encoding", percent: Math.floor(end / pcm.length * 100) });
    if (end < pcm.length) await new Promise<void>((resolve) => setTimeout(resolve, 0));
  }
  const base = file.name.replace(/\.[^.]+$/, "");
  return new File([out.buffer], `${base}.16k.wav`, { type: "audio/wav" });
}
