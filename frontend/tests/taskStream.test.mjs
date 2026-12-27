import assert from "node:assert/strict";
import { test, after } from "node:test";
import { createServer } from "vite";

const vite = await createServer({
  server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  optimizeDeps: { noDiscovery: true },
});
after(() => vite.close());
const { streamTaskQuestion, streamUserChat, ApiRequestError, StreamEventError } =
  await vite.ssrLoadModule("/src/api/client.ts");
const path = "/projects/2/plans/3/tasks/4/messages";
const start = { type: "started", reply_id: 12, started_at: "2026-12-15T01:23:45.123456+00:00" };
const delta = { type: "text_delta", text: "学习🌱\n" };
const done = { type: "done", finish_reason: "stop" };
const error = { type: "error", code: "TASK_REPLY_INCOMPLETE", message: "请核对", retryable: true };
const wire = (...events) => events.map(e => JSON.stringify(e)).join("\r\n");
const noop = () => {};
const ask = (url = path) => streamTaskQuestion(url, {}, "local", new AbortController().signal, noop, noop);

test("首段在结束前显示，跨字节中文、换行与连续分片完整还原", async t => {
  const seen = [], controller = new AbortController();
  const payload = { request_id: "test-id", content: "例子" };
  let feed;
  const first = Promise.withResolvers();
  t.mock.method(globalThis, "fetch", async (url, init) => {
    assert.ok(url.endsWith(path + "/stream"));
    assert.equal(init.method, "POST");
    assert.equal(init.headers.Authorization, "Bearer local");
    assert.deepEqual(JSON.parse(init.body), payload);
    assert.equal(init.signal, controller.signal);
    return new Response(new ReadableStream({ start(c) { feed = c; } }));
  });
  const run = streamTaskQuestion(path, payload, "local", controller.signal, e => seen.push(e),
    text => { seen.push(text); first.resolve(); });
  const encode = text => new TextEncoder().encode(text);
  for (const byte of encode(wire(start, delta) + "\n")) feed.enqueue(Uint8Array.of(byte));
  await Promise.race([first.promise, run]);
  assert.deepEqual(seen, [start, delta.text]);
  feed.enqueue(encode(wire({ ...delta, text: "继续" }, done)));
  feed.close();
  await run;
  assert.equal(seen.at(-1), delta.text + "继续");
});

test("相同发送编号或已完成的重试只触发回读", async t => {
  t.mock.method(globalThis, "fetch", async url => {
    assert.ok(url.endsWith("/messages/12/retry/stream"));
    return new Response(wire({ type: "sync" }));
  });
  await streamTaskQuestion(path + "/12/retry", {}, "local", new AbortController().signal,
    () => assert.fail(), () => assert.fail());
});

test("断流、无正文、错误顺序和长度截断都不能成为完整回答", async t => {
  let data;
  t.mock.method(globalThis, "fetch", async () => new Response(data));
  for (data of [wire(start, delta), wire(start, done), wire(delta, done),
    wire(start, start, done), wire(start, delta, { ...done, finish_reason: "length" }), "{"]) {
    await assert.rejects(ask());
  }
});

test("区分 HTTP 拒绝与流内错误", async t => {
  let response = new Response(JSON.stringify({ detail: { message: "不可用" } }), { status: 409 });
  t.mock.method(globalThis, "fetch", async () => response);
  await assert.rejects(ask(), err => err instanceof ApiRequestError && err.status === 409);
  response = new Response(wire(start, delta, error));
  await assert.rejects(ask(), err => err instanceof StreamEventError && err.code === error.code);
});

test("取消请求会释放读取器，不把已显示的片段作为完成信号", async t => {
  const controller = new AbortController();
  let body;
  t.mock.method(globalThis, "fetch", async (_, init) => {
    body = new ReadableStream({ start(c) {
      c.enqueue(new TextEncoder().encode(wire(start, delta) + "\n"));
      init.signal.addEventListener("abort", () => c.error(init.signal.reason), { once: true });
    } });
    return new Response(body);
  });
  await assert.rejects(streamTaskQuestion(path, {}, "local", controller.signal, noop, () => controller.abort()),
    { name: "AbortError" });
  assert.equal(body.locked, false);
});

test("通用聊天仍沿用原接口和事件格式", async t => {
  const messages = [{ role: "user", content: "你好" }];
  t.mock.method(globalThis, "fetch", async (url, init) => {
    assert.ok(url.endsWith("/v1/user-chat/stream"));
    assert.deepEqual(JSON.parse(init.body), { messages });
    return new Response(wire(delta, done));
  });
  assert.deepEqual(await Array.fromAsync(streamUserChat(messages, "local", new AbortController().signal)), [delta, done]);
});
