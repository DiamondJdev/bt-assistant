"""Consistent SQLite backups, including committed writes still in the WAL, and the files their messages use."""

import argparse
from contextlib import closing
import hashlib
import os
import sqlite3
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from bt.transcript import attachments

# Nightly copies, so a week.
KEEP = 7
# The server may delete a file nobody sent between the database copy and its own copy. A newer copy won't name it.
TRIES = 3
STALE_SECS = 3600


def backup_database(source: Path, destination: Path) -> None:
	"""Raises if a file couldn't be copied. The database copy is kept even then: one bad file mustn't cost every conversation."""
	for left in reversed(range(TRIES)):
		if not (bad := _backup(source, destination, keep_anyway=not left)):
			return
	raise RuntimeError(f"Saved {destination.name}, but {bad} attachment(s) are missing or damaged")


def _backup(source: Path, destination: Path, keep_anyway: bool) -> int:
	"""How many files couldn't be copied. If any, the database copy is kept only when asked."""
	destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
	fd, temporary = tempfile.mkstemp(dir=destination.parent, suffix=".sqlite3.tmp")
	os.close(fd)
	try:
		with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as live:
			with closing(sqlite3.connect(temporary)) as backup:
				live.backup(backup)
				if backup.execute("PRAGMA integrity_check").fetchone() != ("ok",):
					raise RuntimeError("Backup integrity check failed")
				# A restored copy must start a new epoch, or apps would trust change numbers it never gave out.
				if backup.execute("SELECT 1 FROM sqlite_master WHERE name = 'feed'").fetchone():
					with backup:
						backup.execute("UPDATE feed SET epoch = NULL")
		bad = _copy_files(Path(temporary), source.parent / attachments.FOLDER, destination.parent / attachments.FOLDER)
		if not bad or keep_anyway:
			# Linking fails if the destination exists, preserving earlier backups.
			os.link(temporary, destination)
		return bad
	finally:
		Path(temporary).unlink(missing_ok=True)


def _file_names(database: Path) -> set[str]:
	# Immutable, or opening one would leave WAL files beside it. Nothing writes to a finished backup.
	with closing(sqlite3.connect(database.resolve().as_uri() + "?immutable=1", uri=True)) as conn:
		if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'attachments'").fetchone():
			return set()  # from before attachments
		return {row[0] for row in conn.execute("SELECT DISTINCT sha256 FROM attachments WHERE state = 'ready'")}


# Backups share one folder: a file is named after its contents, so it is copied once and never changes.
def _copy_files(database: Path, source: Path, destination: Path) -> int:
	bad = 0
	for name in sorted(_file_names(database)):
		if _intact(destination / name):
			continue
		try:
			data = (source / name).read_bytes()
		except OSError:
			data = b""  # never a real file: uploads can't be empty
		if hashlib.sha256(data).hexdigest() == name:
			attachments.write(destination / name, data)
		else:
			bad += 1
	return bad


def _intact(file: Path) -> bool:
	return file.is_file() and hashlib.sha256(file.read_bytes()).hexdigest() == file.name


def _prune(directory: Path) -> None:
	for left in directory.glob("*.sqlite3.tmp"):  # by a backup that was killed, unless one is still running
		if time.time() - left.stat().st_mtime > STALE_SECS:
			left.unlink(missing_ok=True)
	backups = sorted(directory.glob("bt-*.sqlite3"))
	for old in backups[:-KEEP]:
		old.unlink()
	try:
		used = {name for backup in backups[-KEEP:] for name in _file_names(backup)}
	except sqlite3.DatabaseError:
		print("Kept every attachment: an older backup can't be read")
		return
	files = directory / attachments.FOLDER
	for file in files.iterdir() if files.is_dir() else ():
		if file.name not in used:
			file.unlink()


def main() -> None:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("source", type=Path)
	parser.add_argument("directory", type=Path)
	args = parser.parse_args()
	name = datetime.now(timezone.utc).strftime("bt-%Y%m%dT%H%M%S%f.sqlite3")
	destination = args.directory / name
	try:
		backup_database(args.source, destination)
	finally:
		_prune(args.directory)
	print(destination)


if __name__ == "__main__":
	main()
