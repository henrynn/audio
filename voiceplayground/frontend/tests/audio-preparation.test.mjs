import assert from "node:assert/strict";
import { test } from "node:test";
import { api } from "../src/api.ts";
import { toWav16kMono } from "../src/wav.ts";

function replaceGlobal(t, name, value) {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, name);
  Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  t.after(() => {
    if (descriptor) Object.defineProperty(globalThis, name, descriptor);
    else delete globalThis[name];
  });
}

function mockUpload(t) {
  const requests = [];
  replaceGlobal(t, "XMLHttpRequest", class {
    upload = {};
    status = 200;
    statusText = "OK";
    responseURL = "http://localhost/api/audio";
    responseText = "";
    open(method, url) { this.method = method; this.url = url; }
    send(body) { this.body = body; requests.push(this); }
  });
  return requests;
}

test("upload reports actual bytes, unknown totals and server processing before resolving", async (t) => {
  const requests = mockUpload(t);
  const updates = [];
  const file = new File(["audio"], "clip.wav");
  const pending = api.upload(file, (update) => updates.push(update));
  const xhr = requests[0];
  assert.equal(xhr.method, "POST");
  assert.equal(xhr.url, "/api/audio");
  assert.equal(xhr.body.get("file").name, "clip.wav");
  xhr.upload.onprogress({ loaded: 250, total: 1000, lengthComputable: true });
  xhr.upload.onprogress({ loaded: 500, total: 0, lengthComputable: false });
  xhr.upload.onload();
  assert.deepEqual(updates, [
    { stage: "uploading", loaded: 250, total: 1000 },
    { stage: "uploading", loaded: 500, total: null },
    { stage: "processing" },
  ]);
  const info = { id: "clip", name: "clip.wav", size: 5, duration_ms: 1000 };
  xhr.responseText = JSON.stringify(info);
  xhr.onload();
  assert.deepEqual(await pending, info);
});

test("upload surfaces server, network, abort and empty-response errors", async (t) => {
  for (const failure of ["server", "network", "abort", "empty"]) {
    await t.test(failure, async (t) => {
      const requests = mockUpload(t);
      const pending = api.upload(new File(["audio"], "clip.wav"), () => {});
      const expected = failure === "server" ? /Unsupported audio/
        : failure === "network" ? /Check your connection/
        : failure === "abort" ? /Upload canceled/ : /JSON/;
      const rejected = assert.rejects(pending, expected);
      const xhr = requests[0];
      if (failure === "server") {
        xhr.status = 400;
        xhr.responseText = '{"detail":"Unsupported audio"}';
        xhr.onload();
      } else if (failure === "network") xhr.onerror();
      else if (failure === "abort") xhr.onabort();
      else { xhr.status = 204; xhr.onload(); }
      await rejected;
    });
  }
});

test("upload preserves expired-session login redirection", async (t) => {
  const requests = mockUpload(t);
  const location = { pathname: "/", hash: "#/realtime", href: "" };
  replaceGlobal(t, "location", location);
  const pending = api.upload(new File(["audio"], "clip.wav"), () => {});
  const rejected = assert.rejects(pending, /not signed in/);
  const xhr = requests[0];
  xhr.status = 401;
  xhr.responseText = '{"detail":"not signed in"}';
  xhr.onload();
  await rejected;
  assert.equal(location.href, "/login?next=%2F%23%2Frealtime");
});

test("WAV conversion reports stages and chunk progress while preserving PCM output", async (t) => {
  const pcm = new Float32Array(262145);
  pcm.set([-2, -0.5, 0.5, 2]);
  pcm[pcm.length - 1] = 0.25;
  let closed = false;
  replaceGlobal(t, "AudioContext", class {
    async decodeAudioData() { return { duration: pcm.length / 16000 }; }
    async close() { closed = true; }
  });
  replaceGlobal(t, "OfflineAudioContext", class {
    destination = {};
    constructor(channels, frames, rate) {
      assert.deepEqual([channels, frames, rate], [1, pcm.length, 16000]);
    }
    createBufferSource() { return { connect() {}, start() {} }; }
    async startRendering() { return { getChannelData: () => pcm }; }
  });
  const updates = [];
  let yielded = false;
  const pending = toWav16kMono(new File(["source"], "clip.mp3"), (update) => {
    updates.push(update);
    if (update.stage === "encoding" && update.percent === 0) {
      setTimeout(() => { yielded = true; }, 0);
    }
  });
  const result = await pending;
  assert.equal(closed, true);
  assert.equal(yielded, true);
  assert.deepEqual(updates.slice(0, 3).map((update) => update.stage), ["reading", "decoding", "resampling"]);
  assert.deepEqual(updates.filter((update) => update.stage === "encoding").map((update) => update.percent), [0, 99, 100]);
  assert.equal(result.name, "clip.16k.wav");
  assert.equal(result.type, "audio/wav");
  const buffer = await result.arrayBuffer();
  const data = new DataView(buffer);
  assert.equal(new TextDecoder().decode(buffer.slice(0, 4)), "RIFF");
  assert.equal(data.getUint16(22, true), 1);
  assert.equal(data.getUint32(24, true), 16000);
  assert.equal(data.getUint16(34, true), 16);
  assert.equal(data.getUint32(40, true), pcm.length * 2);
  assert.deepEqual([0, 1, 2, 3, pcm.length - 1].map((index) => data.getInt16(44 + index * 2, true)),
    [-32768, -16384, 16383, 32767, 8191]);
});

test("WAV decode failure closes the decoder and does not report conversion success", async (t) => {
  let closed = false;
  replaceGlobal(t, "AudioContext", class {
    async decodeAudioData() { throw new Error("Cannot decode audio"); }
    async close() { closed = true; }
  });
  const updates = [];
  await assert.rejects(toWav16kMono(new File(["invalid"], "clip.mp3"), (update) => updates.push(update)),
    /Cannot decode audio/);
  assert.equal(closed, true);
  assert.deepEqual(updates.map((update) => update.stage), ["reading", "decoding"]);
});
