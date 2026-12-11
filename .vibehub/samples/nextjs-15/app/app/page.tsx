import { redirect } from 'next/navigation';
import Link from 'next/link';
import { exchangeCode, loadAuth, ssoStatus } from '@/lib/auth';
import { componentStatus } from '@/lib/components';
import { chatModels, loadAIConfig } from '@/lib/ai';
import { getSessionUser, setSessionUser } from '@/lib/session';

type Props = { searchParams: Promise<{ code?: string }> };

async function requireUser(searchParams: Promise<{ code?: string }>) {
  const auth = loadAuth();
  const params = await searchParams;
  const code = params.code;

  if (code && auth.enabled) {
    const identity = await exchangeCode(code, auth);
    console.log('sso: session started email=%s sub=%s', identity.email, identity.sub);
    await setSessionUser(identity.email);
    redirect('/app');
  }

  const user = await getSessionUser();
  if (user) return user;

  if (!auth.enabled) {
    return { email: 'local@dev' };
  }

  redirect(auth.loginURL(`${auth.appURL}/app`));
}

export default async function AppDashboard({ searchParams }: Props) {
  const user = await requireUser(searchParams);
  const auth = loadAuth();
  const cs = await componentStatus();
  const aiCfg = loadAIConfig();

  return (
    <main>
      <h1>Dashboard</h1>
      <p>Signed in as {user.email}</p>
      <pre>
        {JSON.stringify(
          {
            signed_in_as: user.email,
            ai_model: aiCfg.model,
            ai_models: chatModels(aiCfg),
            sso: ssoStatus(auth),
            postgres: cs.postgres,
            redis: cs.redis,
            dragonfly: cs.dragonfly,
            minio: cs.minio,
            seaweedfs: cs.seaweedfs,
            rustfs: cs.rustfs,
            logout: '/logout',
          },
          null,
          2,
        )}
      </pre>
      <p>
        <Link href="/chat">AI chat</Link>
        {' · '}
        <Link href="/logout">Sign out</Link>
      </p>
    </main>
  );
}
