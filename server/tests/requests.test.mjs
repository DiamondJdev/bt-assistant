import assert from 'node:assert/strict';
import { test } from 'node:test';
import { requestLabel } from '../bt/client/requests.mjs';

test('labels name the asker the way the Mac card does', () => {
  assert.equal(requestLabel({ provider: 'claude', kind: 'Bash' }), 'Claude asks to run Bash');
  assert.equal(requestLabel({ provider: 'mcp', kind: 'memory_write' }), 'An agent asks to run memory_write');
  assert.equal(requestLabel({ provider: 'codex', kind: 'shell' }), 'codex asks to run shell');
});
