// Saved approval requests, shown and answered here because the browser chats over POST /chat with no socket.
const NAMES = { claude: 'Claude', ollama: 'Ollama', mcp: 'An agent' };

export const requestLabel = ({ provider, kind }) => `${NAMES[provider] ?? provider} asks to run ${kind}`;

export const sortRequests = list => [...(list ?? [])].sort((a, b) => a.created_at - b.created_at);
