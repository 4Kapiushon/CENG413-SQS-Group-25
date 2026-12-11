'use client';

import { useState } from 'react';

type Props = {
  models: string[];
  defaultModel: string;
};

export function ChatForm({ models, defaultModel }: Props) {
  const [model, setModel] = useState(defaultModel);
  const [message, setMessage] = useState('');
  const [reply, setReply] = useState('');
  const [busy, setBusy] = useState(false);

  async function send() {
    const msg = message.trim();
    if (!msg) return;
    setBusy(true);
    setReply('…');
    try {
      const r = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: msg, model }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) {
        setReply(data.error || r.statusText);
        return;
      }
      setReply(`${data.model ? `${data.model}: ` : ''}${data.reply || ''}`);
    } catch (e) {
      setReply(String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <h1>AI Chat</h1>
      <p>
        No login required. Models come from <code>VK_AVAILABLE_LLM_MODELS</code> when the platform injects it.
      </p>
      <label htmlFor="model" style={{ display: 'block', marginTop: '1rem', fontWeight: 600 }}>
        Model
      </label>
      <select id="model" value={model} onChange={(e) => setModel(e.target.value)} style={{ width: '100%' }}>
        {models.map((m) => (
          <option key={m} value={m}>
            {m}
          </option>
        ))}
      </select>
      <label htmlFor="msg" style={{ display: 'block', marginTop: '1rem', fontWeight: 600 }}>
        Message
      </label>
      <textarea
        id="msg"
        value={message}
        onChange={(e) => setMessage(e.target.value)}
        placeholder="Ask something…"
        style={{ width: '100%', minHeight: '5rem', boxSizing: 'border-box' }}
      />
      <button type="button" onClick={send} disabled={busy} style={{ marginTop: '0.75rem' }}>
        Send
      </button>
      <pre style={{ marginTop: '1rem', padding: '1rem', border: '1px solid #ccc', borderRadius: 4, minHeight: '3rem' }}>
        {reply}
      </pre>
    </div>
  );
}
