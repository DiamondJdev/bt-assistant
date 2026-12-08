import assert from 'node:assert/strict';
import { test } from 'node:test';
import { requestLabel, sortRequests } from '../bt/client/requests.mjs';

test('labels name the asker the way the Mac card does', () => {
  assert.equal(requestLabel({ provider: 'claude', kind: 'Bash' }), 'Claude asks to run Bash');
  assert.equal(requestLabel({ provider: 'mcp', kind: 'memory_write' }), 'An agent asks to run memory_write');
  assert.equal(requestLabel({ provider: 'codex', kind: 'shell' }), 'codex asks to run shell');
});

test('requests show oldest first without changing the input', () => {
  const fetched = [{ id: 'b', created_at: 2 }, { id: 'a', created_at: 1 }];
  assert.deepEqual(sortRequests(fetched).map(r => r.id), ['a', 'b']);
  assert.deepEqual(fetched.map(r => r.id), ['b', 'a']);
  assert.deepEqual(sortRequests(undefined), []);
});
