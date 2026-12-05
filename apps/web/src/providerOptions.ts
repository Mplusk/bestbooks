import type { Provider } from './api';

const chatCompletions = [['chatCompletions', 'Chat Completions']] as const;
export const invalidModelIdentity = 'Ollama Cloud не подтвердил модель, указанную в запросе.';

export const providerOptions = {
  openai: { label: 'OpenAI', families: [['responses', 'Responses']] },
  gemini: { label: 'Google Gemini', families: [['interactions', 'Interactions'], ['generateContent', 'generateContent']] },
  gigachat: { label: 'GigaChat', families: chatCompletions },
  deepseek: { label: 'DeepSeek', families: chatCompletions },
  ollama: { label: 'Ollama Cloud', families: chatCompletions },
} as const satisfies Record<Provider['provider'], { label: string; families: readonly (readonly [string, string])[] }>;
