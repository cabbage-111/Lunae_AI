// ========= Copyright 2025-2026 @ Eigent.ai All Rights Reserved. =========
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.
// ========= Copyright 2025-2026 @ Eigent.ai All Rights Reserved. =========

import { resolveEventStreamFetch } from '@/api/brainStreamRelay';
import { showStorageToast } from '@/components/Toast/storageToast';
import { createHost } from '@/host/createHost';
import { getAccountEnvironmentKey } from '@/lib/authEnvironment';
import {
  clearLocalControlToken,
  getLocalControlToken,
} from '@/lib/localControlCredential';
import { reportError } from '@/lib/notifyError';
import { sanitizeResponseError } from '@/lib/responseError';
import { getAuthStore } from '@/store/authStore';
import {
  getConnectionConfig,
  setConnectionConfig,
} from '@/store/connectionStore';
import { setUsageAccount } from '@/store/usageNoticeStore';
import {
  EventSourceMessage,
  fetchEventSource,
} from '@microsoft/fetch-event-source';
import i18next from 'i18next';

const defaultHeaders = {
  'Content-Type': 'application/json',
};
const LOCAL_CONTROL_CAPABILITY_HEADER = 'X-Eigent-Local-Capability';
// Browser counterpart of the capability: a signed, expiring token the Brain
// prints at startup (see `app/auth/local_browser.py`). Cloud never sees it,
// because only `Authorization` reaches the sync middleware.
const LOCAL_CONTROL_TOKEN_HEADER = 'X-Eigent-Local-Control';
let localControlCapabilityPromise: Promise<string> | null = null;

/**
 * Dev-only capability bridge for the local closed loop.
 *
 * A Brain started outside Electron has no IPC channel to hand the renderer its
 * per-process capability, so a `dev:web` run can share the same secret through
 * the Vite env instead. It is only read in development builds: a packaged app
 * must always use the Electron-issued capability.
 */
function getDevLocalControlCapability(): string {
  if (!import.meta.env.DEV) return '';
  const capability = import.meta.env.VITE_LOCAL_CONTROL_CAPABILITY;
  return typeof capability === 'string' ? capability.trim() : '';
}

export async function getLocalControlCapability(): Promise<string> {
  const api = createHost().electronAPI;
  if (!api?.getLocalControlCapability) {
    return getDevLocalControlCapability();
  }
  if (!localControlCapabilityPromise) {
    localControlCapabilityPromise = Promise.resolve(
      api.getLocalControlCapability()
    ).then(
      (token) => {
        if (!token) {
          localControlCapabilityPromise = null;
        }
        return token || '';
      },
      () => {
        localControlCapabilityPromise = null;
        return '';
      }
    );
  }
  return localControlCapabilityPromise;
}

export function getDefaultBrainEndpoint(): string {
  const envEndpoint = import.meta.env.VITE_BRAIN_ENDPOINT;
  if (envEndpoint && typeof envEndpoint === 'string') {
    return envEndpoint.replace(/\/$/, '');
  }
  if (import.meta.env.DEV) {
    return 'http://localhost:5001';
  }
  return '';
}

function persistSessionIdFromResponse(response: Response): void {
  const sessionId = response.headers.get('x-session-id');
  if (!sessionId) {
    return;
  }
  const current = getConnectionConfig().sessionId;
  if (current !== sessionId) {
    setConnectionConfig({ sessionId });
  }
}

function shouldAttachAuthHeader(url: string): boolean {
  // This runs before getBaseURL() prefixes Brain-relative paths. Relative
  // routes are our Brain calls and should carry auth; absolute URLs may point
  // at third-party targets and must not receive the user's token.
  return !url.includes('http://') && !url.includes('https://');
}

async function buildBrainHeaders(
  url: string,
  customHeaders: Record<string, string> = {},
  includeContentType = true
): Promise<Record<string, string>> {
  const { token, user_id } = getAuthStore();
  const conn = getConnectionConfig();
  const headers: Record<string, string> = {
    ...(includeContentType ? defaultHeaders : {}),
    'X-Channel': conn.channel,
    ...customHeaders,
  };
  if (conn.sessionId) {
    headers['X-Session-ID'] = conn.sessionId;
  }
  if (token && shouldAttachAuthHeader(url)) {
    headers['Authorization'] = `Bearer ${token}`;
  }
  if (shouldAttachAuthHeader(url)) {
    const localControlCapability = await getLocalControlCapability();
    if (localControlCapability) {
      headers[LOCAL_CONTROL_CAPABILITY_HEADER] = localControlCapability;
    }
    // Electron answers with a capability; a browser tab only has the paired
    // token. Sending both is harmless: the Brain accepts either credential.
    const localControlToken = getLocalControlToken();
    if (localControlToken) {
      headers[LOCAL_CONTROL_TOKEN_HEADER] = localControlToken;
    }
  }
  if (user_id != null) {
    headers['X-User-ID'] = String(user_id);
  }
  return headers;
}

/** Reset cached baseUrl (e.g. when backend restarts). */
export function resetBaseURL(): void {
  setConnectionConfig({ brainEndpoint: '' });
}

export async function getBaseURL(beforeResolve?: () => void) {
  const cfg = getConnectionConfig();
  if (cfg.brainEndpoint) {
    return cfg.brainEndpoint.replace(/\/$/, '');
  }
  // Electron: get port from IPC
  const port = await createHost().ipcRenderer?.invoke('get-backend-port');
  beforeResolve?.();
  if (port && port > 0) {
    const resolved = `http://localhost:${port}`;
    setConnectionConfig({ brainEndpoint: resolved });
    return resolved;
  }
  // Pure Web: use VITE_BRAIN_ENDPOINT (dev default http://localhost:5001)
  const envEndpoint = getDefaultBrainEndpoint();
  if (envEndpoint && typeof envEndpoint === 'string') {
    const resolved = envEndpoint.replace(/\/$/, ''); // trim trailing slash
    setConnectionConfig({ brainEndpoint: resolved });
    return resolved;
  }
  return '';
}

export type FetchRequestOptions = {
  /** Optional lifetime fence for bounded control receipts. */
  assertCurrent?: () => void;
  signal?: AbortSignal;
  expectedAccountKey?: string;
  /**
   * Revalidate mutable admission context after asynchronous header lookup.
   * Runs synchronously, at most once, immediately before `fetch`, so callers
   * may also use it to mark that the request is being sent.
   */
  beforeRequest?: () => void;
};

function assertRequestAccount(options: FetchRequestOptions): void {
  if (options.signal?.aborted)
    throw new DOMException('Request owner left', 'AbortError');
  if (
    options.expectedAccountKey !== undefined &&
    options.expectedAccountKey !== getAccountEnvironmentKey(getAuthStore())
  )
    throw new Error('Request account changed before delivery');
}

async function accountResponse<T>(
  request: Promise<T>,
  options: FetchRequestOptions
): Promise<T> {
  const result = await request;
  assertRequestAccount(options);
  if (options.signal?.aborted)
    throw new DOMException('Request owner left', 'AbortError');
  return result;
}

/** Tag only fetch transport rejection, never HTTP or response parsing errors. */
async function fetchBrainResponse(url: string, options: RequestInit) {
  try {
    return await fetch(url, options);
  } catch (error) {
    if (error instanceof TypeError) {
      throw Object.assign(new Error('Brain is unreachable', { cause: error }), {
        code: 'BRAIN_UNREACHABLE',
      });
    }
    throw error;
  }
}

async function fetchRequest(
  method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE',
  url: string,
  data?: Record<string, any>,
  customHeaders: Record<string, string> = {},
  requestOptions: FetchRequestOptions = {}
): Promise<any> {
  // The renderer caches the Brain address on first use. When Brain comes back
  // on a different port, every later call fails at the transport layer and
  // surfaces as "Brain is unreachable" until the whole page is reloaded. One
  // fresh lookup is enough to recover; a second failure is a real outage.
  const usedCachedEndpoint = Boolean(getConnectionConfig().brainEndpoint);
  try {
    return await sendBrainRequest(
      method,
      url,
      data,
      customHeaders,
      requestOptions,
      true
    );
  } catch (error: any) {
    if (!usedCachedEndpoint || error?.code !== 'BRAIN_UNREACHABLE') throw error;
    resetBaseURL();
    // The first attempt never reached Brain, so the request fence already ran;
    // running it twice would look like a duplicate send to its callers.
    return sendBrainRequest(
      method,
      url,
      data,
      customHeaders,
      requestOptions,
      false
    );
  }
}

async function sendBrainRequest(
  method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE',
  url: string,
  data: Record<string, any> | undefined,
  customHeaders: Record<string, string>,
  requestOptions: FetchRequestOptions,
  markSent: boolean
): Promise<any> {
  const baseURL = await getBaseURL(requestOptions.assertCurrent);
  const fullUrl = `${baseURL}${url}`;
  assertRequestAccount(requestOptions);
  const headers = await buildBrainHeaders(url, customHeaders);
  assertRequestAccount(requestOptions);
  if (markSent) requestOptions.beforeRequest?.();

  const options: RequestInit = {
    method,
    headers,
    signal: requestOptions.signal,
  };

  if (method === 'GET') {
    const queryParams = new URLSearchParams();
    Object.entries(data ?? {}).forEach(([key, value]) => {
      const values = Array.isArray(value) ? value : [value];
      values.forEach((item) => {
        if (item !== undefined && item !== null) {
          queryParams.append(key, String(item));
        }
      });
    });
    const query = queryParams.size > 0 ? `?${queryParams.toString()}` : '';
    return accountResponse(
      handleResponse(
        fetchBrainResponse(fullUrl + query, options),
        data,
        requestOptions
      ),
      requestOptions
    );
  }

  if (data) {
    options.body = JSON.stringify(data);
  }

  return accountResponse(
    handleResponse(fetchBrainResponse(fullUrl, options), data, requestOptions),
    requestOptions
  );
}

async function handleResponse(
  responsePromise: Promise<Response>,
  requestData?: Record<string, any>,
  requestOptions: FetchRequestOptions = {}
): Promise<any> {
  const auth = getAuthStore();
  const requestAccount =
    auth.token && auth.user_id != null ? String(auth.user_id) : null;
  setUsageAccount(requestAccount);
  try {
    const res = await responsePromise;
    assertRequestAccount(requestOptions);
    requestOptions.assertCurrent?.();
    persistSessionIdFromResponse(res);
    if (res.status === 204) {
      return { code: 0, text: '' };
    }
    if (res.status === 304) {
      return { code: 0, not_modified: true };
    }

    const contentType = res.headers.get('content-type') || '';
    if (!contentType.includes('application/json')) {
      if (!res.ok) {
        const detail = await res.text().catch(() => '');
        const msg = detail?.trim() || `HTTP ${res.status}`;
        const err = new Error(msg);
        (err as any).status = res.status;
        (err as any).response = res;
        throw err;
      }
      if (res.body) {
        return {
          isStream: true,
          body: res.body,
          reader: res.body.getReader(),
        };
      }
      return null;
    }
    const resData = await res.json();
    assertRequestAccount(requestOptions);
    requestOptions.assertCurrent?.();
    if (!resData) {
      return null;
    }
    const { code, text } = resData;
    // showCreditsToast()
    if (code === 1 || code === 300) {
      return resData;
    }

    if (String(code) === '20' || String(code) === '22') {
      reportError(resData, { modelType: 'cloud' }, requestAccount);
      return resData;
    }

    if (code === 21) {
      showStorageToast();
      return resData;
    }

    if (code === 13) {
      // Local deployments hand out a one-week access token with no refresh
      // endpoint, and the auth state is persisted, so an aged session reaches
      // every surface as a raw "Could not validate credentials" banner with
      // empty lists. Tag the failure so `proxyFetchRequest` can mint a fresh
      // local session and retry once instead of leaving the UI half-dead.
      const err: any = new Error(text);
      err.code = 13;
      throw err;
    }

    if (!res.ok) {
      const detail = resData?.detail;
      const detailMessage = Array.isArray(detail)
        ? detail[0]
        : typeof detail === 'string'
          ? detail
          : null;
      const objectMessage =
        detail && typeof detail === 'object'
          ? detail.message || detail.code || JSON.stringify(detail)
          : null;
      const msg =
        detailMessage ||
        objectMessage ||
        resData?.message ||
        `HTTP ${res.status}`;
      const err: any = new Error(
        typeof msg === 'string' ? msg : JSON.stringify(msg)
      );
      err.status = res.status;
      err.response = {
        data: resData,
        status: res.status,
        headers: res.headers,
      };
      throw err;
    }

    return resData;
  } catch (err: any) {
    assertRequestAccount(requestOptions);
    requestOptions.assertCurrent?.();
    if (err?.name === 'AbortError') {
      throw err;
    }

    const reason = reportError(
      err,
      { modelType: requestData?.api_url === 'cloud' ? 'cloud' : undefined },
      requestAccount
    );
    err = sanitizeResponseError(err, reason);

    console.error('[fetch error]:', err);

    if (err?.response?.status === 401) {
      // A rejected local control token only recovers by pairing again, so drop
      // it rather than leaving the app stuck on the same toast forever.
      if (
        err?.response?.data?.detail?.code === 'brain_auth_required_for_control'
      ) {
        clearLocalControlToken();
      }
      // const { logout } = getAuthStore()
      // logout()
      // window.location.href = '#/login'
    }

    throw err;
  }
}

// Encapsulate common methods
export const fetchGet = (
  url: string,
  params?: any,
  headers?: any,
  options?: FetchRequestOptions
) => fetchRequest('GET', url, params, headers, options);

/** GET a bounded binary payload from Brain without converting it to a stream. */
export async function fetchGetBlob(
  url: string,
  params?: Record<string, unknown>,
  options: FetchRequestOptions = {}
): Promise<Blob> {
  const baseURL = await getBaseURL();
  const queryParams = new URLSearchParams();
  Object.entries(params ?? {}).forEach(([key, value]) => {
    const values = Array.isArray(value) ? value : [value];
    values.forEach((item) => {
      if (item !== undefined && item !== null) {
        queryParams.append(key, String(item));
      }
    });
  });
  const query = queryParams.size > 0 ? `?${queryParams.toString()}` : '';
  assertRequestAccount(options);
  const headers = await buildBrainHeaders(url, { Accept: '*/*' }, false);
  assertRequestAccount(options);
  const response = await fetch(`${baseURL}${url}${query}`, {
    method: 'GET',
    headers,
    signal: options.signal,
  });
  assertRequestAccount(options);
  persistSessionIdFromResponse(response);
  if (!response.ok) {
    const contentType = response.headers.get('content-type') || '';
    let message = `HTTP ${response.status}`;
    if (contentType.includes('application/json')) {
      const body = await response.json().catch(() => null);
      const detail = body?.detail;
      message =
        (typeof detail === 'string' && detail) || body?.message || message;
    } else {
      const detail = await response.text().catch(() => '');
      if (detail.trim()) message = detail.trim();
    }
    const error = new Error(message) as Error & {
      status?: number;
      response?: Response;
    };
    error.status = response.status;
    error.response = response;
    throw error;
  }
  return accountResponse(response.blob(), options);
}

export const fetchPost = (
  url: string,
  data?: any,
  headers?: any,
  options?: FetchRequestOptions
) => fetchRequest('POST', url, data, headers, options);

export const fetchPut = (
  url: string,
  data?: any,
  headers?: any,
  options?: FetchRequestOptions
) => fetchRequest('PUT', url, data, headers, options);

export const fetchPatch = (url: string, data?: any, headers?: any) =>
  fetchRequest('PATCH', url, data, headers);

export const fetchDelete = (
  url: string,
  data?: any,
  headers?: any,
  options?: FetchRequestOptions
) => fetchRequest('DELETE', url, data, headers, options);

/** POST FormData to Brain base URL (for file uploads). */
export async function fetchPostForm(
  url: string,
  formData: FormData,
  customHeaders: Record<string, string> = {}
): Promise<any> {
  const baseURL = await getBaseURL();
  const fullUrl = `${baseURL}${url}`;
  const headers = await buildBrainHeaders(url, customHeaders, false);
  return handleResponse(
    fetch(fullUrl, { method: 'POST', headers, body: formData })
  );
}

export async function uploadFileToBrain(file: globalThis.File): Promise<{
  file_id: string;
  filename: string;
  size: number;
}> {
  const formData = new FormData();
  formData.append('file', file);
  return fetchPostForm('/files', formData);
}

export interface SSETransportOptions {
  url: string;
  method?: 'GET' | 'POST';
  body?: Record<string, any> | string;
  signal?: AbortSignal;
  expectedAccountKey?: string;
  extraHeaders?: Record<string, string>;
  openWhenHidden?: boolean;
  /** Runs before every delivery, including the SSE library's own retries. */
  beforeRequest?: () => void;
  onmessage: (event: EventSourceMessage) => void | Promise<void>;
  onopen?: (response: Response) => void | Promise<void>;
  onerror?: (err: any) => number | null | undefined | void;
  onclose?: () => void;
}

export async function sseTransport(
  options: SSETransportOptions
): Promise<void> {
  const baseURL = await getBaseURL();
  const fullUrl =
    options.url.startsWith('http://') || options.url.startsWith('https://')
      ? options.url
      : `${baseURL}${options.url}`;

  assertRequestAccount(options);
  const headers = await buildBrainHeaders(options.url, options.extraHeaders);
  assertRequestAccount(options);
  const body =
    typeof options.body === 'string'
      ? options.body
      : options.body
        ? JSON.stringify(options.body)
        : undefined;
  const method = options.method || 'POST';

  // Long-lived streams must not hold the renderer's per-host connections:
  // in Electron, Brain event streams are relayed by the main process.
  const requestFetch = await resolveEventStreamFetch(
    fullUrl,
    method,
    window.fetch
  );
  assertRequestAccount(options);
  let guardRejected = false;
  let guardError: unknown;
  await fetchEventSource(fullUrl, {
    method,
    openWhenHidden: options.openWhenHidden ?? true,
    signal: options.signal,
    headers,
    body,
    fetch:
      options.beforeRequest || options.expectedAccountKey
        ? (input, init) => {
            if (guardRejected) throw guardError;
            try {
              assertRequestAccount(options);
              options.beforeRequest?.();
            } catch (error) {
              guardRejected = true;
              guardError = error;
              throw error;
            }
            return requestFetch(input, init);
          }
        : requestFetch,
    onmessage(event) {
      assertRequestAccount(options);
      if (!options.signal?.aborted) return options.onmessage(event);
    },
    async onopen(response) {
      assertRequestAccount(options);
      persistSessionIdFromResponse(response);
      if (options.onopen) {
        await options.onopen(response);
      }
    },
    onerror(error) {
      // Admission failures must never enter the network retry policy.
      if (guardRejected) throw guardError;
      assertRequestAccount(options);
      return options.onerror?.(error);
    },
    onclose() {
      assertRequestAccount(options);
      options.onclose?.();
    },
  });
  // Caller cleanup inside the guard can abort the input signal. The library
  // resolves on abort; preserve the admission error instead of reporting success.
  if (guardRejected) throw guardError;
}

// =============== porxy ===============

// get proxy base URL
export async function getProxyBaseURL() {
  const isDev = import.meta.env.DEV;

  if (isDev) {
    // Use empty base so request goes to same origin; Vite proxy forwards /api to VITE_PROXY_URL
    // This avoids CORS when running dev:web (browser at 5173, server at 3001)
    return '';
  } else {
    const useLocalProxy = import.meta.env.VITE_USE_LOCAL_PROXY === 'true';
    const proxyUrl = import.meta.env.VITE_PROXY_URL;
    const baseUrl =
      !useLocalProxy && proxyUrl
        ? proxyUrl
        : import.meta.env.VITE_BASE_URL || proxyUrl;
    if (!baseUrl) {
      throw new Error('VITE_BASE_URL or VITE_PROXY_URL not configured');
    }
    return String(baseUrl).replace(/\/$/, '');
  }
}

/**
 * Silent session renewal after the API answers `code 13`.
 *
 * The access token lives one week and nothing renews it, so an aged session
 * used to surface as a raw "Could not validate credentials" banner on every
 * screen while the stale token stayed persisted. Recovery has two layers:
 *
 *  1. exchange the stored 30-day refresh token at `/v1/user/refresh`, then
 *  2. fall back to `auto-login`, which only a local deployment exposes and
 *     always succeeds for the machine owner.
 *
 * Coalesced through a single in-flight promise so a burst of failing requests
 * renews the session once instead of racing.
 */
let sessionRecovery: Promise<boolean> | null = null;

function renewalHeaders(): Record<string, string> {
  const headers: Record<string, string> = { ...defaultHeaders };
  if (import.meta.env.DEV) {
    const targetUrl = import.meta.env.VITE_BASE_URL;
    if (targetUrl) {
      headers['X-Proxy-Target'] = targetUrl;
    }
  }
  return headers;
}

/**
 * The API answers failures with HTTP 200 and `{ code, text }`, so a transport
 * check is not enough to tell a renewal from a rejection.
 */
function isApiFailure(payload: any): boolean {
  return (
    !payload ||
    typeof payload !== 'object' ||
    (typeof payload.code === 'number' && payload.code !== 0) ||
    (typeof payload.code === 'string' && payload.code !== '0') ||
    typeof payload.text === 'string'
  );
}

async function postAuthEndpoint(
  path: string,
  body: Record<string, unknown>
): Promise<any | null> {
  try {
    const baseURL = await getProxyBaseURL();
    const res = await fetch(`${baseURL}${path}`, {
      method: 'POST',
      headers: renewalHeaders(),
      body: JSON.stringify(body),
    });
    if (!res.ok) return null;
    const payload = await res.json().catch(() => null);
    return isApiFailure(payload) ? null : payload;
  } catch {
    return null;
  }
}

type RenewedSession = {
  token: string;
  refresh_token: string | null;
  email: string | null;
};

function readRenewedSession(
  payload: any,
  previousRefreshToken: string | null
): RenewedSession | null {
  // `/refresh` answers `access_token`, `/auto-login` answers `token`.
  const token =
    typeof payload?.access_token === 'string' && payload.access_token
      ? payload.access_token
      : typeof payload?.token === 'string' && payload.token
        ? payload.token
        : '';
  if (!token) return null;
  const refreshToken =
    typeof payload.refresh_token === 'string' && payload.refresh_token
      ? payload.refresh_token
      : previousRefreshToken;
  return {
    token,
    refresh_token: refreshToken,
    email: typeof payload.email === 'string' ? payload.email : null,
  };
}

async function renewStoredSession(): Promise<RenewedSession | null> {
  const { refresh_token } = getAuthStore();
  if (!refresh_token) return null;
  const payload = await postAuthEndpoint('/api/v1/user/refresh', {
    refresh_token,
  });
  return readRenewedSession(payload, refresh_token);
}

async function renewLocalSession(): Promise<RenewedSession | null> {
  if (import.meta.env.VITE_USE_LOCAL_PROXY !== 'true') return null;
  const payload = await postAuthEndpoint('/api/v1/user/auto-login', {});
  return readRenewedSession(payload, null);
}

async function recoverSession(error: any): Promise<boolean> {
  if (error?.code !== 13) return false;
  return renewAndStore();
}

async function renewAndStore(): Promise<boolean> {
  if (sessionRecovery) return sessionRecovery;

  sessionRecovery = (async () => {
    try {
      const auth = getAuthStore();
      const renewed =
        (await renewStoredSession()) ?? (await renewLocalSession());
      if (!renewed) return false;
      auth.setAuth({
        token: renewed.token,
        refresh_token: renewed.refresh_token,
        username: auth.username ?? '',
        email: renewed.email ?? auth.email ?? '',
      });
      return true;
    } catch {
      return false;
    } finally {
      // Allow a later expiry to renew again, but never in a tight loop.
      setTimeout(() => {
        sessionRecovery = null;
      }, 2000);
    }
  })();

  return sessionRecovery;
}

/** Seconds of validity left in a JWT, or 0 when the payload is unreadable. */
function tokenSecondsRemaining(token: string): number {
  const encoded = token.split('.')[1];
  if (!encoded) return 0;
  try {
    const json = JSON.parse(
      atob(encoded.replace(/-/g, '+').replace(/_/g, '/'))
    );
    const exp = typeof json?.exp === 'number' ? json.exp : 0;
    if (!exp) return 0;
    return exp - Date.now() / 1000;
  } catch {
    return 0;
  }
}

/**
 * Renew a session that is close to expiry before anything depends on it.
 *
 * Retrying a rejected request covers plain API calls, but a chat stream or a
 * long MCP tool call that starts on a nearly expired token dies mid-flight
 * with no chance to retry. Called once per boot; silent on failure because
 * `recoverSession` still handles a late rejection.
 */
export async function ensureFreshSession(
  renewWindowSeconds = 2 * 24 * 60 * 60
): Promise<void> {
  const { token } = getAuthStore();
  if (!token) return;
  const remaining = tokenSecondsRemaining(token);
  if (remaining > renewWindowSeconds) return;
  await renewAndStore();
}

async function proxyFetchRequest(
  method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE',
  url: string,
  data?: Record<string, any>,
  customHeaders: Record<string, string> = {},
  requestOptions: FetchRequestOptions = {}
): Promise<any> {
  const baseURL = await getProxyBaseURL();
  const fullUrl = `${baseURL}${url}`;
  assertRequestAccount(requestOptions);

  const buildHeaders = (token: string | null) => {
    const headers: Record<string, string> = {
      ...defaultHeaders,
      ...customHeaders,
    };

    if (!url.includes('http://') && !url.includes('https://') && token) {
      headers['Authorization'] = `Bearer ${token}`;
    }

    if (import.meta.env.DEV) {
      const targetUrl = import.meta.env.VITE_BASE_URL;
      if (targetUrl) {
        headers['X-Proxy-Target'] = targetUrl;
      }
    }

    return headers;
  };

  const issue = (token: string | null) => {
    requestOptions.beforeRequest?.();
    const options: RequestInit = {
      method,
      headers: buildHeaders(token),
      signal: requestOptions.signal,
    };

    if (method === 'GET') {
      const query = data
        ? '?' +
          Object.entries(data)
            .map(
              ([key, val]) =>
                `${encodeURIComponent(key)}=${encodeURIComponent(val)}`
            )
            .join('&')
        : '';
      return handleResponse(
        fetch(fullUrl + query, options),
        undefined,
        requestOptions
      );
    }

    if (data) {
      options.body = JSON.stringify(data);
    }

    return handleResponse(fetch(fullUrl, options), undefined, requestOptions);
  };

  try {
    return await accountResponse(
      issue(getAuthStore().token ?? null),
      requestOptions
    );
  } catch (error) {
    if (!(await recoverSession(error))) throw error;
    return accountResponse(
      issue(getAuthStore().token ?? null),
      requestOptions
    );
  }
}

export const proxyFetchGet = (
  url: string,
  params?: any,
  headers?: any,
  options?: FetchRequestOptions
) => proxyFetchRequest('GET', url, params, headers, options);

export const proxyFetchPost = (
  url: string,
  data?: any,
  headers?: any,
  options?: FetchRequestOptions
) => proxyFetchRequest('POST', url, data, headers, options);

export const proxyFetchPut = (
  url: string,
  data?: any,
  headers?: any,
  options?: FetchRequestOptions
) => proxyFetchRequest('PUT', url, data, headers, options);

export const proxyFetchPatch = (
  url: string,
  data?: any,
  headers?: any,
  options?: FetchRequestOptions
) => proxyFetchRequest('PATCH', url, data, headers, options);

export const proxyFetchDelete = (url: string, data?: any, headers?: any) =>
  proxyFetchRequest('DELETE', url, data, headers);

// File upload function with FormData
export async function uploadFile(
  url: string,
  formData: FormData,
  headers?: Record<string, string>
): Promise<any> {
  const baseURL = await getProxyBaseURL();
  const fullUrl = `${baseURL}${url}`;
  const { token } = getAuthStore();

  const requestHeaders: Record<string, string> = {
    ...headers,
  };

  // Remove Content-Type header to let browser set it with boundary for FormData
  if (requestHeaders['Content-Type']) {
    delete requestHeaders['Content-Type'];
  }

  if (!url.includes('http://') && !url.includes('https://') && token) {
    requestHeaders['Authorization'] = `Bearer ${token}`;
  }

  if (import.meta.env.DEV) {
    const targetUrl = import.meta.env.VITE_BASE_URL;
    if (targetUrl) {
      requestHeaders['X-Proxy-Target'] = targetUrl;
    }
  }

  const options: RequestInit = {
    method: 'POST',
    headers: requestHeaders,
    body: formData,
  };

  return handleResponse(fetch(fullUrl, options));
}

// =============== Backend Health Check ===============

/**
 * Check if backend is ready by checking the health endpoint
 * @returns Promise<boolean> - true if backend is ready, false otherwise
 */
export async function checkBackendHealth(): Promise<boolean> {
  try {
    const baseURL = await getBaseURL();
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 1000);

    const res = await fetch(`${baseURL}/health`, {
      signal: controller.signal,
      method: 'GET',
    });

    clearTimeout(timeoutId);
    return res.ok;
  } catch (error) {
    console.log('[Backend Health Check] Not ready:', error);
    return false;
  }
}

// =============== Local Server Stale Detection ===============

/**
 * Git hash of the last commit that touched server/, injected by Vite at build
 * time. When the running server reports a different hash it means the server
 * process is stale and needs to be restarted / rebuilt.
 */
const EXPECTED_SERVER_HASH: string =
  import.meta.env.VITE_SERVER_CODE_HASH || '';

let serverStaleChecked = false;

/**
 * One-time check: when VITE_USE_LOCAL_PROXY is enabled, fetch the local
 * server's /health and compare its server_hash against the expected hash
 * baked into this build. Shows a persistent toast if they differ.
 */
export async function checkLocalServerStale(): Promise<void> {
  if (serverStaleChecked || !EXPECTED_SERVER_HASH) return;
  serverStaleChecked = true;

  const useLocalProxy = import.meta.env.VITE_USE_LOCAL_PROXY === 'true';
  if (!useLocalProxy) return;

  const serverUrl = import.meta.env.VITE_PROXY_URL || 'http://localhost:3001';

  try {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 3000);

    const res = await fetch(`${serverUrl}/health`, {
      signal: controller.signal,
      method: 'GET',
    });

    clearTimeout(timeoutId);

    let staleReason = '';

    if (res.status === 404) {
      // /health endpoint doesn't exist — server predates v0.0.89
      staleReason = 'Server does not have /health endpoint (pre-v0.0.89)';
    } else if (res.ok) {
      const data = await res.json();
      const serverHash: string | undefined = data?.server_hash;

      if (!serverHash) {
        staleReason = 'Server does not report version info (pre-v0.0.89)';
      } else if (
        serverHash !== 'unknown' &&
        serverHash !== EXPECTED_SERVER_HASH
      ) {
        staleReason = `Server hash ${serverHash} != expected ${EXPECTED_SERVER_HASH}`;
      }
    } else {
      // Other HTTP errors — skip
      return;
    }

    if (staleReason) {
      const { toast } = await import('sonner');
      toast.warning(
        i18next.t('layout.server-code-updated', {
          defaultValue: 'Server code has been updated',
        }),
        {
          description: i18next.t('layout.server-outdated-description', {
            defaultValue:
              'The server is outdated. Restart it or rebuild it: docker-compose up --build -d',
          }),
          duration: Infinity,
          closeButton: true,
        }
      );
      console.warn(`[Server Check] ${staleReason}. Please restart the server.`);
    }
  } catch {
    // server not reachable — skip silently
  }
}

/**
 * Simple backend health check with retries
 * @param maxWaitMs - Maximum time to wait in milliseconds (default: 10000ms)
 * @param retryIntervalMs - Interval between retries in milliseconds (default: 500ms)
 * @returns Promise<boolean> - true if backend becomes ready, false if timeout
 */
export async function waitForBackendReady(
  maxWaitMs: number = 10000,
  retryIntervalMs: number = 500
): Promise<boolean> {
  const startTime = Date.now();
  console.log('[Backend Health Check] Waiting for backend to be ready...');

  while (Date.now() - startTime < maxWaitMs) {
    const isReady = await checkBackendHealth();

    if (isReady) {
      console.log(
        `[Backend Health Check] Backend is ready after ${Date.now() - startTime}ms`
      );

      // Fire-and-forget: check local server version when using local proxy
      checkLocalServerStale();

      return true;
    }

    console.log(
      `[Backend Health Check] Backend not ready, retrying... (${Date.now() - startTime}ms elapsed)`
    );
    await new Promise((resolve) => setTimeout(resolve, retryIntervalMs));
  }

  console.error(
    `[Backend Health Check] Backend failed to start within ${maxWaitMs}ms`
  );
  return false;
}
