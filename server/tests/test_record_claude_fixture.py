import asyncio
import importlib.util
import json
from pathlib import Path

from claude_agent_sdk import ProcessError

SCRIPT = Path(__file__).resolve().parent.parent / 'scripts' / 'record_claude_fixture.py'
spec = importlib.util.spec_from_file_location('record_claude_fixture', SCRIPT)
recorder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recorder)


class Cli:
	"""A CLI that says `lines` and then dies."""

	def __init__(self, lines):
		self.lines = lines

	async def write(self, data):
		pass

	async def read_messages(self):
		for line in self.lines:
			yield line
		raise ProcessError('killed', exit_code=-9)


def test_control_traffic_becomes_directives_and_private_values_are_scrubbed():
	asks = {'subtype': 'can_use_tool', 'tool_name': 'Bash', 'input': {'command': 'ls /tmp/run'}, 'permission_suggestions': [], 'tool_use_id': 't1'}
	calls = {'subtype': 'mcp_message', 'message': {'method': 'tools/call', 'params': {'name': 'memory_search', 'arguments': {'query': 'x'}}}}
	rows = []
	transport = recorder.RecordingTransport(Cli([
		{'type': 'system', 'subtype': 'init', 'cwd': '/tmp/run/claude-home', 'email': 'me@example.com', 'path': f'{Path.home()}/x', 'skills': ['mine'],
			'tools': ['Bash', 'mcp__bt__memory_search', 'mcp__mine__do'], 'mcp_servers': [{'name': 'mine'}, {'name': 'bt'}]},
		{'type': 'control_request', 'request_id': '1', 'request': asks},
		{'type': 'control_request', 'request_id': '2', 'request': calls},
		{'type': 'control_response', 'response': {}},
	]), rows)

	async def listen():
		await transport.write(json.dumps({'type': 'control_request', 'request': {'subtype': 'initialize'}}) + '\n')
		try:
			async for _ in transport.read_messages():
				pass
		except ProcessError:
			await transport.write(json.dumps({'type': 'control_request', 'request': {'subtype': 'interrupt'}}) + '\n')

	asyncio.run(listen())
	assert recorder.scrub(rows, '/tmp/run') == [
		{'type': 'system', 'subtype': 'init', 'cwd': '/srv/bt/claude-home', 'email': 'pilot@example.invalid', 'path': '/home/bt/x', 'skills': [],
			'tools': ['Bash', 'mcp__bt__memory_search'], 'mcp_servers': [{'name': 'bt'}]},
		{'replay': 'can_use_tool', 'tool_name': 'Bash', 'input': {'command': 'ls /srv/bt'}, 'suggestions': [], 'tool_use_id': 't1'},
		{'replay': 'call_tool', 'name': 'memory_search', 'arguments': {'query': 'x'}},
		{'replay': 'exit', 'code': -9},
		{'replay': 'wait_interrupt'},
	]
