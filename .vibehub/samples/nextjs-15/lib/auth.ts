// VibeHub integration sample — platform SSO helpers (Next.js 15 App Router).
//
// ============================================================================
// 1) SSO — the platform does LOGIN ONLY. Your app owns AUTHORIZATION.
// ============================================================================
//
//   VibeHub auth proxy  ->  branded login page, OIDC/PKCE with the SSO provider,
//                           callback, and a ONE-TIME ?code= handed back to you.
//
//   YOUR APPLICATION    ->  exchange that code for identity, create YOUR session
//                           (cookie/JWT/store), and decide who may do what.
//
// auth_required=true only injects VK_AUTH_* env vars — YOUR middleware and page
// guards must protect routes. The edge gateway does not do it for you.
//
// GOLDEN RULE: VK_* values are INJECTED BY THE PLATFORM at deploy time. Never hardcode them.

export type AuthConfig = {
  enabled: boolean;
  authURL: string;
  authPath: string;
  appURL: string;
  loginURL: (returnTo: string) => string;
  tokenURL: () => string;
};

export function loadAuth(): AuthConfig {
  const authURL = (process.env.VK_AUTH_URL || '').replace(/\/+$/, '');
  const authPath = (process.env.VK_AUTH_PATH || '').replace(/^\/+|\/+$/g, '');
  const appURL = (process.env.VK_APP_URL || '').replace(/\/+$/, '');
  const enabled = Boolean(authURL && authPath && appURL);
  return {
    enabled,
    authURL,
    authPath,
    appURL,
    // VK_AUTH_PATH is used verbatim; only return_to is encoded. return_to MUST be
    // an absolute URL under VK_APP_URL (open-redirect protection on the platform).
    loginURL(returnTo: string) {
      return `${authURL}/auth/${authPath}/login?return_to=${encodeURIComponent(returnTo)}`;
    },
    tokenURL() {
      return `${authURL}/auth/${authPath}/token`;
    },
  };
}

// user_key = "{idp_id}:{sub}" is unique across ALL IdPs the platform serves — use it (opaque) as the
// primary key of your users and role assignments. sub alone is only unique per IdP; email is not an identifier.
export type Identity = {
  user_key: string;
  idp_id: string;
  idp_alias: string;
  idp_label: string;
  sub: string;
  email: string;
  name?: string;
  picture?: string;
};

export async function exchangeCode(code: string, auth: AuthConfig): Promise<Identity> {
  const body = new URLSearchParams({ code });
  const resp = await fetch(auth.tokenURL(), {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body,
  });
  if (!resp.ok) throw new Error(`token exchange status ${resp.status}`);
  // Persist identity.user_key (not email, not bare sub) in production sessions.
  const identity = (await resp.json()) as Identity;
  if (!identity.user_key) throw new Error('token response without user_key');
  return identity;
}

export function ssoStatus(auth: AuthConfig): string {
  return auth.enabled ? 'enabled' : 'not linked';
}

export function authMode(): 'landing' | 'gate' {
  return process.env.APP_AUTH_MODE === 'gate' ? 'gate' : 'landing';
}
