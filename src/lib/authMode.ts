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

/**
 * Auth mode is deliberately independent from `VITE_USE_LOCAL_PROXY`.
 *
 * The proxy flag decides where requests go (local server vs remote), which
 * Electron also reads at startup. Auth mode decides whether a client can skip
 * sign-in and reuse the single local account.
 *
 * - `local`   one machine, one user. `/user/auto-login` is used.
 * - `account` every client registers and logs in, so each has its own user id.
 *
 * Defaults to `account`: a remote build that forgets to set this must not
 * silently put every user into the same account.
 */
export type AuthMode = 'local' | 'account';

export const AUTH_MODE: AuthMode =
  import.meta.env.VITE_AUTH_MODE === 'local' ? 'local' : 'account';

/** True only for single-user local installs that may skip sign-in. */
export const IS_LOCAL_AUTH = AUTH_MODE === 'local';
