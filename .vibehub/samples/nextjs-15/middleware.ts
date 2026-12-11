import { NextResponse } from 'next/server';
import type { NextRequest } from 'next/server';
import { authMode, loadAuth } from './lib/auth';
import { getSessionUser } from './lib/session';

const PUBLIC_PREFIXES = ['/chat', '/login', '/logout', '/healthz', '/readyz', '/api/chat'];

function isPublicPath(pathname: string): boolean {
  return PUBLIC_PREFIXES.some((p) => pathname === p || pathname.startsWith(`${p}/`));
}

export async function middleware(request: NextRequest) {
  if (authMode() !== 'gate') return NextResponse.next();
  const { pathname } = request.nextUrl;
  if (isPublicPath(pathname)) return NextResponse.next();

  const user = await getSessionUser();
  if (user) return NextResponse.next();

  const auth = loadAuth();
  if (!auth.enabled) return NextResponse.next();

  const returnTo = `${auth.appURL}${pathname}${request.nextUrl.search}`;
  return NextResponse.redirect(auth.loginURL(returnTo));
}

export const config = {
  matcher: ['/((?!_next/static|_next/image|favicon.ico).*)'],
};
