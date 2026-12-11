import OpenAI from 'openai';

export type AIConfig = {
  apiKey: string;
  model: string;
  available: string[];
  client: OpenAI | null;
};

export function loadAIConfig(): AIConfig {
  const apiKey = process.env.VK_LLM_API_KEY || '';
  const baseURL = process.env.VK_LLM_BASE_URL || undefined;
  let model = process.env.VK_LLM_MODEL || '';
  let available: string[] = [];
  const raw = process.env.VK_AVAILABLE_LLM_MODELS || '';
  if (raw) {
    try {
      available = JSON.parse(raw);
    } catch {
      console.warn('VK_AVAILABLE_LLM_MODELS is not valid JSON — ignoring');
    }
  }
  if (available.length > 0) {
    if (!model || !available.includes(model)) {
      console.log('model %s not in %j — using %s', model, available, available[0]);
      model = available[0];
    }
  } else if (!model) {
    model = 'gpt-4o-mini';
  }
  const client = apiKey ? new OpenAI({ apiKey, baseURL }) : null;
  return { apiKey, model, available, client };
}

export function resolveModel(requested: string | undefined, cfg: AIConfig): string {
  const name = String(requested || '').trim();
  if (name && (!cfg.available.length || cfg.available.includes(name))) return name;
  return cfg.model;
}

export function chatModels(cfg: AIConfig): string[] {
  return cfg.available.length ? cfg.available : [cfg.model];
}
