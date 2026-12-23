import asyncio
from types import SimpleNamespace

from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.ollama.llm import OLLamaLLMService

from bt.personality import system_prompt
from bt.voice import routing


class Stream:
    async def __aiter__(self):
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content='ok'))])
    async def close(self):
        pass


def _context():
    return LLMContext(messages=[{'role': 'user', 'content': 'hi'}])


def test_voice_refreshes_prompt_each_turn(monkeypatch):
    async def run():
        seen = []
        async def stream(self, context):
            self._compose_system_instruction()  # pipecat may recompose at any point
            seen.append(self._settings.system_instruction)
            return Stream()
        monkeypatch.setattr(OLLamaLLMService, 'get_chat_completions', stream)
        prompts = iter(['init', 'turn one', 'turn two'])
        monkeypatch.setattr(routing, 'render_system_prompt', lambda **kw: next(prompts))
        service = routing.RoutedLLMService('s1')
        for text in ('hi', 'again'):
            out = await service.get_chat_completions(LLMContext(messages=[{'role': 'user', 'content': text}]))
            [chunk async for chunk in out]
        assert seen == ['turn one' + routing.NO_THINK, 'turn two' + routing.NO_THINK]
        await service.cleanup()
    asyncio.run(run())


def test_voice_service_uses_the_spoken_output_rules(monkeypatch):
    async def run():
        async def stream(self, context):
            return Stream()
        monkeypatch.setattr(OLLamaLLMService, 'get_chat_completions', stream)
        service = routing.RoutedLLMService('s1')
        assert system_prompt.VOICE_OUTPUT in service._settings.system_instruction
        out = await service.get_chat_completions(_context())
        [chunk async for chunk in out]
        assert system_prompt.VOICE_OUTPUT in service._settings.system_instruction
        await service.cleanup()
    asyncio.run(run())


def test_voice_request_carries_turn_note_on_latest_user_message(monkeypatch):
    async def run():
        sent, notes = [], []
        async def stream(self, context):
            sent.append(self.build_chat_completion_params({'messages': context.get_messages()})['messages'])
            return Stream()
        monkeypatch.setattr(OLLamaLLMService, 'get_chat_completions', stream)
        monkeypatch.setattr(routing, 'turn_note', lambda text, **kw: notes.append((text, kw)) or 'NOTE')
        service = routing.RoutedLLMService('s1')
        context = _context()
        out = await service.get_chat_completions(context)
        [chunk async for chunk in out]
        assert notes == [('hi', {'session_id': 's1', 'turns': 1, 'surface': 'voice'})]
        assert sent[0][-1]['content'] == 'hi\n\nNOTE'
        assert context.get_messages()[-1]['content'] == 'hi'
        await service.cleanup()
    asyncio.run(run())


def test_voice_recall_searches_the_last_two_user_turns(monkeypatch):
    async def run():
        notes = []
        async def stream(self, context):
            return Stream()
        monkeypatch.setattr(OLLamaLLMService, 'get_chat_completions', stream)
        monkeypatch.setattr(routing, 'turn_note', lambda text, **kw: notes.append(text) or 'NOTE')
        service = routing.RoutedLLMService('s1')
        context = LLMContext(messages=[
            {'role': 'user', 'content': 'read my to-do list'},
            {'role': 'assistant', 'content': 'Shall I proceed?'},
            {'role': 'user', 'content': 'Yes.'},
        ])
        out = await service.get_chat_completions(context)
        [chunk async for chunk in out]
        assert notes == ['read my to-do list Yes.']
        await service.cleanup()
    asyncio.run(run())
