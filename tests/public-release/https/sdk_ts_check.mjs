// OpenSmith HTTPS verification — TypeScript SDK check (invoked by verify_https.py).
//
// Uses the real built TypeScript SDK (sdks/typescript/dist/index.js, tsup ESM)
// against the HTTPS edge. TLS trust comes from Node's default trust store in
// public mode; in local mode verify_https.py sets NODE_EXTRA_CA_CERTS to the
// Caddy internal-CA root (local test only).
//
// Env: OPENSMITH_HTTPS_BASE_URL, OPENSMITH_HTTPS_API_KEY.
// Prints one JSON line: {"ok":true,"trace_id":"...","run_id":"...","sdk_version":"..."}.
import { OpenSmith } from "../../../sdks/typescript/dist/index.js";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const pkg = JSON.parse(readFileSync(join(here, "../../../sdks/typescript/package.json"), "utf8"));
const baseUrl = process.env.OPENSMITH_HTTPS_BASE_URL;
const apiKey = process.env.OPENSMITH_HTTPS_API_KEY;
if (!baseUrl || !apiKey) {
  console.error("OPENSMITH_HTTPS_BASE_URL and OPENSMITH_HTTPS_API_KEY are required");
  process.exit(2);
}

const client = new OpenSmith({ baseUrl, apiKey, flushInterval: 0.2 });
let traceId = "";
let runId = "";
try {
  await client.trace({ name: "https-verify-typescript" }, async (trace) => {
    traceId = trace.traceId;
    await trace.run(
      { name: "https.sdk.typescript", runType: "agent", inputs: { via: "https", sdk: "typescript" } },
      async (run) => {
        runId = run.id;
        run.addEvent("https.sdk.typescript.started", { ok: true });
        run.setOutputs({ ok: true });
      },
    );
  });
  await client.flush();
  await client.shutdown();
  console.log(JSON.stringify({ ok: true, trace_id: traceId, run_id: runId, sdk_version: pkg.version }));
} catch (err) {
  await client.shutdown().catch(() => {});
  console.error(`TS SDK check failed: ${err && err.stack ? err.stack : err}`);
  process.exit(1);
}
