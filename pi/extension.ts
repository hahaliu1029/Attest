// Exposes Attest's tools to pi and shows the run's ledger before every model call.
// The tools themselves run in the Attest process: this file only forwards.
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const base = process.env.ATTEST_BRIDGE_URL;
const token = process.env.ATTEST_BRIDGE_TOKEN ?? "";

interface ToolSpec {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
}

interface CallResult {
  text: string;
  is_error: boolean;
  terminate: boolean;
}

async function bridge<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(`${base}${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers: { "X-Attest-Token": token, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw new Error(`Attest bridge answered ${response.status} for ${path}`);
  return (await response.json()) as T;
}

export default async function (pi: ExtensionAPI) {
  if (!base) throw new Error("ATTEST_BRIDGE_URL is not set: this extension only runs under `attest run`");

  for (const spec of await bridge<ToolSpec[]>("/tools")) {
    pi.registerTool({
      name: spec.name,
      label: spec.name,
      description: spec.description,
      parameters: spec.parameters as never,
      async execute(_toolCallId, params) {
        const result = await bridge<CallResult>("/call", { name: spec.name, args: params });
        return {
          content: [{ type: "text", text: result.text }],
          details: undefined,
          isError: result.is_error,
          terminate: result.terminate,
        };
      },
    });
  }

  // The ledger is rebuilt from the evidence store each time, so it survives whatever
  // compaction does to the older conversation.
  pi.on("context", async (event) => {
    const { text } = await bridge<{ text: string }>("/ledger");
    if (!text) return;
    const ledger = { role: "user", content: [{ type: "text", text }], timestamp: Date.now() };
    return { messages: [...event.messages, ledger as never] };
  });
}
