import assert from "node:assert/strict";
import test from "node:test";
import { spawnSync } from "node:child_process";
import { copyFileSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import guard from "./carlo-execution-guard.mjs";

test("blocks the next tool before it executes", () => {
  const handlers = {};
  guard({ on(name, handler) { handlers[name] = handler; } }, { maxToolCalls: 2 });
  const call = { toolName: "read", input: { path: "README.md" } };
  assert.equal(handlers.tool_call(call), undefined);
  assert.equal(handlers.tool_call(call), undefined);
  let aborted = false;
  assert.deepEqual(handlers.tool_call(call, { abort() { aborted = true; } }), {
    block: true, reason: "Carlo tool-call budget exceeded (2)",
  });
  assert.equal(aborted, true);
  handlers.agent_start();
  assert.equal(handlers.tool_call(call), undefined);
});

test("caps bash deadlines and wraps without replacing the sandbox tool", () => {
  const previous = process.env.CARLO_COMMAND_RUNNER;
  const directory = mkdtempSync(join(tmpdir(), "carlo-command '"));
  const runner = join(directory, 'command-runner.py');
  copyFileSync(new URL('../scripts/carlo-command-runner.py', import.meta.url), runner);
  process.env.CARLO_COMMAND_RUNNER = runner;
  try {
    const handlers = {};
    guard({ on(name, handler) { handlers[name] = handler; } });
    const call = { toolName: 'bash', input: { command: "printf '%s' 'original value'", timeout: 4000 } };
    handlers.tool_call(call);
    assert.equal(call.input.timeout, 1800);
    assert.match(call.input.command, /command-runner\.py/);
    assert.match(call.input.command, /--owner/);
    const result = spawnSync('/bin/bash', ['-c', call.input.command], { encoding: 'utf8' });
    assert.equal(result.status, 0, result.stderr);
    assert.equal(result.stdout, 'original value');
    const shorter = { toolName: 'bash', input: { command: 'echo short', timeout: 30 } };
    handlers.tool_call(shorter);
    assert.equal(shorter.input.timeout, 30);
  } finally {
    if (previous === undefined) delete process.env.CARLO_COMMAND_RUNNER;
    else process.env.CARLO_COMMAND_RUNNER = previous;
    rmSync(directory, { recursive: true, force: true });
  }
});

test("request diagnostics omit content and credentials", () => {
  const oldFlag = process.env.CARLO_PI_REQUEST_DIAGNOSTICS;
  process.env.CARLO_PI_REQUEST_DIAGNOSTICS = "true";
  const handlers = {};
  const output = [];
  const originalWrite = process.stderr.write;
  process.stderr.write = (line) => { output.push(line); return true; };
  try {
    guard({ on(name, handler) { handlers[name] = handler; } }, { maxToolCalls: 1 });
    handlers.before_provider_request({ payload: {
      messages: [{ role: "user", content: "secret message" }],
      tools: [{ name: "read" }],
      model: "local", max_tokens: 100, api_key: "secret-key",
      chat_template_kwargs: { enable_thinking: false, secret: "secret-nested" },
    } });
  } finally {
    process.stderr.write = originalWrite;
    if (oldFlag === undefined) delete process.env.CARLO_PI_REQUEST_DIAGNOSTICS;
    else process.env.CARLO_PI_REQUEST_DIAGNOSTICS = oldFlag;
  }
  assert.equal(output.length, 1);
  assert.equal(output[0].includes("secret"), false);
  const data = JSON.parse(output[0].replace("CARLO_PI_REQUEST_DIAGNOSTIC ", ""));
  assert.equal(data.blocks[0].role, "user");
  assert.equal(data.blocks[0].length, 14);
  assert.equal(data.tools, 1);
  assert.equal(data.params.model, "local");
  assert.deepEqual(data.params.chat_template_kwargs, { enable_thinking: false });
});

test("keeps small PNGs and converts large Pi reads to bounded JPEGs on macOS", {
  skip: process.platform !== "darwin",
}, async () => {
  const handlers = {};
  guard({ on(name, handler) { handlers[name] = handler; } });
  const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAIAAAABCAIAAAB7QOjdAAAAD0lEQVR4nGNwaDjw//9/AA0BBH7Gyfh4AAAAAElFTkSuQmCC", "base64");
  const readEvent = data => {
    const image = { type: "image", mimeType: "image/png", data };
    return { toolName: "read", content: [image], structuredContent: image };
  };
  assert.equal(await handlers.tool_result(readEvent(png.toString("base64"))), undefined);

  const mirrored = readEvent(Buffer.concat([png, Buffer.alloc(2 * 1024 * 1024)]).toString("base64"));
  assert.deepEqual(await handlers.tool_result(mirrored), { content: mirrored.content });

  const large = Buffer.concat([png, Buffer.alloc(3 * 1024 * 1024)]).toString("base64");
  const result = await handlers.tool_result(readEvent(large));
  assert.equal(result.content[0].mimeType, "image/jpeg");
  assert.equal(result.structuredContent, undefined);
  assert.equal(Buffer.from(result.content[0].data, "base64").subarray(0, 3).toString("hex"), "ffd8ff");
  assert.ok(Buffer.byteLength(JSON.stringify({ type: "tool_execution_end", result })) < 4 * 1024 * 1024);

  const corrupt = await handlers.tool_result(readEvent("A".repeat(4 * 1024 * 1024)));
  assert.equal(corrupt.content[0].type, "text");
  assert.match(corrupt.content[0].text, /original image remains/);
});

test('stops privilege requests before bash, including compound commands, while allowing status checks', () => {
  const handlers = {};
  guard({ on(name, handler) { handlers[name] = handler; } });
  let aborted = 0;
  const call = command => handlers.tool_call({ toolName: 'bash', input: {command} }, {abort() { aborted++; }});
  for (const command of ['id; sudo -n /usr/sbin/DevToolsSecurity -enable', 'true && /usr/bin/security authorize -u com.apple.dt.debug',
    'automationmodetool enable-automationmode-without-authentication', '/usr/sbin/DevToolsSecurity -enable',
    'dseditgroup -o edit -a carlo -t user admin', 'tccutil reset Accessibility']) {
    assert.equal(call(command).block, true);
  }
  assert.equal(aborted, 6);
  for (const command of ['id -Gn', '/usr/sbin/DevToolsSecurity -status', '/usr/bin/automationmodetool',
    'security find-identity -p codesigning', 'make test-ui']) assert.equal(call(command), undefined);
});
