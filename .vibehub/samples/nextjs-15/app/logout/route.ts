import { NextResponse } from 'next/server';
import { clearSession, getSessionUser } from '@/lib/session';

export async function GET() {
  const user = await getSessionUser();
  if (user) console.log('sso: logout email=%s', user.email);
  await clearSession();
  return NextResponse.redirect(new URL('/', process.env.VK_APP_URL || 'http://localhost:3000'));
}
