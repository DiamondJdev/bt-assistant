import asyncio
import inspect

from bt.llm.provider import Conversation, EventStream, Failure, TurnEnd, TurnInput, TurnIO


# A script entry is a list of events, or an async generator function (turn, io) that yields them.
class FakeProvider:
    def __init__(self, script, key='fake', model='fake-1'):
        self.key, self.model = key, model
        self.script = list(script)
        self.opened: list[str | None] = []
        self.conversations: list[Conversation] = []
        self.turns: list[TurnInput] = []
        self.interrupted = 0
        self.sessions: list['FakeSession'] = []

    async def open_session(self, conv: Conversation, resume_ref):
        self.opened.append(resume_ref)
        self.conversations.append(conv)
        session = FakeSession(self, resume_ref or f'ref-{len(self.opened)}')
        self.sessions.append(session)
        return session

    async def status(self):
        return None


class FakeSession:
    def __init__(self, provider: FakeProvider, native_ref=None):
        self._provider = provider
        self.native_ref = native_ref
        self.dead = False
        self.closed = False
        self._events = EventStream()
        self._task: asyncio.Task | None = None

    def events(self):
        return self._events

    async def start_turn(self, turn: TurnInput, io: TurnIO):
        self._provider.turns.append(turn)
        entry = self._provider.script.pop(0)
        self._task = asyncio.create_task(self._play(entry, turn, io))

    async def _play(self, entry, turn, io):
        try:
            if inspect.isfunction(entry):
                async for event in entry(turn, io):
                    self._events.put(event)
            else:
                for event in entry:
                    self._events.put(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._events.put(TurnEnd('failed', Failure('other', type(exc).__name__, True)))

    async def interrupt(self):
        self._provider.interrupted += 1
        if self._task and not self._task.done():
            self._task.cancel()
            self._events.put(TurnEnd('interrupted'))

    async def close(self):
        self.closed = True
        if self._task and not self._task.done():
            self._task.cancel()
