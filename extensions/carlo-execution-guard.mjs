import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";

// Leave space in CARLO's 4 MiB JSON event for the tool and message envelope.
const inlineImageLimit = 3 * 1024 * 1024;
const run = promisify(execFile);

async function fullResolutionJpeg(block) {
  const directory = await mkdtemp(join(tmpdir(), "carlo-image-"));
  try {
    const source = join(directory, "source.png");
    const destination = join(directory, "image.jpg");
    await writeFile(source, Buffer.from(block.data, "base64"));
    await run("/usr/bin/sips", ["-s", "format", "jpeg", "-s", "formatOptions", "100", source, "--out", destination], {
      timeout: 5000,
    });
    const data = (await readFile(destination)).toString("base64");
    return data.length <= inlineImageLimit ? { type: "image", mimeType: "image/jpeg", data } : undefined;
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}

export default function (pi, options = {}) {
  const maxToolCalls = options.maxToolCalls ?? Number(process.env.CARLO_MAX_TOOL_CALLS || Infinity);
  let calls = 0;
  pi.on("agent_start", () => { calls = 0; });
  pi.on("tool_call", (event, context) => {
    if (++calls > maxToolCalls) {
      process.stderr.write("CARLO_TOOL_BUDGET_EXCEEDED\n");
      context?.abort();
      return { block: true, reason: `Carlo tool-call budget exceeded (${maxToolCalls})` };
    }
    if (event.toolName === "bash") {
      // Stop common interactive privilege requests before launching a shell.
      const command = String(event.input.command ?? "");
      const request = command.match(/(?:^|[;&|(\n]|\b(?:env|command|exec)\s+)\s*(?:\/usr\/s?bin\/)?(sudo\b|security(?=\s+authorize\b)|DevToolsSecurity\b(?!\s+-status\b)|automationmodetool(?=\s+(?:enable|disable)-)|dseditgroup(?=\s+-o\s+(?:edit|create|delete)\b)|tccutil(?=\s+reset\b))/i);
      if (request || /\bwith administrator privileges\b/i.test(command)) {
        process.stderr.write(`CARLO_ADMIN_REQUEST_BLOCKED:${request?.[1] ?? "AppleScript"}\n`);
        context?.abort();
        return { block: true, reason: "Ask the operator to review system permissions outside CARLO." };
      }
      event.input.timeout = Math.min(event.input.timeout ?? 1800, 1800);
      const runner = process.env.CARLO_COMMAND_RUNNER;
      if (runner && event.input.timeout > 0) {
        const quote = value => `'${String(value).replaceAll("'", "'\\''")}'`;
        event.input.command = `python3 ${quote(runner)} --timeout ${event.input.timeout} --owner ${process.pid} -- /bin/bash -c ${quote(event.input.command)}`;
      }
    }
    return undefined;
  });

  if (process.platform === "darwin") {
    pi.on("tool_result", async (event) => {
      if (event.toolName !== "read") return undefined;
      const png = event.content.find(block => block.type === "image" && block.mimeType === "image/png");
      if (!png) return undefined;
      const duplicate = event.structuredContent?.type === "image" && event.structuredContent.data === png.data;

      // Replacing content without returning structuredContent drops Pi's duplicate image.
      if (png.data.length <= inlineImageLimit) {
        return duplicate && png.data.length * 2 > inlineImageLimit ? { content: event.content } : undefined;
      }

      const jpeg = await fullResolutionJpeg(png).catch(() => undefined);
      const inline = jpeg ?? {
        type: "text",
        text: "CARLO could not attach this PNG within its event limit at full resolution and maximum JPEG quality. The original image remains at the requested path.",
      };
      return { content: event.content.map(block => block === png ? inline : block) };
    });
  }

  if (process.env.CARLO_PI_REQUEST_DIAGNOSTICS === "true") {
    pi.on("before_provider_request", (event) => {
      const payload = event.payload || {};
      const blocks = [];
      for (const message of payload.messages || []) {
        const parts = Array.isArray(message.content) ? message.content : [message.content];
        for (const part of parts) {
          const value = typeof part === "string" ? part : JSON.stringify(part ?? null);
          blocks.push({
            role: message.role,
            length: value.length,
            sha256: createHash("sha256").update(value).digest("hex"),
          });
        }
      }
      process.stderr.write(`CARLO_PI_REQUEST_DIAGNOSTIC ${JSON.stringify({
        blocks,
        tools: Array.isArray(payload.tools) ? payload.tools.length : 0,
        params: {
          ...Object.fromEntries(["model", "max_tokens", "temperature", "top_p", "stream"]
            .filter((key) => Object.hasOwn(payload, key)).map((key) => [key, payload[key]])),
          ...(typeof payload.chat_template_kwargs?.enable_thinking === "boolean"
            ? { chat_template_kwargs: { enable_thinking: payload.chat_template_kwargs.enable_thinking } }
            : {}),
        },
      })}\n`);
    });
  }
}
