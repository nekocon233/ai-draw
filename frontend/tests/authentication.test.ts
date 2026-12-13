import assert from 'node:assert/strict';
import test from 'node:test';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import type { AxiosError, AxiosInstance, InternalAxiosRequestConfig } from 'axios';
import type { getAccessToken, setAccessToken, watchAccessToken } from '../src/utils/helpers.ts';
import type { wsManager } from '../src/api/websocket.ts';

const bundle = buildSync({
  stdin: {
    contents: `import api from './src/api/client';
      import { AxiosError } from 'axios';
      import { clearAccessToken, getAccessToken, setAccessToken, watchAccessToken } from './src/utils/helpers';
      import { wsManager } from './src/api/websocket';
      globalThis.qa = { api, AxiosError, clearAccessToken, getAccessToken, setAccessToken, watchAccessToken, wsManager };`,
    resolveDir: fileURLToPath(new URL('..', import.meta.url)),
  },
  bundle: true, write: false, format: 'iife', platform: 'browser', external: ['antd'], logLevel: 'silent',
  define: { 'import.meta.env': '{"DEV":false,"PROD":true}' },
}).outputFiles[0].text;

const startTime = 1_000_000;
const day = 86_400_000;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

function token(name: string, expiry: number, issuedAt?: number) {
  const claims = { exp: expiry / 1000, ...(issuedAt === undefined ? {} : { sid: name, iat: issuedAt / 1000 }) };
  return `qa.${btoa(JSON.stringify(claims))}.${name}`;
}

function fixture(refresh?: (token: string) => Promise<string>) {
  let now = startTime;
  let locks = 0;
  let nextTimer = 0;
  const values = new Map<string, string>();
  const timers = new Map<number, { at: number; callback: () => void }>();
  const localStorage = {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  };
  const window = Object.assign(new EventTarget(), {
    location: { protocol: 'https:', host: 'aidraw.test' },
    setTimeout: (callback: () => void, delay: number) => {
      timers.set(++nextTimer, { at: now + delay, callback });
      return nextTimer;
    },
    clearTimeout: (id: number) => timers.delete(id),
  });
  const sockets: TestSocket[] = [];
  class TestSocket {
    static OPEN = 1;
    readyState = 0;
    url: string;
    onclose?: (event: { code: number }) => void;
    constructor(url: string) {
      this.url = url;
      sockets.push(this);
    }
  }
  const sandbox = vm.createContext({
    window, localStorage, Date: { now: () => now }, Event, atob, URL, URLSearchParams,
    WebSocket: TestSocket, console: { log() {}, error() {} },
    require: () => ({ message: { error() {} } }),
  });
  vm.runInContext(bundle, sandbox);
  const qa = sandbox.qa as {
    api: AxiosInstance; AxiosError: typeof AxiosError;
    clearAccessToken: (expectedToken?: string) => boolean;
    getAccessToken: typeof getAccessToken; setAccessToken: typeof setAccessToken;
    watchAccessToken: typeof watchAccessToken; wsManager: typeof wsManager;
  };
  const stop = qa.watchAccessToken(() => { locks++; }, refresh);
  return {
    ...qa, sockets, stop, locks: () => locks,
    login: (name: string, expiry: number, issuedAt?: number) => {
      const value = token(name, expiry, issuedAt);
      qa.setAccessToken(value);
      return value;
    },
    advanceTo: (time: number) => {
      now = time;
      for (const [id, timer] of [...timers]) {
        if (timer.at > time || !timers.delete(id)) continue;
        timer.callback();
      }
    },
    storageEvent: (newValue: string | null) => {
      window.dispatchEvent(Object.assign(new Event('storage'), { storageArea: localStorage, key: 'access_token', newValue }));
    },
  };
}

test('a suspended tab checks the new login when its old expiration timer fires', t => {
  const f = fixture(); t.after(f.stop);
  f.storageEvent(f.login('old', 1_010_000));
  const fresh = f.login('new', 1_020_000);
  f.advanceTo(1_010_000);
  assert.equal(f.getAccessToken(), fresh);
  assert.equal(f.locks(), 0);
  f.storageEvent(null); // The storage event from an earlier removal arrived late.
  assert.equal(f.locks(), 0);
  f.advanceTo(1_020_000);
  assert.equal(f.getAccessToken(), null);
  assert.equal(f.locks(), 1);
});

test('a browser login renews in its final week and retries without clearing it', async t => {
  const requests: string[] = [];
  const refreshedAt = startTime + 23 * day + 60_000;
  const fresh = token('session', refreshedAt + 30 * day, refreshedAt);
  const f = fixture(async value => {
    requests.push(value);
    if (requests.length === 1) throw new Error('offline');
    return fresh;
  });
  t.after(f.stop);
  const original = f.login('session', startTime + 30 * day, startTime);
  f.storageEvent(original);
  f.advanceTo(startTime + 23 * day - 1);
  assert.equal(requests.length, 0);
  f.advanceTo(startTime + 23 * day);
  await tick();
  assert.equal(f.getAccessToken(), original);
  assert.equal(f.locks(), 0);
  f.advanceTo(refreshedAt);
  await tick();
  assert.deepEqual(requests, [original, original]);
  assert.equal(f.getAccessToken(), fresh);
});

test('a legacy login renews immediately and a late result cannot undo logout', async t => {
  let respond!: (token: string) => void;
  const requests: string[] = [];
  const f = fixture(value => {
    requests.push(value);
    return new Promise(resolve => { respond = resolve; });
  });
  t.after(f.stop);
  const legacy = f.login('legacy', startTime + 7 * day);
  f.storageEvent(legacy);
  assert.deepEqual(requests, [legacy]);
  f.clearAccessToken();
  respond(token('session', startTime + 30 * day, startTime));
  await tick();
  assert.equal(f.getAccessToken(), null);
  assert.equal(f.locks(), 1);
});

test('a late HTTP 401 only clears the login used by that request', async t => {
  const f = fixture(); t.after(f.stop);
  f.login('old', 1_010_000);
  let sendResponse!: (config: InternalAxiosRequestConfig) => void;
  const started = new Promise<InternalAxiosRequestConfig>(resolve => { sendResponse = resolve; });
  f.api.defaults.adapter = config => new Promise((_resolve, reject) => {
    sendResponse(config);
    deliver401 = () => reject(new f.AxiosError('Unauthorized', 'ERR_BAD_REQUEST', config, undefined, {
      config, data: { detail: '无效的认证凭据' }, status: 401, statusText: 'Unauthorized', headers: {},
    }));
  });
  let deliver401!: () => void;
  const request = assert.rejects(f.api.get('/config/user'));
  const sent = await started;
  const fresh = f.login('new', 1_020_000);
  assert.notEqual(sent.headers.get('Authorization'), `Bearer ${fresh}`);
  deliver401();
  await request;
  assert.equal(f.getAccessToken(), fresh);
  assert.equal(f.locks(), 0);
});

test('a WebSocket closed for an earlier login reconnects with the current login', t => {
  const f = fixture(); t.after(f.stop);
  f.login('old', 1_010_000);
  f.wsManager.connect();
  const fresh = f.login('new', 1_020_000);
  f.sockets[0].onclose?.({ code: 1008 });
  assert.equal(f.getAccessToken(), fresh);
  assert.equal(f.locks(), 0);
  f.advanceTo(1_002_000);
  assert.equal(new URL(f.sockets[1].url).searchParams.get('token'), fresh);
  f.sockets[1].onclose?.({ code: 1008 });
  assert.equal(f.getAccessToken(), null);
  assert.equal(f.locks(), 1);
});
