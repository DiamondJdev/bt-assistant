"""One BT process for job tests, on disposable data and fake providers. The database outlives it."""

import asyncio
import functools
import time
from contextlib import asynccontextmanager

from bt.approvals import Approvals
from bt.job_runner import JobRunner
from bt.llm.provider import Failure, TextDelta, TurnEnd
from bt.llm.status import ProviderStatus
from bt.transcript import actions, changes, jobs
from bt.transcript.commands import Commands
from bt.transcript.store import TranscriptStore
from fakes.provider import FakeProvider

MAC = 'mac-dev'


def sync(fn):
	@functools.wraps(fn)
	def wrapper(*args, **kwargs):
		return asyncio.run(asyncio.wait_for(fn(*args, **kwargs), 20))
	return wrapper


def reply(text):
	return [TextDelta('m', 0, text), TurnEnd('completed')]


def fails(kind, message='No.'):
	return [TurnEnd('failed', Failure(kind, message, True))]


class Rig:
	def __init__(self, path, ledger, claude=(), codex=(), operation=None, ready=('claude', 'codex')):
		self.store = TranscriptStore(path)
		self.ready = set(ready)
		self.providers = {'claude': FakeProvider(claude, 'claude'), 'codex': FakeProvider(codex, 'codex')}
		op = operation or ledger.operation()
		self.approvals = Approvals(self.store, lambda kind: None, lambda kind: op if kind == 'ledger' else None)
		self.runner = JobRunner(lambda: self.store, self.approvals.actions, self.provider, self.status)
		self.requests = 0

	@asynccontextmanager
	async def provider(self, key):
		yield self.providers[key]

	async def status(self, key):
		ready = key in self.ready
		return ProviderStatus(key, True, '1', ready, None, 'ready' if ready else 'error', message=None if ready else f'{key} is signed out.')

	async def __aenter__(self):
		self.approvals.start()
		self.runner.start()
		return self

	async def __aexit__(self, *_):
		await self.runner.stop()
		await self.approvals.stop()
		self.store.close()

	# -- what the owner does --

	def command(self, name, args, request=None):
		self.requests += 1
		return Commands(self.store).run(MAC, request or f'{name}-{self.requests}-{time.time()}', name, args).result

	def chat(self, *texts, branch='main'):
		sid = self.store.new_session()
		for i, text in enumerate(texts):
			self.store.add_turn(sid, 'bt' if i % 2 else 'user', text)
		return sid

	def delegate(self, sid, instruction='Look into it', turn=None, branch='main', provider='claude', request=None, **extra):
		turn = turn or self.store.history(sid, branch_id=branch)[-1].id
		args = {'session_id': sid, 'branch_id': branch, 'turn_id': turn, 'instruction': instruction, 'provider': provider, **extra}
		return self.command('delegate', args, request)['job_id']

	def check(self, instruction='Look at the mail', provider='claude', schedule_id=None):
		"""What a schedule does when it is due."""
		with self.store.transaction() as conn:
			return jobs.check(conn, instruction, provider, schedule_id=schedule_id)

	def cancel(self, job_id):
		return self.command('cancel_job', {'job_id': job_id, 'revision': self.job(job_id)['revision']})

	def decide(self, verdict, action_id):
		pair = {'action_id': action_id, 'revision': actions.get(self.store, action_id).revision}
		return self.command('decide', {'decision': verdict, 'actions': [pair]})

	# -- what there is to see --

	def job(self, job_id):
		with self.store.transaction() as conn:
			revision = conn.execute('SELECT revision FROM jobs WHERE id = ?', (job_id,)).fetchone()[0]
			return {**changes.LOADERS['job'](conn, job_id), 'revision': revision}

	def actions(self, state=None):
		states = [state] if state else list(actions.NEXT)
		return [a for s in states for a in actions.in_state(self.store, s)]

	def texts(self, sid, branch='main'):
		return [t.text for t in self.store.history(sid, branch_id=branch)]

	async def until(self, check):
		for _ in range(3000):
			if check():
				return
			await asyncio.sleep(0.002)
		raise AssertionError('never happened')

	async def reaches(self, job_id, state):
		await self.until(lambda: self.job(job_id)['state'] == state)
		await self.quiet()
		assert self.job(job_id)['state'] == state

	async def quiet(self):
		await asyncio.sleep(0.02)
		await self.until(lambda: not self.runner._tasks)

	def tools(self, key='claude'):
		return {t.name: t for t in self.providers[key].conversations[-1].tools}


def calls(rig, *asks, key='claude', then='Asked.'):
	"""A turn that calls tools, keeps what each said, then answers."""
	async def play(turn, io):
		for name, args in asks:
			rig.said.append(await rig.tools(key)[name].run(args))
		yield TextDelta('m', 0, then)
		yield TurnEnd('completed')
	rig.said = []
	return play


def script(rig, *entries, key='claude'):
	rig.providers[key].script[:] = entries


async def hangs(turn, io):
	await asyncio.Event().wait()
	yield
