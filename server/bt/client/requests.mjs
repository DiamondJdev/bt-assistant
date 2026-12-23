// Saved approval requests, shown and answered here because the browser chats over POST /chat with no socket.
const NAMES = { claude: 'Claude', ollama: 'Ollama', mcp: 'An agent', job: 'A background job' };

export const requestLabel = ({ provider, kind }) => `${NAMES[provider] ?? provider} asks to run ${kind}`;
