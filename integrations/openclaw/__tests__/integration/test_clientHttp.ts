/**
 * `CogneeHttpClient` against a real HTTP server (integration tier).
 *
 * Everything here is asserted on the wire — the request that actually left the
 * process — because that is where this class's behaviour lives. The methods are
 * thin; what matters is the transport around them: which path prefix the mode
 * selects, which auth header is attached, whether a 401 re-logs in, whether a
 * retry happens at all, and what a timeout does. A stubbed `global.fetch` can
 * observe the arguments but not the outcome, so this uses `MockCognee`.
 *
 * Contract:
 *   * cloud mode requires an API key up front and sends bare `/x`; local mode
 *     logs in for a JWT and sends `/api/v1/x`;
 *   * an API key wins over the JWT and is sent as `X-Api-Key` ALONE — never as a
 *     Bearer, which servers validating Authorization as a JWT would reject;
 *   * a 401 with no API key re-logs in and retries once;
 *   * a per-call `timeoutMs` (the prompt hot path) disables retries entirely, so
 *     a slow server fails fast instead of spending the recall budget;
 *   * the memory verbs send the field names the server expects.
 *
 * Not covered here: retry backoff timing. `RETRY_BASE_DELAY_MS` is 3s with
 * `MAX_RETRIES` 2, so exercising a full sequence costs ~9s of real waiting for one
 * assertion. The valuable half — that the hot path opts out of retries — is
 * asserted below without any wait.
 */

import type { IncomingMessage, ServerResponse } from "node:http";

import { CogneeHttpClient, CogneeIngestionTimeoutError } from "../../src/client";
import { MockCognee } from "../../test-utils/mockCognee";

const CLOUD = "cloud" as const;
const LOCAL = "local" as const;

let mock: MockCognee;

beforeAll(async () => {
  mock = await MockCognee.start();
});
afterAll(async () => {
  await mock.close();
});
beforeEach(() => mock.reset());

/** Local-mode client with an API key already resolved (the steady state). */
function localClient(timeoutMs = 5_000): CogneeHttpClient {
  return new CogneeHttpClient(mock.url, "key-abc", undefined, undefined, timeoutMs, 30_000, LOCAL);
}

/** Cloud-mode client; the key is mandatory there. */
function cloudClient(): CogneeHttpClient {
  return new CogneeHttpClient(mock.url, "key-abc", undefined, undefined, 5_000, 30_000, CLOUD);
}

// ── auth ─────────────────────────────────────────────────────────────────────

describe("authentication", () => {
  it("cloud mode refuses an authenticated request without an API key", async () => {
    // Cloud has no login route, so a missing key can only fail — and it must fail
    // with a message naming the credential rather than a transport error.
    const client = new CogneeHttpClient(mock.url, undefined, undefined, undefined, 5_000, 30_000, CLOUD);
    await expect(client.listDatasets()).rejects.toThrow(/requires an API key/i);
    expect(mock.calls).toHaveLength(0);
  });

  it("health() deliberately skips auth so it works as a liveness probe", async () => {
    // Not an oversight: health() is a raw fetch that never calls ensureAuth, so a
    // server can be probed before any credential exists. Pinned because it is the
    // one method whose auth behaviour differs, and a future refactor routing it
    // through fetchAPI would silently break cold-start probing.
    const client = new CogneeHttpClient(mock.url, undefined, undefined, undefined, 5_000, 30_000, CLOUD);
    await expect(client.health()).resolves.toEqual({ status: "ok" });
    expect(mock.assertCalled("GET", "/health").rawPath).toBe("/health");
  });

  it("local mode logs in for a JWT when it has no API key", async () => {
    const client = new CogneeHttpClient(mock.url, undefined, "u@example.com", "pw", 5_000, 30_000, LOCAL);
    await client.recall({ queryText: "q", searchPrompt: "", searchType: "GRAPH_COMPLETION" as never, datasetIds: ["ds-1"] });

    const login = mock.assertCalled("POST", "/auth/login");
    expect(login.body).toContain("u%40example.com");
    // The JWT from login is then used as a Bearer on the real call.
    expect(mock.assertCalled("POST", "/recall").headers.authorization).toBe("Bearer test-token");
  });

  it("logs in once for concurrent callers", async () => {
    // `loginPromise` exists so a burst of parallel requests shares one login;
    // without it a fresh session would hammer /auth/login on its first prompt.
    const client = new CogneeHttpClient(mock.url, undefined, "u", "p", 5_000, 30_000, LOCAL);
    await Promise.all([client.health(), client.listDatasets(), client.listDatasets()]);
    expect(mock.callsTo("POST", "/auth/login")).toHaveLength(1);
  });

  it("sends X-Api-Key alone when a key is present, never a Bearer", async () => {
    // An API key is not a JWT. A server validating Authorization as a JWT can
    // reject the request on the bogus Bearer before ever reading the key.
    await localClient().listDatasets();

    const call = mock.assertCalled("GET", "/datasets");
    expect(call.headers["x-api-key"]).toBe("key-abc");
    expect(call.headers.authorization).toBeUndefined();
    mock.assertNotCalled("POST", "/auth/login");
  });

  it("setApiKey takes over from the JWT and ignores blanks", async () => {
    const client = new CogneeHttpClient(mock.url, undefined, "u", "p", 5_000, 30_000, LOCAL);
    await client.health(); // logs in, gets a JWT

    client.setApiKey("   "); // blank must not clear a working credential
    client.setApiKey("minted-key");
    mock.reset();
    await client.listDatasets();

    const call = mock.assertCalled("GET", "/datasets");
    expect(call.headers["x-api-key"]).toBe("minted-key");
    expect(call.headers.authorization).toBeUndefined();
  });

  it("explains a password-less default user (cognee >= 1.6.0) and names both fixes", async () => {
    // cognee 1.6.0 stopped baking in a default-user password: without
    // DEFAULT_USER_PASSWORD at server start the default user cannot log in and
    // the server answers 400 with this exact detail. The bare status would leave
    // a user with no idea what to change.
    const client = new CogneeHttpClient(mock.url, undefined, undefined, undefined, 5_000, 30_000, LOCAL);
    mock.forceResponse("POST", "/auth/login", 400, {
      detail: "This user does not have a password. Use API key authentication.",
    });

    await expect(client.listDatasets()).rejects.toThrow(
      /DEFAULT_USER_PASSWORD[\s\S]*COGNEE_API_KEY/,
    );
    // The raw status and body stay in the message for debugging.
    await expect(client.listDatasets()).rejects.toThrow(/\(400\).*does not have a password/);
  });

  it("names the credential settings on LOGIN_BAD_CREDENTIALS", async () => {
    const client = new CogneeHttpClient(mock.url, undefined, "u", "wrong", 5_000, 30_000, LOCAL);
    mock.forceResponse("POST", "/auth/login", 400, { detail: "LOGIN_BAD_CREDENTIALS" });

    await expect(client.listDatasets()).rejects.toThrow(/LOGIN_BAD_CREDENTIALS/);
    await expect(client.listDatasets()).rejects.toThrow(/"username".*"password"/);
    await expect(client.listDatasets()).rejects.toThrow(/COGNEE_USERNAME.*COGNEE_PASSWORD/);
  });

  it("keeps the generic message for any other login failure", async () => {
    const client = new CogneeHttpClient(mock.url, undefined, "u", "p", 5_000, 30_000, LOCAL);
    mock.forceResponse("POST", "/auth/login", 503, { detail: "warming up" });

    await expect(client.listDatasets()).rejects.toThrow(/^Cognee login failed \(503\): .*warming up.*$/);
  });

  it("re-logs in and retries once on a 401 with no API key", async () => {
    const client = new CogneeHttpClient(mock.url, undefined, "u", "p", 5_000, 30_000, LOCAL);
    mock.forceResponse("GET", "/datasets", 401, { detail: "expired" }, true);

    await expect(client.listDatasets()).resolves.toEqual([{ id: "ds-1", name: "testds" }]);

    // Two attempts at the endpoint, and a second login between them.
    expect(mock.callsTo("GET", "/datasets")).toHaveLength(2);
    expect(mock.callsTo("POST", "/auth/login")).toHaveLength(2);
  });
});

// ── mode-dependent routing ───────────────────────────────────────────────────

describe("path prefix by mode", () => {
  it("local mode prefixes /api/v1", async () => {
    await localClient().recall({ queryText: "q", searchPrompt: "", searchType: "GRAPH_COMPLETION" as never, datasetIds: ["ds-1"] });
    expect(mock.assertCalled("POST", "/recall").rawPath).toBe("/api/v1/recall");
  });

  it("cloud mode omits it", async () => {
    await cloudClient().recall({ queryText: "q", searchPrompt: "", searchType: "GRAPH_COMPLETION" as never, datasetIds: ["ds-1"] });
    expect(mock.assertCalled("POST", "/recall").rawPath).toBe("/recall");
  });

  it("cognify and improve pick the cloud path", async () => {
    // Each verb picks its own path with its own isCloud ternary, so they can drift
    // independently — which is exactly why this asserts them together.
    const client = cloudClient();
    await client.cognify({ datasetIds: ["ds-1"] });
    await client.improve({ datasetName: "testds", sessionIds: ["s1"] } as never);

    expect(mock.calls.map((c) => c.rawPath)).toEqual(["/cognify", "/improve"]);
  });

  /**
   * Regression guard for a real bug: `memify()` used to hardcode `/api/v1/memify`
   * with no `isCloud` ternary — the only one of twelve verbs to do so — so in cloud
   * mode it kept the local prefix and would have missed the route entirely.
   *
   * It was caught by this test rather than by a user because nothing in the plugin
   * calls `memify` (the `improve` alias is used instead), so the method could stay
   * wrong indefinitely while looking fine. `CogneeHttpClient` is shared with the
   * skills plugin, so a public method being quietly broken still matters.
   */
  it("memify honours cloud mode like every other verb", async () => {
    await cloudClient().memify({ datasetIds: ["ds-1"] });
    expect(mock.assertCalled("POST", "/memify").rawPath).toBe("/memify");
  });

  it("memify keeps the /api/v1 prefix in local mode", async () => {
    await localClient().memify({ datasetIds: ["ds-1"] });
    expect(mock.assertCalled("POST", "/memify").rawPath).toBe("/api/v1/memify");
  });
});

// ── failure handling ─────────────────────────────────────────────────────────

describe("failure handling", () => {
  it("a per-call timeout disables retries so the prompt path fails fast", async () => {
    // recall passes `retries: 0` whenever the caller sets timeoutMs. Without that
    // a slow server would burn 3s + 6s of backoff on the hot path — the whole
    // reason the option exists.
    mock.forceResponse("POST", "/recall", 503, { detail: "busy" });

    const started = Date.now();
    await expect(
      localClient().recall({
        queryText: "q",
        searchPrompt: "",
        searchType: "GRAPH_COMPLETION" as never,
        datasetIds: ["ds-1"],
        timeoutMs: 1_000,
      }),
    ).rejects.toThrow();

    expect(mock.callsTo("POST", "/recall")).toHaveLength(1);
    // A single retry would have added ~3s; anything under that proves none happened.
    expect(Date.now() - started).toBeLessThan(2_500);
  });

  it("aborts when the server exceeds the timeout", async () => {
    // A hung endpoint must surface as an abort, not hang the caller forever.
    // Served by a route the mock has no handler for is not enough — this needs a
    // real stall, so the timeout is set below the mock's response time using a
    // deliberately slow forced route.
    const slow = await MockCognee.start();
    try {
      // Monkey-patch one route into a never-resolving handler.
      const server = slow as unknown as { server: { removeAllListeners: (e: string) => void; on: (e: string, cb: unknown) => void } };
      server.server.removeAllListeners("request");
      server.server.on("request", () => {
        /* never responds */
      });

      const client = new CogneeHttpClient(slow.url, "k", undefined, undefined, 300, 30_000, LOCAL);
      await expect(
        client.recall({ queryText: "q", searchPrompt: "", searchType: "GRAPH_COMPLETION" as never, datasetIds: ["ds-1"], timeoutMs: 300 }),
      ).rejects.toThrow();
    } finally {
      await slow.close();
    }
  });

  it("sends an ingestion upload once and names the setting when it times out", async () => {
    // /remember is not idempotent and the server keeps working after the client
    // gives up, so a timeout retry would start a second ingestion of the same
    // files beside the first. The 3s backoff of a retry would also show here.
    const slow = await MockCognee.start();
    try {
      let requests = 0;
      const server = slow as unknown as { server: { removeAllListeners: (e: string) => void; on: (e: string, cb: unknown) => void } };
      server.server.removeAllListeners("request");
      server.server.on("request", () => {
        requests++; /* never responds */
      });

      const client = new CogneeHttpClient(slow.url, "k", undefined, undefined, 5_000, 300, LOCAL);
      const started = Date.now();
      const failure = await client
        .remember({ files: [{ filePath: "MEMORY.md", data: "x" }], datasetName: "ds" })
        .catch((e: unknown) => e);

      expect(failure).toBeInstanceOf(CogneeIngestionTimeoutError);
      expect((failure as Error).message).toMatch(/ingestionTimeoutMs/);
      expect((failure as Error).message).not.toMatch(/aborted/i);
      expect(requests).toBe(1);
      expect(Date.now() - started).toBeLessThan(2_500);
    } finally {
      await slow.close();
    }
  });

  it("keeps the deadline while reading the body of a 401 re-login retry", async () => {
    // The retry branch must await the parser inside its try, or its `finally`
    // clears the abort timer before the body is read and a stalled body hangs
    // the caller. Server: login succeeds, the first recall gets a 401, the retry
    // gets headers and part of a body, then nothing until a 3s safety cut — so a
    // regression fails the timing assertion instead of hanging the suite.
    const stall = await MockCognee.start();
    const stalled: ServerResponse[] = [];
    try {
      const server = stall as unknown as { server: { removeAllListeners: (e: string) => void; on: (e: string, cb: unknown) => void } };
      server.server.removeAllListeners("request");
      let recalls = 0;
      server.server.on("request", (req: IncomingMessage, res: ServerResponse) => {
        req.resume();
        req.on("end", () => {
          if (req.url?.endsWith("/auth/login")) {
            res.writeHead(200, { "Content-Type": "application/json" });
            res.end(JSON.stringify({ access_token: "test-token" }));
          } else if (recalls++ === 0) {
            res.writeHead(401, { "Content-Type": "application/json" });
            res.end(JSON.stringify({ detail: "expired" }));
          } else {
            res.writeHead(200, { "Content-Type": "application/json" });
            res.write('{"results": [');
            stalled.push(res);
            setTimeout(() => res.destroy(), 3_000).unref();
          }
        });
      });

      const client = new CogneeHttpClient(stall.url, undefined, "u", "p", 500, 30_000, LOCAL);
      const started = Date.now();
      await expect(
        client.recall({ queryText: "q", searchPrompt: "", searchType: "GRAPH_COMPLETION" as never, datasetIds: ["ds-1"], timeoutMs: 500 }),
      ).rejects.toThrow();

      expect(recalls).toBe(2);
      // The retry's 500ms deadline fired; without it this only ends at the 3s cut.
      expect(Date.now() - started).toBeLessThan(2_500);
    } finally {
      for (const res of stalled) res.destroy();
      await stall.close();
    }
  });

  it("surfaces the status on a non-2xx", async () => {
    mock.forceResponse("GET", "/datasets", 500, { detail: "kaboom" });
    await expect(localClient().listDatasets()).rejects.toThrow(/500|kaboom/i);
  });
});

// ── the memory verbs ─────────────────────────────────────────────────────────

describe("memory verbs send what the server expects", () => {
  it("recall maps its params onto the server's field names", async () => {
    await localClient().recall({
      queryText: "what did we decide",
      searchPrompt: "be brief",
      searchType: "GRAPH_COMPLETION" as never,
      datasetIds: ["ds-1", "ds-2"],
      topK: 7,
      sessionId: "s1",
      scope: ["session", "graph"],
    });

    expect(mock.assertCalled("POST", "/recall").json).toEqual({
      query: "what did we decide",
      search_type: "GRAPH_COMPLETION",
      dataset_ids: ["ds-1", "ds-2"],
      only_context: true,
      top_k: 7,
      system_prompt: "be brief",
      session_id: "s1",
      scope: ["session", "graph"],
    });
  });

  it("the prompt-time recall body: scope graph, completion type, only_context, session_id — and no context_format", async () => {
    // Exactly what plugin.ts sends once per prompt since cognee 1.6.0 (SDK-741).
    await localClient().recall({
      queryText: "what did we decide about the theme?",
      searchPrompt: "",
      searchType: "HYBRID_COMPLETION" as never,
      datasetIds: ["ds-1"],
      topK: 3,
      sessionId: "open_claw_s1",
      scope: ["graph"],
      onlyContext: true,
    });

    expect(mock.assertCalled("POST", "/recall").json).toEqual({
      query: "what did we decide about the theme?",
      search_type: "HYBRID_COMPLETION",
      dataset_ids: ["ds-1"],
      only_context: true,
      top_k: 3,
      session_id: "open_claw_s1",
      scope: ["graph"],
    });
  });

  it("recall keeps a cognee >= 1.6.0 graph item's full text and drops its system_prompt", async () => {
    const fullPrompt = "User: hi\nAssistant: hello\n\nThe question is: `theme?`\nContext:\n`dark mode`\n\nSession guidance: confirm first.";
    mock.setResponse("POST", "/recall", [
      { source: "graph", dataset_id: "ds-1", text: fullPrompt, system_prompt: "Answer the question using the provided context. Be as brief as possible." },
    ]);
    const [item] = await localClient().recall({ queryText: "theme?", searchPrompt: "", searchType: "HYBRID_COMPLETION" as never, datasetIds: ["ds-1"], scope: ["graph"], sessionId: "s1" });
    expect(item).toEqual({ id: "ds-1", text: fullPrompt, score: 1, metadata: undefined, source: "graph" });
    expect(JSON.stringify(item)).not.toContain("Be as brief as possible");
  });

  it("recall omits optional fields rather than sending nulls", async () => {
    // The server treats an explicit null differently from an absent key, so the
    // spread-guards in recall() matter.
    await localClient().recall({ queryText: "q", searchPrompt: "", searchType: "GRAPH_COMPLETION" as never, datasetIds: ["ds-1"] });

    const body = mock.assertCalled("POST", "/recall").json as Record<string, unknown>;
    expect(Object.keys(body).sort()).toEqual(["dataset_ids", "only_context", "query", "search_type"]);
  });

  it("recall with no dataset ids sends no dataset_ids, so the server routes", async () => {
    await localClient().recall({ queryText: "q", searchPrompt: "", datasetIds: [], scope: ["graph"] });

    const body = mock.assertCalled("POST", "/recall").json as Record<string, unknown>;
    expect(body).not.toHaveProperty("dataset_ids");
  });

  it("recall normalises an empty result set to an array", async () => {
    mock.setResponse("POST", "/recall", { results: [] });
    await expect(
      localClient().recall({ queryText: "q", searchPrompt: "", searchType: "GRAPH_COMPLETION" as never, datasetIds: ["ds-1"] }),
    ).resolves.toEqual([]);
  });

  it("rememberEntry posts the session-cache contract", async () => {
    await localClient().rememberEntry({
      // `type` is a discriminator the server requires; `kind` is rejected with a
      // 422 union_tag_not_found, so the fixture has to use the real field.
      entry: { type: "qa", question: "q", answer: "a" },
      datasetName: "testds",
      sessionId: "s1",
    } as never);

    const body = mock.assertCalled("POST", "/remember/entry").json as Record<string, unknown>;
    expect(body).toMatchObject({ dataset_name: "testds", session_id: "s1" });
    expect(body.entry).toBeDefined();
  });

  it("registerAgent declares itself an api/hybrid agent", async () => {
    await localClient().registerAgent({ agentSessionName: "a1", sessionId: "s1", datasetNames: ["testds"] } as never);
    expect(mock.assertCalled("POST", "/agents/register").json).toMatchObject({
      memory_mode: "hybrid",
    });
  });

  it("unregisterAgent reports the remaining agent count", async () => {
    mock.setResponse("POST", "/agents/unregister", { ok: true, activeAgents: 2 });
    const res = await localClient().unregisterAgent({ agentSessionName: "a1" } as never);
    expect(res).toMatchObject({ ok: true });
    expect(mock.assertCalled("POST", "/agents/unregister")).toBeTruthy();
  });

  it("indexRepository sends the repo spec as raw_data, not repositories", async () => {
    // Load-bearing and silent when wrong: cognee 1.5.4 renamed this form field
    // from `repositories`, and the server drops an unrecognised multipart part
    // rather than refusing it — so the old name arrived as a request carrying no
    // repository at all and 400'd on every repo (issue #420). Asserted on the
    // raw body because e2e/test_codeGraph.ts mocks indexRepository wholesale and
    // structurally cannot see the wire.
    await localClient().indexRepository({
      datasetName: "codebase-proj",
      repository: "https://github.com/org/repo",
    });

    const body = mock.assertCalled("POST", "/remember").body;
    expect(body).toContain('name="raw_data"');
    expect(body).toContain("https://github.com/org/repo");
    expect(body).not.toContain('name="repositories"');
    expect(body).toContain('name="content_type"');
  });

  it("fetchAPI bypasses Node global fetch for long-running multipart ingestion (#429)", async () => {
    const originalFetch = global.fetch;
    global.fetch = jest.fn(async () => {
      throw new Error("global fetch must not handle fetchAPI requests");
    }) as typeof fetch;

    try {
      await expect(
        new CogneeHttpClient(mock.url, "key-abc", undefined, undefined, 5_000, 300_000, LOCAL).remember({
          files: [{ filePath: "memory/slow.md", data: "hello" }],
          datasetName: "ds",
        }),
      ).resolves.toMatchObject({ datasetName: "ds" });

      const call = mock.assertCalled("POST", "/remember");
      expect(call.body).toContain('name="data"');
      expect(call.body).toContain("hello");
      expect(call.body).not.toBe("[object FormData]");
    } finally {
      global.fetch = originalFetch;
    }
  });

  it("remember sends chunk_size only when chunkSize is set (#428)", async () => {
    // The server's form default is 4096 tokens, which can exceed the embedding
    // model's input limit; unset must still leave that default alone.
    const files = [{ filePath: "MEMORY.md", data: "hello" }];
    await localClient().remember({ files, datasetName: "ds", chunkSize: 1200 });
    const body = mock.assertCalled("POST", "/remember").body;
    expect(body).toContain('name="chunk_size"');
    expect(body).toMatch(/name="chunk_size"\r\n\r\n1200\r\n/);

    mock.reset();
    await localClient().remember({ files, datasetName: "ds" });
    expect(mock.assertCalled("POST", "/remember").body).not.toContain('name="chunk_size"');
  });

  it("remember resolves dataId for Windows-style file paths", async () => {
    mock.setResponse("POST", "/remember", {
      datasetId: "ds-1",
      items: [
        {
          id: "data-win-1",
          name: "memory_2026-10-02-md",
        },
      ],
    });

    const result = await localClient().remember({
      files: [
        {
          filePath: "memory\\2026-10-02.md",
          data: "hello from Windows",
        },
      ],
      datasetName: "ds",
    });

    expect(result.items).toEqual([
      {
        filePath: "memory\\2026-10-02.md",
        uploadName: "memory_2026-10-02-md",
        dataId: "data-win-1",
      },
    ]);
  });
  it("health reads the status field", async () => {
    await expect(localClient().health()).resolves.toEqual({ status: "ok" });
  });

  it("listDatasets returns id/name pairs", async () => {
    mock.setResponse("GET", "/datasets", [
      { id: "a", name: "one" },
      { id: "b", name: "two" },
    ]);
    await expect(localClient().listDatasets()).resolves.toEqual([
      { id: "a", name: "one" },
      { id: "b", name: "two" },
    ]);
  });
});

describe("forget-tool server calls", () => {
  it("listDatasetData maps the camelCased DataDTO and tolerates snake_case", async () => {
    mock.forceResponse("GET", "/datasets/ds-1/data", 200, [
      { id: "d1", name: "sess.txt", createdAt: "2026-08-20T10:00:00Z", mimeType: "text/plain", datasetId: "ds-1", externalMetadata: { session_id: "s-1" } },
      { id: "d2", name: "old.txt", created_at: "2026-08-01T00:00:00Z", dataset_id: "ds-1" },
      { name: "no-id" },
    ], true);

    const items = await localClient().listDatasetData("ds-1");
    expect(items).toEqual([
      { id: "d1", name: "sess.txt", datasetId: "ds-1", createdAt: "2026-08-20T10:00:00Z", mimeType: "text/plain", externalMetadata: { session_id: "s-1" } },
      { id: "d2", name: "old.txt", datasetId: "ds-1", createdAt: "2026-08-01T00:00:00Z" },
    ]);
    expect(mock.calls.map((c) => c.rawPath)).toEqual(["/api/v1/datasets/ds-1/data"]);
  });

  it("readRawData fetches the raw route as text and honours maxChars", async () => {
    mock.forceResponse("GET", "/datasets/ds-1/data/d1/raw", 200, "Session ID: s-1\nhello world", true);
    const text = await localClient().readRawData("ds-1", "d1", 20);
    // The mock always JSON-encodes bodies, so the text arrives quoted; what
    // matters here is the route, the text parser, and the cap.
    expect(text).toHaveLength(20);
    expect(text).toContain("Session ID: s-1");
    expect(mock.calls.map((c) => c.rawPath)).toEqual(["/api/v1/datasets/ds-1/data/d1/raw"]);
  });

  it("forget by datasetId sends dataset_id + data_id (never the name), one document only", async () => {
    const result = await localClient().forget({ datasetId: "ds-1", dataId: "d1" });
    expect(result).toEqual({ datasetId: "ds-1", dataId: "d1", deleted: true });
    const call = mock.assertCalled("POST", "/forget");
    expect(call.json).toEqual({ dataset_id: "ds-1", data_id: "d1" });
  });
});

describe("cognee 1.6.3 request hygiene", () => {
  it("never sends a blank node_set entry (cognee >= 1.6.3 answers it with 400)", async () => {
    await localClient().remember({ files: [{ filePath: "memory/a.md", data: "x" }], datasetName: "ds", nodeSet: ["user_context", "", "  "] });
    const body = mock.assertCalled("POST", "/remember").body;
    expect(body.match(/name="node_set"/g)).toHaveLength(1);
    expect(body).toContain("user_context");
  });

  it("omits search_type only when the caller leaves it unset (the session_context guidance request)", async () => {
    await localClient().recall({ queryText: "q", searchPrompt: "", datasetIds: ["ds-1"], scope: ["session_context"], sessionId: "s" });
    expect(mock.assertCalled("POST", "/recall").json).not.toHaveProperty("search_type");
  });

  it("surfaces the HTTP status of a failed request", async () => {
    mock.forceResponse("POST", "/improve", 402, { error: "budget exhausted" });
    await expect(localClient().improve({ datasetName: "ds" })).rejects.toMatchObject({ name: "CogneeRequestError", status: 402 });
  });
});

describe("recap endpoints", () => {
  it("lists sessions with range and paging, and reads an unknown session as null", async () => {
    mock.setResponse("GET", "/sessions", { sessions: [], has_more: false });
    const api = localClient().recapApi();
    await api.listSessions({ range: "7d", limit: 200, offset: 0 });
    expect(mock.assertCalled("GET", "/sessions").query).toEqual({ range: "7d", limit: "200", offset: "0" });
    await expect(api.getSession("open_claw_missing")).resolves.toBeNull();
  });

  it("reads raw data as text and recalls the graph without a session id", async () => {
    const api = localClient().recapApi();
    await api.recallGraph({ query: "deploys", datasetIds: ["ds-1"], topK: 12, timeoutMs: 5_000 });
    const body = mock.assertCalled("POST", "/recall").json as Record<string, unknown>;
    expect(body).toMatchObject({ query: "deploys", top_k: 12, scope: ["graph"], only_context: true, dataset_ids: ["ds-1"] });
    expect(body).not.toHaveProperty("session_id");
  });
});
