"""/runtime/v1/attachments: how an app hands over files before the message that sends them, and reads them back."""

from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.requests import ClientDisconnect

from bt.transcript import attachments
from bt.transcript.attachments import Declared, Refused
from bt.transcript.store import get_store

router = APIRouter()

SHA256 = re.compile(r"[0-9a-f]{64}")
MAX_ID_CHARS = 128  # as in gateway/direct.py
MAX_NAME_CHARS = 255


# In headers, so names stay out of the access log. Like the socket's hello, the profile only keeps apps apart.
def _declared(id: UUID, request: Request) -> tuple[str, Declared]:
	header = lambda name: request.headers.get(f"X-BT-{name}", "")
	profile, digest, size = header("Profile"), header("SHA256"), header("Size")
	# Control and direction characters would break up the line that names the file to a model.
	name = "".join(c if c.isprintable() else " " for c in unquote(header("Name"))).strip()[:MAX_NAME_CHARS]
	if not 0 < len(profile) <= MAX_ID_CHARS or not name or not SHA256.fullmatch(digest) or not re.fullmatch(r"[0-9]{1,12}", size):
		raise HTTPException(422, "BT didn't understand that upload.")
	if not int(size):
		raise HTTPException(422, "That file is empty.")
	if int(size) > attachments.MAX_BYTES:
		raise HTTPException(413, f"Files can be up to {attachments.MAX_BYTES // 1_000_000} MB.")
	return profile, Declared(str(id), name, int(size), digest)


@router.put("/runtime/v1/attachments/{id}")
async def upload(id: UUID, request: Request) -> dict[str, Any]:
	profile, declared = _declared(id, request)
	try:
		return await attachments.receive(get_store(), profile, declared, request.stream())
	except Refused as exc:
		raise HTTPException(exc.status, str(exc)) from None
	except ClientDisconnect:
		raise HTTPException(400, "The upload was cut off.") from None  # nobody is left to read this


@router.get("/runtime/v1/attachments/{id}")
async def download(id: UUID, request: Request) -> FileResponse:
	store = get_store()
	found = await asyncio.to_thread(attachments.readable, store, str(id), request.headers.get("X-BT-Profile"))
	file = attachments.path(store, found) if found else None
	if found is None or file is None or not file.is_file():
		raise HTTPException(404, "That file isn't here any more.")
	# Never shown as a page: a text file can hold HTML.
	return FileResponse(
		file, media_type=found["media_type"],
		headers={"X-Content-Type-Options": "nosniff", "Content-Disposition": "attachment"},
	)
