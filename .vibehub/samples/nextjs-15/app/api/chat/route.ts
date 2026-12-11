import { NextResponse } from 'next/server';
import { loadAIConfig, resolveModel } from '@/lib/ai';

export async function POST(req: Request) {
  const cfg = loadAIConfig();
  if (!cfg.client) {
    return NextResponse.json({ error: 'AI disabled — VK_LLM_API_KEY not set' }, { status: 503 });
  }

  let body: { message?: string; model?: string };
  try {
    body = await req.json();
  } catch {
    return NextResponse.json({ error: 'invalid JSON' }, { status: 400 });
  }

  const msg = String(body.message || '').trim();
  if (!msg) {
    return NextResponse.json({ error: 'message is required' }, { status: 400 });
  }

  const model = resolveModel(body.model, cfg);

  try {
    const resp = await cfg.client.chat.completions.create({
      model,
      max_completion_tokens: 256,
      messages: [
        { role: 'system', content: 'You are a concise assistant.' },
        { role: 'user', content: msg },
      ],
    });
    const choice = resp.choices?.[0]?.message?.content || '';
    console.log('ai: completion model=%s tokens=%s', resp.model, resp.usage?.total_tokens || 0);
    return NextResponse.json({
      model: resp.model,
      reply: choice,
      total_tokens: resp.usage?.total_tokens || 0,
    });
  } catch (err) {
    console.error('ai completion failed', err);
    return NextResponse.json({ error: 'AI request failed' }, { status: 502 });
  }
}
