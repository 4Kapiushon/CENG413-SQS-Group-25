import { cookies } from 'next/headers';

export const SESSION_COOKIE = 'app_session';

export type SessionUser = { email: string };

export async function getSessionUser(): Promise<SessionUser | null> {
  const jar = await cookies();
  const email = jar.get(SESSION_COOKIE)?.value;
  return email ? { email } : null;
}

export async function setSessionUser(email: string): Promise<void> {
  const jar = await cookies();
  jar.set(SESSION_COOKIE, email, { httpOnly: true, path: '/' });
}

export async function clearSession(): Promise<void> {
  const jar = await cookies();
  jar.delete(SESSION_COOKIE);
}
