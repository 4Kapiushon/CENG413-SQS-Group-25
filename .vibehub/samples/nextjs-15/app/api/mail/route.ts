import { NextResponse } from 'next/server';
import { sendMail } from '@/lib/mail';

export async function POST(req: Request) {
  let body: { to?: string };
  try {
    body = await req.json();
  } catch {
    return NextResponse.json({ error: 'invalid JSON' }, { status: 400 });
  }

  const to = String(body.to || '').trim();
  if (!to) {
    return NextResponse.json({ error: 'to is required' }, { status: 400 });
  }

  try {
    const data = await sendMail([to], 'VibeHub sample: test mail',
      'This is a test email sent via the platform mail gateway.');
    return NextResponse.json({ data });
  } catch (err) {
    console.error('mail send failed', err);
    return NextResponse.json({ error: (err as Error).message }, { status: 502 });
  }
}
