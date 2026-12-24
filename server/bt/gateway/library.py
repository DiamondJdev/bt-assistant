"""/library: what the Mac's Settings shows of memories and skills. Changes go through commands."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, HTTPException

from bt.library import get_memory
from bt.skill_library import get_skills

router = APIRouter()


@router.get("/library")
async def library() -> dict[str, Any]:
	return await asyncio.to_thread(_read)


def _read() -> dict[str, Any]:
	skills = get_skills()
	found = skills.scan()
	try:
		memories = get_memory().index()
	except OSError as exc:
		# An empty list would say there are none.
		raise HTTPException(503, "BT can't read its memory folder.") from exc
	return {
		"memories": [asdict(memory) for memory in memories],
		"skills": [
			{"name": s.name, "description": s.description, "imported": s.imported, "has_scripts": s.has_scripts}
			for s in found.skills
		],
		"skill_problems": [asdict(problem) for problem in found.problems],
		"skills_folder": str(skills.root),
	}
