/**
 * Shared test harness: a local Node HTTP server that records requests and
 * serves scripted or default responses. No real backend or external network is
 * needed for unit tests.
 */

import http from "node:http";
import type { AddressInfo } from "node:net";

import { afterEach, beforeEach } from "vitest";

import { OpenSmith } from "../src/index.js";
import type { OpenSmithOptions } from "../src/index.js";

export const API_KEY = "osm_live_test_secret_do_not_log_typescript_0123456789";

export interface Reply {
  status: number;
  body?: unknown;
  raw?: string;
  headers?: Record<string, string>;
  /** Delay before responding (used for timeout tests). */
  delayMs?: number;
  /** Destroy the socket instead of responding (simulates a connection reset). */
  destroy?: boolean;
}

export type ScriptItem =
  | Reply
  | "destroy"
  | ((request: RecordedRequest, body: unknown) => Reply | Promise<Reply>);

export interface RecordedRequest {
  method: string;
  path: string;
  url: string;
  headers: http.IncomingHttpHeaders;
  body: any;
  rawBody: string;
}

export function errorReply(status: number, code: string, message?: string, extra: Record<string, unknown> = {}): Reply {
  return { status, body: { error: { code, message: message ?? `${code} error`, ...extra } } };
}

export class MockServer {
  requests: RecordedRequest[] = [];
  script: ScriptItem[] = [];
  feedbackScript: ScriptItem[] = [];
  private server: http.Server | null = null;
  port = 0;

  get origin(): string {
    return `http://127.0.0.1:${this.port}`;
  }

  queue(...items: ScriptItem[]): void {
    this.script.push(...items);
  }

  /** Responses consumed only by POST /feedback requests. */
  queueFeedback(...items: ScriptItem[]): void {
    this.feedbackScript.push(...items);
  }

  async start(): Promise<void> {
    this.server = http.createServer((req, res) => {
      void this.handle(req, res);
    });
    await new Promise<void>((resolve) => {
      this.server!.listen(0, "127.0.0.1", () => resolve());
    });
    this.port = (this.server.address() as AddressInfo).port;
  }

  async close(): Promise<void> {
    const server = this.server;
    this.server = null;
    if (!server) return;
    server.closeAllConnections?.();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }

  async waitFor(predicate: () => boolean, timeoutMs = 5000): Promise<boolean> {
    const start = Date.now();
    while (!predicate()) {
      if (Date.now() - start > timeoutMs) return false;
      await new Promise((resolve) => setTimeout(resolve, 5));
    }
    return true;
  }

  defaultReply(request: RecordedRequest, body: any): Reply {
    if (request.path.endsWith("/runs/batch")) {
      const events: any[] = Array.isArray(body?.events) ? body.events : [];
      return {
        status: 202,
        body: {
          data_format_version: "1",
          batch_id: body?.batch_id,
          replayed: false,
          accepted: events.map((event, index) => ({
            index,
            event_id: event.event_id,
            op: event.op,
            run_id: event.op === "create" ? event.run?.id : event.run_id,
            job_id: `job-${index}`,
          })),
          rejected: [],
        },
      };
    }
    if (request.path.endsWith("/feedback")) {
      return {
        status: 201,
        body: {
          feedback: { id: "fb-0001", ...(body ?? {}), trace_id: "a".repeat(32) },
          deduplicated: false,
        },
      };
    }
    return { status: 200, body: { ok: true } };
  }

  private async handle(req: http.IncomingMessage, res: http.ServerResponse): Promise<void> {
    const chunks: Buffer[] = [];
    for await (const chunk of req) chunks.push(chunk as Buffer);
    const rawBody = Buffer.concat(chunks).toString("utf8");
    let body: unknown;
    try {
      body = rawBody ? JSON.parse(rawBody) : undefined;
    } catch {
      body = undefined;
    }
    let path = "/";
    try {
      path = new URL(req.url ?? "/", "http://127.0.0.1").pathname;
    } catch {
      // keep "/"
    }
    const recorded: RecordedRequest = {
      method: req.method ?? "",
      path,
      url: req.url ?? "",
      headers: req.headers,
      body,
      rawBody,
    };
    this.requests.push(recorded);
    req.on("error", () => {});
    res.on("error", () => {});

    const isFeedback = path.endsWith("/feedback");
    const item = isFeedback ? this.feedbackScript.shift() : this.script.shift();
    try {
      let reply: Reply | undefined;
      if (item === "destroy") {
        req.socket.destroy();
        return;
      }
      if (typeof item === "function") {
        reply = await item(recorded, body);
      } else {
        reply = item;
      }
      if (reply === undefined) reply = this.defaultReply(recorded, body);
      if (reply.destroy) {
        req.socket.destroy();
        return;
      }
      if (reply.delayMs !== undefined && reply.delayMs > 0) {
        await new Promise((resolve) => setTimeout(resolve, reply.delayMs));
      }
      if (res.writableEnded || res.destroyed) return;
      res.writeHead(reply.status, {
        "content-type": "application/json",
        ...(reply.headers ?? {}),
      });
      res.end(reply.raw !== undefined ? reply.raw : JSON.stringify(reply.body ?? {}));
    } catch (err) {
      try {
        if (!res.headersSent) res.writeHead(500, { "content-type": "application/json" });
        if (!res.writableEnded) {
          res.end(JSON.stringify({ error: { code: "mock_error", message: String(err) } }));
        }
      } catch {
        // connection already gone
      }
    }
  }
}

// -- accessors ---------------------------------------------------------------

export function batchRequests(server: MockServer): RecordedRequest[] {
  return server.requests.filter((request) => request.path.endsWith("/runs/batch"));
}

export function feedbackRequests(server: MockServer): RecordedRequest[] {
  return server.requests.filter((request) => request.path.endsWith("/feedback"));
}

export function emittedEvents(server: MockServer): any[] {
  const events: any[] = [];
  for (const request of batchRequests(server)) {
    for (const event of request.body?.events ?? []) events.push(event);
  }
  return events;
}

export function allEventIds(server: MockServer): string[] {
  return emittedEvents(server).map((event) => String(event.event_id));
}

export interface Harness {
  server: MockServer;
  clients: OpenSmith[];
  makeClient(overrides?: OpenSmithOptions): OpenSmith;
}

/** Register beforeEach/afterEach hooks and return a mutable harness handle. */
export function useHarness(): Harness {
  const harness: Harness = {
    server: null as unknown as MockServer,
    clients: [],
    makeClient(overrides: OpenSmithOptions = {}): OpenSmith {
      const client = new OpenSmith({
        baseUrl: harness.server.origin,
        apiKey: API_KEY,
        batchSize: 100,
        flushIntervalMs: 60_000,
        maxRetries: 2,
        retryBaseDelayMs: 1,
        ...overrides,
      });
      harness.clients.push(client);
      return client;
    },
  };

  beforeEach(async () => {
    harness.server = new MockServer();
    await harness.server.start();
    harness.clients = [];
  });

  afterEach(async () => {
    for (const client of harness.clients) {
      try {
        await client.shutdown();
      } catch {
        // best effort
      }
    }
    await harness.server.close();
  });

  return harness;
}
