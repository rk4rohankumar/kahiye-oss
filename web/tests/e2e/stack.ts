import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import { randomBytes } from "node:crypto";
import { closeSync, existsSync, mkdirSync, openSync, readFileSync, unlinkSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { request, type APIRequestContext } from "@playwright/test";

export const WEB_DIR = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
export const RESULTS = resolve(WEB_DIR, "test-results");
export const STACK_FILE = resolve(RESULTS, "stack.json");
export const API_LOG = resolve(RESULTS, "api.log");
export const ENGINE_LOG = resolve(RESULTS, "engine.log");
export const FAKE_MIC = resolve(RESULTS, "fake-mic.wav");
export const STATE = { admin: resolve(RESULTS, "admin.json"), owner: resolve(RESULTS, "owner.json"), zeta: resolve(RESULTS, "zeta-owner.json") };
const SERVER_DIR = resolve(WEB_DIR, "../server");
const COMPOSE_FILE = resolve(WEB_DIR, "../compose.dev.yml");

/** The owner's dev stack; the harness never binds or calls these. */
export const REFUSED_PORTS = new Set([55432, 9000, 9001, 8000, 8101, 3000]);

export type Stack = { project: string; apiUrl: string; engineUrl: string; webUrl: string; env: Record<string, string>; pids: number[] };

export const ADMIN = { email: "admin@example.test", password: "Platform staff pass 42" };
export const OWNER = { email: "owner@example.test", password: "Tenant lead pass 42" };
export const TENANT = "acme";
/** Owner of the second tenant, whose personal-data gate stays off. */
export const ZETA_OWNER = { email: "zeta-owner@example.test", password: "Zeta lead pass 42" };

async function freePort(taken: Set<number>): Promise<number> {
  for (;;) {
    const port = await new Promise<number>((done, fail) => {
      const server = createServer();
      server.once("error", fail);
      server.listen(0, "127.0.0.1", () => {
        const address = server.address();
        server.close(() => done(typeof address === "object" && address ? address.port : 0));
      });
    });
    if (port && !REFUSED_PORTS.has(port) && !taken.has(port)) {
      taken.add(port);
      return port;
    }
  }
}

const key32 = () => randomBytes(32).toString("base64");

/** The parent environment without any KAHIYE_* or AWS_* variable, so nothing from the owner's shell leaks in. */
function cleanEnv(): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(process.env)) if (v !== undefined && !k.startsWith("KAHIYE_") && !k.startsWith("AWS_")) out[k] = v;
  return out;
}

function run(cmd: string, args: string[], env: Record<string, string>, cwd = WEB_DIR): string {
  const result = spawnSync(cmd, args, { cwd, env: env as NodeJS.ProcessEnv, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
  if (result.status !== 0) throw new Error(`${cmd} ${args.join(" ")} failed (${result.status}):\n${result.stdout}\n${result.stderr}`);
  return result.stdout;
}

export function compose(project: string, env: Record<string, string>, ...args: string[]): string {
  if (!project.startsWith("kahiye-pw-")) throw new Error(`refusing compose project ${project}`);
  return run("docker", ["compose", "-p", project, "-f", COMPOSE_FILE, ...args], env);
}

/** Seeds a number the preview can use; registering one through the api would call the carrier. */
export function seedNumber(env: Record<string, string>, tenantId: string, e164: string): string {
  return run("uv", ["run", "--directory", SERVER_DIR, "python", resolve(WEB_DIR, "tests/e2e/seed_number.py"), tenantId, e164], env).trim();
}

export function kahiye(env: Record<string, string>, ...args: string[]): string {
  return run("uv", ["run", "--directory", SERVER_DIR, "kahiye", ...args], env);
}

function background(cmd: string, args: string[], env: Record<string, string>, log: string, cwd = WEB_DIR): ChildProcess {
  const fd = openSync(log, "a");
  const child = spawn(cmd, args, { cwd, env: env as NodeJS.ProcessEnv, detached: true, stdio: ["ignore", fd, fd] });
  closeSync(fd);
  child.unref();
  return child;
}

async function waitFor(url: string, timeoutMs = 120_000): Promise<void> {
  const until = Date.now() + timeoutMs;
  for (;;) {
    try {
      const response = await fetch(url);
      if (response.ok) return;
    } catch {
      // not up yet
    }
    if (Date.now() > until) throw new Error(`timed out waiting for ${url}`);
    await new Promise((r) => setTimeout(r, 500));
  }
}

function signal(pid: number, sig: NodeJS.Signals | 0): boolean {
  try {
    process.kill(-pid, sig);
    return true;
  } catch {
    return false; // already gone
  }
}

/** SIGTERM each process group, give them `graceMs` to exit (the engine finalises live calls while the database is still up), then SIGKILL. */
async function killAll(pids: number[], graceMs = 10_000) {
  for (const pid of pids) signal(pid, "SIGTERM");
  const until = Date.now() + graceMs;
  while (pids.some((pid) => signal(pid, 0)) && Date.now() < until) await new Promise((r) => setTimeout(r, 100));
  for (const pid of pids) signal(pid, "SIGKILL");
}

export async function startStack(): Promise<Stack> {
  mkdirSync(RESULTS, { recursive: true });
  const taken = new Set<number>();
  const [pg, minio, minioConsole, apiPort, webPort, enginePort] = [
    await freePort(taken),
    await freePort(taken),
    await freePort(taken),
    await freePort(taken),
    await freePort(taken),
    await freePort(taken),
  ] as [number, number, number, number, number, number];
  const project = `kahiye-pw-${randomBytes(4).toString("hex")}`;
  const apiUrl = `http://127.0.0.1:${apiPort}`;
  const engineUrl = `http://127.0.0.1:${enginePort}`;
  const webUrl = `http://localhost:${webPort}`;
  const db = (user: string, name = "kahiye") => `postgresql://${user}:${user}_${randomBytes(6).toString("hex")}@127.0.0.1:${pg}/${name}`;
  const env: Record<string, string> = {
    ...cleanEnv(),
    PYTHONUNBUFFERED: "1",
    AWS_SHARED_CREDENTIALS_FILE: "/dev/null",
    AWS_CONFIG_FILE: "/dev/null",
    AWS_EC2_METADATA_DISABLED: "true",
    DEV_PG_PORT: String(pg),
    DEV_MINIO_PORT: String(minio),
    DEV_MINIO_CONSOLE_PORT: String(minioConsole),
    KAHIYE_ENV: "test",
    KAHIYE_PROVIDER_MODE: "fake",
    KAHIYE_DATABASE_URL: db("app_rw"),
    KAHIYE_AUTH_DATABASE_URL: db("app_auth"),
    KAHIYE_MIGRATE_DATABASE_URL: db("app_owner"),
    KAHIYE_BOOTSTRAP_DATABASE_URL: `postgresql://postgres:postgres@127.0.0.1:${pg}/postgres`,
    KAHIYE_TOKEN_KEY_1: key32(),
    KAHIYE_TOKEN_ACTIVE_KID: "1",
    KAHIYE_PHONE_HMAC_KEY: key32(),
    KAHIYE_CSRF_KEY: key32(),
    KAHIYE_DEV_KMS_KEY: key32(),
    KAHIYE_S3_ENDPOINT_URL: `http://127.0.0.1:${minio}`,
    AWS_ACCESS_KEY_ID: "minioadmin",
    AWS_SECRET_ACCESS_KEY: "minioadmin",
    KAHIYE_BUCKET_RECORDINGS: "kahiye-dev-recordings",
    KAHIYE_BUCKET_EXPORTS: "kahiye-dev-exports",
    KAHIYE_BUCKET_AUDIO_CACHE: "kahiye-dev-audio-cache",
    KAHIYE_BUCKET_FALLBACK: "kahiye-dev-fallback",
    KAHIYE_EMAIL_BACKEND: "console",
    KAHIYE_API_PORT: String(apiPort),
    KAHIYE_API_INTERNAL_URL: apiUrl,
    KAHIYE_APP_ORIGIN: webUrl,
    KAHIYE_ENGINE_PORT: String(enginePort),
    KAHIYE_REPLICA_ID: "pw",
    KAHIYE_WEBRTC_ICE_SERVERS: "none",
  };
  const stack: Stack = { project, apiUrl, engineUrl, webUrl, env, pids: [] };
  writeFileSync(STACK_FILE, JSON.stringify(stack, null, 2), { mode: 0o600 });
  try {
    compose(project, env, "up", "-d", "--wait");
    kahiye(env, "bootstrap-db");
    kahiye(env, "migrate");
    writeFileSync(API_LOG, "");
    const api = background("uv", ["run", "--directory", SERVER_DIR, "kahiye", "serve", "--role", "api"], env, API_LOG);
    stack.pids.push(api.pid!);
    writeFileSync(ENGINE_LOG, "");
    const engine = background("uv", ["run", "--directory", SERVER_DIR, "kahiye", "serve", "--role", "engine"], env, ENGINE_LOG);
    stack.pids.push(engine.pid!);
    writeFileSync(STACK_FILE, JSON.stringify(stack, null, 2), { mode: 0o600 });
    // Built against a dead api address: the proxy must pick up the real one from the runtime env.
    const buildEnv = { ...env, KAHIYE_API_INTERNAL_URL: "http://build-time.invalid" };
    run("yarn", ["build"], buildEnv);
    run("yarn", ["standalone"], buildEnv);
    const webEnv = { ...cleanEnv(), PORT: String(webPort), HOSTNAME: "localhost", KAHIYE_API_INTERNAL_URL: apiUrl };
    const web = background("node", [".next/standalone/server.js"], webEnv, resolve(RESULTS, "web.log"));
    stack.pids.push(web.pid!);
    writeFileSync(STACK_FILE, JSON.stringify(stack, null, 2), { mode: 0o600 });
    await waitFor(`${apiUrl}/live`);
    await waitFor(`${engineUrl}/ready`);
    await waitFor(`${webUrl}/healthz`);
  } catch (err) {
    await stopQuietly(stack);
    throw err;
  }
  return stack;
}

/** Tears down after a failure; a teardown error is logged, never thrown, so the original error surfaces. */
export async function stopQuietly(stack: Stack): Promise<void> {
  try {
    await stopStack(stack);
  } catch (err) {
    console.error(`teardown of ${stack.project} failed:`, err);
  }
}

/** Kills the api, engine and web, removes the compose project, then drops stack.json (its keys die with the stack). */
export async function stopStack(stack: Stack): Promise<void> {
  await killAll(stack.pids);
  compose(stack.project, stack.env, "down", "-v", "--remove-orphans");
  if (existsSync(STACK_FILE)) unlinkSync(STACK_FILE);
}

export function hasStack(): boolean {
  return existsSync(STACK_FILE);
}

export function readStack(): Stack {
  if (!existsSync(STACK_FILE)) throw new Error(`${STACK_FILE} is missing; run yarn e2e first`);
  return JSON.parse(readFileSync(STACK_FILE, "utf8")) as Stack;
}

/** Reads the csrf cookie value out of a Playwright storage state or cookie list. */
export function csrfOf(cookies: { name: string; value: string }[]): string {
  const found = cookies.find((c) => c.name === "kahiye_csrf");
  if (!found) throw new Error("no kahiye_csrf cookie");
  return decodeURIComponent(found.value);
}

/** An API client on the web origin that carries a saved session and its CSRF header on writes. */
export async function apiAs(statePath: string, tenantId?: string): Promise<APIRequestContext> {
  const { webUrl } = readStack();
  const state = JSON.parse(readFileSync(statePath, "utf8")) as { cookies: { name: string; value: string }[] };
  const headers: Record<string, string> = { "X-Kahiye-CSRF": csrfOf(state.cookies) };
  if (tenantId) headers["X-Kahiye-Tenant"] = tenantId;
  return request.newContext({ baseURL: webUrl, storageState: statePath, extraHTTPHeaders: headers });
}

/**
 * Accepts an invite through the API and returns the signed-in context. It starts with no cookies: inside a spec the
 * context would otherwise inherit the spec's storageState, and accepting revokes the session the request carries.
 */
export async function acceptInvite(link: string, displayName: string, password: string): Promise<APIRequestContext> {
  const { webUrl } = readStack();
  const context = await request.newContext({ baseURL: webUrl, storageState: { cookies: [], origins: [] } });
  const token = link.split("/").pop();
  const response = await context.post("/api/v1/auth/invitations/accept", { data: { token, display_name: displayName, password } });
  if (!response.ok()) throw new Error(`accept failed: ${response.status()} ${await response.text()}`);
  return context;
}

export async function tenantIdOf(context: APIRequestContext, slug = TENANT): Promise<string> {
  const me = (await (await context.get("/api/v1/me")).json()) as { memberships: { slug: string; tenant_id: string }[] };
  const found = me.memberships.find((m) => m.slug === slug);
  if (!found) throw new Error(`not a member of ${slug}`);
  return found.tenant_id;
}
