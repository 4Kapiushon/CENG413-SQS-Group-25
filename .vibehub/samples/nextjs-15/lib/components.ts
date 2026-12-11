import { createHash, createHmac } from 'node:crypto';
import { Client as PgClient } from 'pg';
import { createClient as createRedisClient } from 'redis';

/** Postgres smoke: CREATE + upsert + SELECT — proves DATABASE_URL can write and read. */
export async function pingPostgres(): Promise<string> {
  const dsn = process.env.DATABASE_URL;
  if (!dsn) return 'not linked';
  const client = new PgClient({ connectionString: dsn, connectionTimeoutMillis: 3000 });
  try {
    await client.connect();
    await client.query(`
      CREATE TABLE IF NOT EXISTS vibehub_smoke (
        id smallint PRIMARY KEY,
        note text NOT NULL,
        touched_at timestamptz NOT NULL
      )`);
    await client.query(`
      INSERT INTO vibehub_smoke (id, note, touched_at) VALUES (1, 'sample', now())
      ON CONFLICT (id) DO UPDATE SET note = EXCLUDED.note, touched_at = now()`);
    const { rows } = await client.query(`SELECT note FROM vibehub_smoke WHERE id = 1`);
    if (rows[0]?.note !== 'sample') return 'error: unexpected smoke row';
    return 'ok (r/w)';
  } catch (err) {
    return `error: ${(err as Error).message}`;
  } finally {
    await client.end().catch(() => {});
  }
}

// A fresh client (and hostname resolution) is opened on every call, so a linked Redis/Dragonfly
// pod's restart — which changes that pod's IP, not this hostname — never leaves this smoke
// check holding a stale address.
async function smokeRedisKV(url: string, key: string): Promise<string> {
  // disableOfflineQueue: true — node-redis's default (false) queues commands sent while
  // disconnected instead of rejecting them, which is exactly the failure mode that hangs a
  // request forever if the connection drops mid-command; fail fast here instead.
  const client = createRedisClient({ url, socket: { connectTimeout: 3000 }, disableOfflineQueue: true });
  try {
    await client.connect();
    const val = new Date().toISOString();
    await client.set(key, val, { EX: 120 });
    const got = await client.get(key);
    if (got !== val) return 'error: smoke mismatch';
    return 'ok (r/w)';
  } catch (err) {
    return `error: ${(err as Error).message}`;
  } finally {
    await client.disconnect().catch(() => {});
  }
}

export async function pingRedis(): Promise<string> {
  const raw = process.env.REDIS_URL;
  if (!raw) return 'not linked';
  let url = raw;
  const dbNum = process.env.REDIS_DB_NUM;
  if (dbNum && !/\/\d+$/.test(url.replace(/\/$/, ''))) {
    url = `${url.replace(/\/?$/, '')}/${dbNum}`;
  }
  return smokeRedisKV(url, 'vibehub:smoke:redis');
}

/** Dragonfly speaks Redis protocol; env key is DRAGONFLY_URL (can link alongside Redis). */
export async function pingDragonfly(): Promise<string> {
  const raw = process.env.DRAGONFLY_URL;
  if (!raw) return 'not linked';
  return smokeRedisKV(raw, 'vibehub:smoke:dragonfly');
}

export async function pingMinIO(): Promise<string> {
  const host = process.env.MINIO_ENDPOINT;
  if (!host) return 'not linked';
  const port = process.env.MINIO_PORT || '9000';
  const scheme = (process.env.MINIO_USE_SSL || '').toLowerCase() === 'true' ? 'https' : 'http';
  const url = `${scheme}://${host}:${port}/minio/health/live`;
  try {
    const resp = await fetch(url, { signal: AbortSignal.timeout(3000) });
    if (!resp.ok) return `error: status ${resp.status}`;
  } catch (err) {
    return `error: ${(err as Error).message}`;
  }
  const bucket = process.env.MINIO_BUCKET;
  if (!bucket) return 'ok';
  return `ok (bucket=${bucket})`;
}

//   SEAWEEDFS_* / RUSTFS_* — SeaweedFS / RustFS object storage (S3 API)
//
// Same six keys as MinIO under a vendor prefix: <P>_ENDPOINT, <P>_PORT, <P>_USE_SSL,
// <P>_ACCESS_KEY, <P>_SECRET_KEY, <P>_BUCKET. Prefixes differ on purpose so several stores
// can be linked to one service. Real apps should use an S3 SDK (@aws-sdk/client-s3 with
// forcePathStyle: true, region 'us-east-1'); this smoke signs requests by hand (AWS SigV4)
// only to keep the sample dependency-free.
//
// Smoke: create the bucket if missing (RustFS does not create it; SeaweedFS does), then
// PUT and GET one small object under vibehub-smoke/. Path-style URLs — in-cluster DNS has
// no per-bucket virtual hosts.

type S3Target = { host: string; baseURL: string; accessKey: string; secretKey: string };

const hmac = (key: string | Buffer, data: string) => createHmac('sha256', key).update(data).digest();
const sha256Hex = (data: string) => createHash('sha256').update(data).digest('hex');

async function s3Request(t: S3Target, method: 'GET' | 'PUT', path: string, body = ''): Promise<Response> {
  const amzDate = new Date().toISOString().replace(/[-:]/g, '').replace(/\.\d{3}/, '');
  const day = amzDate.slice(0, 8);
  const payloadHash = sha256Hex(body);
  const signedHeaders = 'host;x-amz-content-sha256;x-amz-date';
  const canonical = [method, path, '', `host:${t.host}`, `x-amz-content-sha256:${payloadHash}`,
    `x-amz-date:${amzDate}`, '', signedHeaders, payloadHash].join('\n');
  const scope = `${day}/us-east-1/s3/aws4_request`;
  const toSign = ['AWS4-HMAC-SHA256', amzDate, scope, sha256Hex(canonical)].join('\n');
  const kSigning = hmac(hmac(hmac(hmac(`AWS4${t.secretKey}`, day), 'us-east-1'), 's3'), 'aws4_request');
  const signature = createHmac('sha256', kSigning).update(toSign).digest('hex');
  return fetch(t.baseURL + path, {
    method,
    body: method === 'GET' ? undefined : body,
    cache: 'no-store',
    signal: AbortSignal.timeout(5000),
    headers: {
      'x-amz-content-sha256': payloadHash,
      'x-amz-date': amzDate,
      Authorization: `AWS4-HMAC-SHA256 Credential=${t.accessKey}/${scope}, SignedHeaders=${signedHeaders}, Signature=${signature}`,
    },
  });
}

export async function smokeS3(prefix: 'SEAWEEDFS' | 'RUSTFS'): Promise<string> {
  const env = (k: string) => process.env[`${prefix}_${k}`];
  const endpoint = env('ENDPOINT');
  if (!endpoint) return 'not linked';
  const port = env('PORT');
  const host = port ? `${endpoint}:${port}` : endpoint;
  const scheme = (env('USE_SSL') || '').toLowerCase() === 'true' ? 'https' : 'http';
  const t: S3Target = { host, baseURL: `${scheme}://${host}`, accessKey: env('ACCESS_KEY') || '', secretKey: env('SECRET_KEY') || '' };
  const bucket = env('BUCKET') || '';
  try {
    // CreateBucket is idempotent here: 409 BucketAlreadyOwnedByYou counts as success.
    const mk = await s3Request(t, 'PUT', `/${bucket}`);
    if (!mk.ok && mk.status !== 409) return `error: create bucket status ${mk.status}`;
    const key = `/${bucket}/vibehub-smoke/${prefix.toLowerCase()}.txt`;
    const val = new Date().toISOString();
    const put = await s3Request(t, 'PUT', key, val);
    if (!put.ok) return `error: put status ${put.status}`;
    const get = await s3Request(t, 'GET', key);
    if (!get.ok) return `error: get status ${get.status}`;
    if ((await get.text()) !== val) return 'error: smoke mismatch';
    return 'ok (r/w)';
  } catch (err) {
    return `error: ${(err as Error).message}`;
  }
}

export async function componentStatus(): Promise<{
  postgres: string; redis: string; dragonfly: string; minio: string; seaweedfs: string; rustfs: string;
}> {
  const [postgres, redis, dragonfly, minio, seaweedfs, rustfs] = await Promise.all([
    pingPostgres(), pingRedis(), pingDragonfly(), pingMinIO(), smokeS3('SEAWEEDFS'), smokeS3('RUSTFS'),
  ]);
  console.log('components: postgres=%s redis=%s dragonfly=%s minio=%s seaweedfs=%s rustfs=%s',
    postgres, redis, dragonfly, minio, seaweedfs, rustfs);
  return { postgres, redis, dragonfly, minio, seaweedfs, rustfs };
}
