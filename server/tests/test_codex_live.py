import importlib.util
import os
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / 'scripts'
spec = importlib.util.spec_from_file_location('codex_live', SCRIPTS / 'codex_live.py')
codex_live = importlib.util.module_from_spec(spec)
spec.loader.exec_module(codex_live)


def test_prepare_env_keeps_codex_home_beside_the_configured_database(tmp_path, monkeypatch):
	# In the pod the signed-in codex-home sits beside /data/bt.sqlite3, not in the code folder.
	# prepare_env writes os.environ directly; a copy keeps that out of later tests.
	monkeypatch.setattr(os, 'environ', {**os.environ, 'BT_DB_PATH': str(tmp_path / 'bt.sqlite3')})
	codex_live.prepare_env()
	assert Path(os.environ['BT_DB_PATH']).parent == tmp_path
