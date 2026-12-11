import { NextResponse } from 'next/server';
import { loadAuth } from '@/lib/auth';

export function GET() {
  const auth = loadAuth();
  if (!auth.enabled) {
    return NextResponse.redirect(new URL('/app', process.env.VK_APP_URL || 'http://localhost:3000'));
  }
  const appURL = auth.appURL || 'http://localhost:3000';
  return NextResponse.redirect(auth.loginURL(`${appURL}/app`));
}
