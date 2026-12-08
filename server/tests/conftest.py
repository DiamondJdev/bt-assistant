import os
import tempfile

os.environ['BT_DB_PATH'] = ':memory:'
os.environ['BT_MEMORY_DIR'] = tempfile.mkdtemp()
os.environ['BT_VOICE'] = '0'
os.environ['BT_DEVUI'] = '0'
os.environ['BT_DEVELOPER_MODE'] = '0'
os.environ.pop('ANTHROPIC_API_KEY', None)
os.environ.pop('OPENAI_API_KEY', None)
# Task 5 flips the default; until then tests run on Ollama.
os.environ['BT_LOCAL'] = '1'
os.environ['BT_CLAUDE_BIN'] = os.path.join(os.path.dirname(__file__), 'fakes', 'blocked-claude')
