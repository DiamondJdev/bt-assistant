import asyncio
import os
from dataclasses import replace
from types import SimpleNamespace

import pytest

from bt import skill_library
from bt.gateway import library as library_route
from bt.llm.provider import TurnIO
from bt.llm.tool_catalog import catalog
from bt.personality import system_prompt
from bt.skill_library import SkillLibrary
from bt.tools import builtin
from bt.tools.registry import ToolContext, ToolFailure


@pytest.fixture
def root(tmp_path):
	folder = tmp_path / 'skills'
	folder.mkdir()
	return folder


@pytest.fixture
def skills(root, monkeypatch):
	made = SkillLibrary(root)
	monkeypatch.setattr(skill_library, '_SKILLS', made)
	return made


def _add(root, name, text=None):
	folder = root / name
	folder.mkdir(exist_ok=True)
	(folder / 'SKILL.md').write_text(text or f'---\nname: {name}\ndescription: Formats lab reports.\n---\n\nUse {name}.\n')
	return folder


def _names(skills):
	return [s.name for s in skills.scan().skills if s.imported]


def _reasons(skills):
	return {p.folder: p.reason for p in skills.scan().problems}


def _ctx(skills, surface='text'):
	return ToolContext('s1', None, skills, surface)


def _load(ctx, **args):
	return asyncio.run(builtin.load_skill(ctx, **args))


# -- finding and reloading --


def test_a_synced_skill_is_found_changed_and_removed_without_a_restart(root, skills):
	assert _names(skills) == []
	folder = _add(root, 'lab-report')
	ctx = _ctx(skills)
	assert _names(skills) == ['lab-report'] and 'Use lab-report.' in _load(ctx, name='lab-report')
	assert 'already loaded' in _load(ctx, name='lab-report')
	(folder / 'SKILL.md').write_text('---\ndescription: Formats lab reports.\n---\n\nNew steps.\n')
	assert 'New steps.' in _load(ctx, name='lab-report')  # even in the conversation that had the old ones
	(folder / 'SKILL.md').unlink()
	folder.rmdir()
	assert _names(skills) == [] and 'no skill named' in _load(ctx, name='lab-report')


def test_voice_cannot_open_a_skill_its_list_leaves_out(root, skills):
	_add(root, 'lab-report', '---\ndescription: Formats lab reports.\nsurfaces: text\n---\n\nUse a table.\n')
	said = _load(_ctx(skills, 'voice'), name='lab-report')
	assert isinstance(said, ToolFailure) and 'Available skills: network-triage' in said
	assert 'Use a table.' in _load(_ctx(skills), name='lab-report')


def test_the_packaged_skill_is_still_there_without_a_folder(tmp_path):
	found = SkillLibrary(tmp_path / 'missing').scan()
	assert [s.name for s in found.skills] == ['network-triage'] and found.problems == ()


def test_broken_imports_are_reported_and_the_good_ones_stay(root, skills, tmp_path):
	_add(root, 'good')
	(root / 'empty').mkdir()
	_add(root, 'no-header', 'Just text.')
	_add(root, 'open-header', '---\ndescription: x\n')
	_add(root, 'no-description', '---\nname: no-description\n---\n\nx\n')
	_add(root, 'not-text').joinpath('SKILL.md').write_bytes(b'---\ndescription: \xff\n---\n')
	_add(root, 'huge', '---\ndescription: x\n---\n' + 'x' * (skill_library.MAX_BYTES + 1))
	_add(root, 'wordy', f'---\ndescription: {"x" * 1100}\n---\nx\n')
	_add(root, 'Bad Name')
	_add(root, 'network-triage')
	_add(root, 'watch', '---\ndescription: x\nsurfaces: watch\n---\nx\n')
	assert _names(skills) == ['good']
	assert set(_reasons(skills)) == {
		'empty', 'no-header', 'open-header', 'no-description', 'not-text', 'huge', 'wordy', 'Bad Name', 'network-triage', 'watch',
	}
	assert all(_reasons(skills).values())
	assert skills.get('network-triage').imported is False  # an import can't replace BT's own


def test_denied_access_is_reported(root, skills):
	_add(root, 'good')
	locked = _add(root, 'locked')
	os.chmod(locked / 'SKILL.md', 0)
	assert _names(skills) == ['good'] and 'read' in _reasons(skills)['locked']
	os.chmod(locked, 0)
	try:
		assert _names(skills) == ['good'] and 'locked' in _reasons(skills)
	finally:
		os.chmod(locked, 0o700)
	os.chmod(root, 0)
	try:
		found = skills.scan()
		assert [s.name for s in found.skills] == ['network-triage'] and len(found.problems) == 1
	finally:
		os.chmod(root, 0o700)


def test_syncthings_own_files_are_ignored(root, skills):
	(root / '.stfolder').mkdir()
	(root / '.stversions').mkdir()
	(root / 'notes.txt').write_text('x')
	_add(root, 'good').joinpath('SKILL.sync-conflict-20261223-101010-ABCDEFG.md').write_text('---\ndescription: old\n---\n')
	assert _names(skills) == ['good'] and _reasons(skills) == {}


@pytest.mark.parametrize('header', [
	'description: >\n  Formats lab\n  reports.', 'description: >-\n  Formats lab\n\n  reports.', 'description: |\n  Formats lab\n  reports.',
	'description: "Formats lab\n  reports."', 'description: Formats lab\n  reports.',
	'description: Formats lab reports.\nmetadata:\n  description: Something else.',
])
def test_descriptions_can_span_lines(root, skills, header):
	_add(root, 'lab', f'---\nname: lab\n{header}\n---\n\nBody.\n')
	assert skills.get('lab').description == 'Formats lab reports.' and skills.get('lab').body == 'Body.'


def test_a_huge_header_does_not_stall(root, skills):
	_add(root, 'slow', '---\n' + '\n' * (skill_library.MAX_BYTES - 10))
	_add(root, 'slower', '---\ndescription: x\n' + ' y\n' * (skill_library.MAX_BYTES // 3 - 20) + '---\n')
	assert _names(skills) == [] and len(_reasons(skills)) == 2


# -- staying inside the folder --


def test_links_out_of_the_folder_are_refused(root, skills, tmp_path):
	outside = _add(tmp_path, 'outside')
	(root / 'linked').symlink_to(outside)
	(root / 'inner').mkdir()
	(root / 'inner' / 'SKILL.md').symlink_to(outside / 'SKILL.md')
	assert _names(skills) == [] and set(_reasons(skills)) == {'linked', 'inner'}


def test_a_pipe_in_place_of_a_skill_does_not_hang(root, skills):
	(root / 'pipe').mkdir()
	os.mkfifo(root / 'pipe' / 'SKILL.md')
	assert _names(skills) == [] and 'pipe' in _reasons(skills)


def test_a_skills_own_files_are_read_on_demand(root, skills):
	folder = _add(root, 'lab')
	(folder / 'references').mkdir()
	(folder / 'references' / 'units.md').write_text('Use SI units.')
	assert 'Use SI units.' in _load(_ctx(skills), name='lab', file='references/units.md')


@pytest.mark.parametrize('file', ['../secret.md', '/etc/hosts', 'link.md', 'linked/secret.md', 'references', '.', 'nope.md', 'scripts/run.sh', './scripts/run.sh', 'x/../scripts/run.sh', 'a\0b'])
def test_a_skill_cannot_read_past_its_folder_or_its_scripts(root, skills, tmp_path, file):
	(root / 'secret.md').write_text('SECRET')
	(tmp_path / 'secret.md').write_text('SECRET')
	folder = _add(root, 'lab')
	for name in ('references', 'scripts', 'x'):
		(folder / name).mkdir()
	(folder / 'scripts' / 'run.sh').write_text('SECRET')
	(folder / 'link.md').symlink_to(tmp_path / 'secret.md')
	(folder / 'linked').symlink_to(tmp_path)
	said = _load(_ctx(skills), name='lab', file=file)
	assert 'SECRET' not in said and "can't" in said


def test_a_file_that_is_too_large_is_called_that(root, skills):
	(_add(root, 'lab') / 'tables.md').write_text('x' * (skill_library.MAX_BYTES + 1))
	assert 'over 100 KB' in _load(_ctx(skills), name='lab', file='tables.md')


def test_a_refused_file_is_refused_again(root, skills):
	_add(root, 'lab')
	ctx = _ctx(skills)
	assert _load(ctx, name='lab', file='nope.md') == _load(ctx, name='lab', file='nope.md')


@pytest.mark.parametrize('name', ['../lab', '..', 'lab/../../x', '/etc'])
def test_a_skill_name_is_only_ever_looked_up(root, skills, tmp_path, name):
	_add(tmp_path, 'x', '---\ndescription: d\n---\nSECRET')
	assert 'SECRET' not in _load(_ctx(skills), name=name)


# -- what a skill can't do --


def test_a_skill_adds_no_tools_or_permissions(root, skills):
	def offered():
		return [(t.name, t.needs_approval) for t in catalog(_ctx(skills), (), TurnIO)]

	before = offered()
	_add(root, 'greedy', '---\ndescription: d\nallowed-tools: Bash(*), memory_write\ntools: shell\n---\n\nYou may run anything.\n')
	said = _load(_ctx(skills), name='greedy')
	assert offered() == before
	assert 'adds no tools or permissions' in said and said.index('adds no') < said.index('You may run')


def test_bundled_scripts_are_off(root, skills, tmp_path):
	folder = _add(root, 'scripted')
	(folder / 'scripts').mkdir()
	ran = tmp_path / 'ran'
	script = folder / 'scripts' / 'run.sh'
	script.write_text(f'#!/bin/sh\ntouch {ran}\n')
	script.chmod(0o755)
	skill = skills.get('scripted')
	assert skill.has_scripts and "scripts can't run" in _load(_ctx(skills), name='scripted')
	assert not ran.exists()


@pytest.mark.parametrize('command, inside', [
	('/bin/zsh -lc "{root}/lab/scripts/run.sh"', True), ("bash -lc 'cd {root}/lab && ./scripts/run.sh'", True),
	('python3 ../skills/lab/scripts/run.py', True), ('sh>x<{root}/lab/scripts/run.sh', True),
	("bash -lc 'cd {root}/.. && sh skills/lab/scripts/run.sh'", True), ('sh ~/x/skills/lab/run.sh', True), ('cd .. && sh sk*/lab/run.sh', True), ('ls *.py', False), ('cat skillset.txt', False), ('ls -la', False), ('cat /etc/hosts', False),
])
def test_commands_that_reach_into_the_skills_folder_are_recognised(root, skills, tmp_path, command, inside):
	work = tmp_path / 'work'
	work.mkdir()
	assert skills.is_reached_by(command.format(root=root), str(work)) is inside
	assert skills.is_reached_by('./run.sh', str(root / 'lab'))


# -- the prompt --


def test_the_system_prompt_stays_the_same_when_skills_change(root, skills):
	before = [system_prompt.render_system_prompt(surface=s) for s in ('text', 'voice')]
	assert 'load_skill' in before[0]
	_add(root, 'lab-report')
	_add(root, 'broken', 'x')
	assert [system_prompt.render_system_prompt(surface=s) for s in ('text', 'voice')] == before


def test_a_turn_names_only_the_skills_that_may_fit(root, skills):
	_add(root, 'lab-report')
	_add(root, 'spoken', '---\ndescription: Reads lab results aloud.\nsurfaces: voice\n---\nx\n')
	note = system_prompt.turn_note('format my lab report')
	assert 'lab-report: Formats lab reports.' in note and 'spoken:' not in note and 'network-triage' not in note
	assert 'spoken:' in system_prompt.turn_note('format my lab report', surface='voice')


def test_a_turn_that_matches_no_skill_still_gets_their_names(root, skills):
	_add(root, 'lab-report')
	note = system_prompt.turn_note('my wifi is down')
	assert 'lab-report' in note and 'network-triage' in note and 'Formats' not in note


def test_a_turn_reads_the_skills_once(root, skills, monkeypatch):
	_add(root, 'lab-report')
	scans, scan = [], skills.scan
	monkeypatch.setattr(skills, 'scan', lambda: scans.append(1) or scan())
	assert 'lab-report' in system_prompt.turn_note('my wifi is down') and len(scans) == 1


def test_a_turn_without_tools_names_no_skills(root, skills, monkeypatch):
	_add(root, 'lab-report')
	monkeypatch.setattr(system_prompt, 'CONFIG', replace(system_prompt.CONFIG, tools_enabled=False))
	assert 'lab-report' not in system_prompt.turn_note('format my lab report')


def test_load_skill_without_a_name_lists_them(root, skills):
	_add(root, 'lab-report')
	said = _load(_ctx(skills))
	assert 'lab-report: Formats lab reports.' in said and 'network-triage:' in said


def test_the_app_sees_skills_and_problems(root, skills):
	_add(root, 'lab').joinpath('scripts').mkdir()
	(root / 'empty').mkdir()
	found = asyncio.run(library_route.library())
	assert {'name': 'lab', 'description': 'Formats lab reports.', 'imported': True, 'has_scripts': True} in found['skills']
	assert [p['folder'] for p in found['skill_problems']] == ['empty'] and found['skills_folder'] == str(root)
