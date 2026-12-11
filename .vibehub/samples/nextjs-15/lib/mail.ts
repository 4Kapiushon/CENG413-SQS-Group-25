// 4) Mail — platform mail gateway via injected per-service credential
//
//   VK_MAIL_API_URL — cluster-internal endpoint to POST to (never the public
//                      API — this URL is not reachable from outside the cluster)
//   VK_MAIL_USER     — for future use; non-secret credential handle (not used for auth itself,
//                      carried for symmetry with the eventual SMTP wrapper)
//   VK_MAIL_TOKEN    — bearer secret; send as `Authorization: Bearer <token>`
//
// All three are injected together, or none at all — check VK_MAIL_TOKEN before
// using the others. The platform decides the sender identity and relay; this
// app only supplies recipients, subject, and body. There is no `from` field —
// supplying one would be rejected, not silently ignored.
//
// Minting happens automatically the first time an operator turns mail ON for
// this service (Settings → Mail) — there is no button in this app's own UI to
// request a credential; it is provisioned for you.

export function mailStatus(): string {
  return process.env.VK_MAIL_TOKEN ? 'ok' : 'not linked';
}

export async function sendMail(to: string[], subject: string, text: string): Promise<{ queue_id?: string }> {
  const apiUrl = process.env.VK_MAIL_API_URL;
  const token = process.env.VK_MAIL_TOKEN;
  if (!apiUrl || !token) {
    throw new Error('mail disabled — VK_MAIL_TOKEN not set');
  }
  const resp = await fetch(apiUrl, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
    body: JSON.stringify({ to, subject, text }),
  });
  if (resp.status !== 202) {
    throw new Error(`mail send failed: status ${resp.status}`);
  }
  const body = await resp.json();
  console.log('mail: queued queue_id=%s', body.data?.queue_id);
  return body.data ?? {};
}
