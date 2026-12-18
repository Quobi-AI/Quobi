// Tests for the browser module. Run: node --test sdk/js/
import { test } from "node:test";
import assert from "node:assert/strict";
import { encodeWav, QuobiClient, QuobiError } from "./quobi-mic.js";

const str = (view, off, n) =>
  String.fromCharCode(...new Uint8Array(view.buffer, off, n));

test("encodeWav header", () => {
  const buf = encodeWav(new Float32Array(16000), 48000);
  const v = new DataView(buf);
  const samples = (buf.byteLength - 44) / 2;
  assert.ok(Math.abs(samples - 5334) <= 2, `samples=${samples}`);
  assert.equal(str(v, 0, 4), "RIFF");
  assert.equal(str(v, 8, 4), "WAVE");
  assert.equal(str(v, 12, 4), "fmt ");
  assert.equal(str(v, 36, 4), "data");
  assert.equal(v.getUint16(20, true), 1); // PCM
  assert.equal(v.getUint16(22, true), 1); // mono
  assert.equal(v.getUint32(24, true), 16000);
  assert.equal(v.getUint16(34, true), 16);
  assert.equal(v.getUint32(40, true), samples * 2);
  assert.equal(v.getUint32(4, true), buf.byteLength - 8);
});

test("encodeWav clamps", () => {
  const v = new DataView(encodeWav(new Float32Array([2, -2]), 16000));
  assert.equal(v.getInt16(44, true), 32767);
  assert.equal(v.getInt16(46, true), -32768);
});

test("encodeWav keeps 16 kHz input as-is", () => {
  const buf = encodeWav(new Float32Array([0, 0.5, -0.5]), 16000);
  assert.equal((buf.byteLength - 44) / 2, 3);
});

function stubFetch(handler) {
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ url, init });
    return handler(url, init);
  };
  return calls;
}

const json = (status, body) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

test("client maps error body", async () => {
  stubFetch(() => json(401, { error: "unauthorized", message: "x" }));
  const c = new QuobiClient({ baseUrl: "http://192.0.2.10:7393", token: "t" });
  await assert.rejects(c.health(), (e) => {
    assert.ok(e instanceof QuobiError);
    assert.equal(e.code, "unauthorized");
    assert.equal(e.status, 401);
    return true;
  });
});

test("client maps network failure", async () => {
  stubFetch(() => { throw new TypeError("Failed to fetch"); });
  const c = new QuobiClient({ baseUrl: "https://192.0.2.10:7393", token: "t" });
  await assert.rejects(c.dictate(new ArrayBuffer(4)), (e) => {
    assert.equal(e.code, "unreachable");
    assert.match(e.message, /trust its certificate/);
    assert.match(e.message, /https:\/\/192\.0\.2\.10:7393\//);
    return true;
  });
});

test("client sends headers", async () => {
  const calls = stubFetch(() => json(200, { text: "Hi.", raw: "hi", cleaned: true, ms: 5 }));
  const c = new QuobiClient({ baseUrl: "http://192.0.2.10:7393/", token: "t", client: "my-app" });
  const r = await c.dictate(new ArrayBuffer(4), { style: "tidy" });
  assert.equal(r.text, "Hi.");
  assert.equal(calls[0].url, "http://192.0.2.10:7393/v1/dictate?style=tidy");
  assert.equal(calls[0].init.method, "POST");
  assert.equal(calls[0].init.headers["Authorization"], "Bearer t");
  assert.equal(calls[0].init.headers["X-Quobi-Client"], "my-app");
  assert.equal(calls[0].init.headers["Content-Type"], "audio/wav");
});

test("client clean sends JSON and default style", async () => {
  const calls = stubFetch(() => json(200, { text: "A.", raw: "a", cleaned: true, ms: 1 }));
  const c = new QuobiClient({ baseUrl: "http://192.0.2.10:7393", token: "t", style: "verbatim" });
  await c.clean("a");
  assert.equal(calls[0].url, "http://192.0.2.10:7393/v1/clean?style=verbatim");
  assert.equal(calls[0].init.body, JSON.stringify({ text: "a" }));
});

test("client maps a non-JSON error body", async () => {
  stubFetch(() => new Response("bad gateway", { status: 502 }));
  const c = new QuobiClient({ baseUrl: "http://192.0.2.10:7393", token: "t" });
  await assert.rejects(c.health(), (e) => e.code === "http_502" && e.status === 502);
});
