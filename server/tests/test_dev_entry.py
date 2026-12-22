import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent


# A fresh process, because bt.config caches its first read.
def dev_config(home: Path, server: Path = SERVER, **extra: str) -> dict:
	code = (
		"import json, bt.dev_entry; bt.dev_entry.isolate(); from bt.main import CONFIG as c; "
		"print(json.dumps({k: getattr(c, k) for k in "
		"('db_path', 'memory_dir', 'claude_cwd', 'codex_home', 'port', 'mcp_token', 'operator_name')}))"
	)
	env = {k: v for k, v in os.environ.items() if not k.startswith("BT_")}
	env |= {"HOME": str(home), "PYTHONPATH": str(server), **extra}
	out = subprocess.run(
		[sys.executable, "-c", code], env=env, cwd=home, capture_output=True, text=True, check=True
	)
	return json.loads(out.stdout.splitlines()[-1])


def test_dev_hub_keeps_its_state_apart(tmp_path):
	config = dev_config(tmp_path)
	root = str(tmp_path / ".bt-dev")
	for key in ("db_path", "memory_dir", "claude_cwd", "codex_home"):
		assert config[key].startswith(root + os.sep), key
	assert config["port"] == 8081
	assert (tmp_path / ".bt-dev").stat().st_mode & 0o777 == 0o700


def test_dev_hub_reads_env_dev_and_never_the_production_env(tmp_path):
	# A copied checkout, because the env files are found next to the code.
	server = tmp_path / "server"
	shutil.copytree(SERVER / "bt", server / "bt", ignore=shutil.ignore_patterns("__pycache__"))
	(server / ".env").write_text(f"BT_DB_PATH=/production.sqlite3\nBT_MCP_TOKEN={'p' * 40}\n")
	(server / ".env.dev").write_text("BT_OPERATOR_NAME=tester\n")
	config = dev_config(tmp_path, server)
	assert config["operator_name"] == "tester"
	assert config["mcp_token"] is None
	assert config["db_path"] != "/production.sqlite3"


def test_main_loads_only_the_named_env_file(tmp_path):
	named = tmp_path / "named.env"
	named.write_text("BT_OPERATOR_NAME=named\n")
	code = "from bt.main import CONFIG; print(CONFIG.operator_name)"
	env = {k: v for k, v in os.environ.items() if not k.startswith("BT_")}
	env |= {"PYTHONPATH": str(SERVER), "BT_ENV_FILE": str(named)}
	out = subprocess.run([sys.executable, "-c", code], env=env, cwd=tmp_path, capture_output=True, text=True, check=True)
	assert out.stdout.strip() == "named"


def test_shell_values_still_win(tmp_path):
	config = dev_config(tmp_path, BT_DB_PATH=str(tmp_path / "mine.sqlite3"))
	assert config["db_path"] == str(tmp_path / "mine.sqlite3")
