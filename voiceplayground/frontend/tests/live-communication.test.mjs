import assert from "node:assert/strict";
import { test } from "node:test";
import { ConversationPlayer } from "../src/live/conversation.ts";

test("voice playback uses PCM16 at 24 kHz and barge-in stops current and queued audio", async (t) => {
  const nodes = [];
  const buffers = [];
  let closed = 0;
  const original = Object.getOwnPropertyDescriptor(globalThis, "AudioContext");
  Object.defineProperty(globalThis, "AudioContext", { configurable: true, value: class {
    currentTime = 1;
    destination = {};
    constructor(options) { assert.equal(options.sampleRate, 24000); }
    async resume() {}
    async close() { closed++; }
    createBuffer(channels, frames, rate) {
      assert.equal(channels, 1);
      assert.equal(rate, 24000);
      const data = new Float32Array(frames);
      buffers.push(data);
      return { duration: frames / rate, getChannelData: () => data };
    }
    createBufferSource() {
      const node = {
        stopped: 0, disconnected: 0,
        connect() {},
        start(at) { this.at = at; },
        stop() { this.stopped++; },
        disconnect() { this.disconnected++; },
      };
      nodes.push(node);
      return node;
    }
  } });
  t.after(() => {
    if (original) Object.defineProperty(globalThis, "AudioContext", original);
    else delete globalThis.AudioContext;
  });
  const player = new ConversationPlayer();
  await player.resume();
  const pcm = new Int16Array([-32768, 0, 16384, 32767]).buffer;
  player.push(pcm);
  player.push(pcm);
  assert.deepEqual([...buffers[0]], [-1, 0, 0.5, 32767 / 32768]);
  assert(nodes[1].at > nodes[0].at);
  player.clear();
  assert(nodes.every((node) => node.stopped === 1 && node.disconnected === 1));
  player.push(pcm);
  assert.equal(nodes[2].at, 1.02);
  assert.throws(() => player.push(new ArrayBuffer(1)), /Incomplete PCM16/);
  player.clear();
  player.push(pcm, { start: 5000, end: 5001 });
  player.push(pcm, { start: 5501, end: 5502 });
  assert.equal(nodes[3].at, 1.02, "the first service timestamp is not an initial playback delay");
  assert.equal(nodes[4].at, nodes[3].at + pcm.byteLength / 2 / 24000 + 0.5);
  player.close();
  player.close();
  assert.equal(closed, 1);
  assert.equal(nodes[2].stopped, 1);
  assert.equal(nodes[4].stopped, 1);
});
