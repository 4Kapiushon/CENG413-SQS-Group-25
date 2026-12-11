import { chatModels, loadAIConfig } from '@/lib/ai';
import { ChatForm } from './ChatForm';

export default function ChatPage() {
  const cfg = loadAIConfig();
  const models = chatModels(cfg);
  return <ChatForm models={models} defaultModel={cfg.model} />;
}
