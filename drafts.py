"""Drafts written outside the app, for the app to pick up.

A Claude session (apport-mcp, see agent_token.py) leaves a draft here; the app fetches the list,
moves each draft into its own draft bar and deletes it here. Nothing in this module sends: the draft
goes out only when the user opens it in the app and sends it like any other. A reply or forward
names its original (item + box) and gets the quote at send time, as from the app. Own files go up
first through POST /api/compose/uploads, the same way the app adds them; the draft only lists the
upload ids. A forward keeps all attachments of the original unless it names fewer.

Drafts wait per user in APPORT_STATE_DIR/drafts.json (drafts-<user>.json for other users).
"""

from __future__ import annotations

import html
import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

import compose
import inbox
import users

router = APIRouter()

MAX_DRAFTS = 50
_lock = threading.Lock()


class DraftIn(BaseModel):
    # Optional for a reply or forward: then the account the original came to.
    accountId: str = Field("", max_length=200)
    to: list[str] = Field([], max_length=50)
    cc: list[str] = Field([], max_length=50)
    bcc: list[str] = Field([], max_length=50)
    subject: str = Field("", max_length=1000)
    # Either HTML or plain text; plain text becomes paragraphs.
    html: str = Field("", max_length=500_000)
    text: str = Field("", max_length=200_000)
    mode: str = "new"
    item: str | None = Field(None, max_length=500)
    box: str = "inbox"
    # Ids from POST /api/compose/uploads.
    uploads: list[str] = Field([], max_length=20)
    # Forward only: indexes of the original's attachments to keep; None keeps all.
    forwardAttachments: list[int] | None = Field(None, max_length=100)


def _file() -> Path:
    return Path(os.environ.get("APPORT_STATE_DIR", "/data")) / f"{users.state_name('drafts')}.json"


def _load() -> list[dict[str, Any]]:
    try:
        stored = json.loads(_file().read_text())
    except (OSError, ValueError):
        return []
    return stored if isinstance(stored, list) else []


def _store(drafts: list[dict[str, Any]]) -> None:
    path = _file()
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(drafts, ensure_ascii=False))
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def _text_html(text: str) -> str:
    paragraphs = [part.strip("\n") for part in text.replace("\r\n", "\n").split("\n\n")]
    return "".join(f"<div>{html.escape(part).replace(chr(10), '<br>')}</div><div><br></div>" for part in paragraphs if part.strip())


@router.post("/api/drafts", status_code=201)
def create_draft(body: DraftIn, request: Request) -> dict[str, Any]:
    if body.mode not in compose.MODES:
        raise HTTPException(status_code=400, detail="Unknown mode")
    if body.html and body.text:
        raise HTTPException(status_code=400, detail="Either html or text")
    # A reply or forward fills what was left empty the way the app does (compose_start): account,
    # recipients, subject. The quote is added when the user sends.
    forward: list[int] = []
    if body.mode != "new":
        if not body.item:
            raise HTTPException(status_code=400, detail="Reply or forward without the original")
        start = compose.compose_start(body.item, body.mode, body.box)
        body.accountId = body.accountId or start["accountId"]
        if not (body.to or body.cc or body.bcc):
            body.to, body.cc = start["to"], start["cc"]
        body.subject = body.subject or start["subject"]
        if body.mode == "forward":
            available = [attachment["index"] for attachment in start["attachments"]]
            forward = available if body.forwardAttachments is None else [i for i in available if i in body.forwardAttachments]
    elif body.forwardAttachments:
        raise HTTPException(status_code=400, detail="forwardAttachments only for a forward")
    accounts = {account.id: account for account in inbox.load_accounts()}
    if body.accountId not in accounts:
        raise HTTPException(status_code=400, detail="Unknown account")
    # Same checks as sending, so the draft does not fail only when the user sends it.
    to, cc, bcc = compose._recipients(body.to), compose._recipients(body.cc), compose._recipients(body.bcc)
    if body.mode != "forward" and not (to or cc or bcc):
        raise HTTPException(status_code=400, detail="No recipient")
    uploads = []
    for upload_id in dict.fromkeys(body.uploads):
        # Raises 400/404 for a malformed, expired or foreign id.
        filename, _, data = compose._load_upload(upload_id)
        uploads.append({"id": upload_id, "filename": filename, "sizeBytes": len(data)})
    draft = {
        "id": str(uuid.uuid4()),
        "createdAt": int(time.time() * 1000),
        "source": "claude" if getattr(request.state, "agent", False) else "api",
        "accountId": body.accountId,
        "to": body.to,
        "cc": body.cc,
        "bcc": body.bcc,
        "subject": body.subject.replace("\x00", ""),
        "html": body.html or _text_html(body.text),
        "mode": body.mode,
        "item": body.item if body.mode != "new" else None,
        "box": body.box,
        "uploads": uploads,
        "forwardAttachments": forward,
    }
    with _lock:
        drafts = _load()
        if len(drafts) >= MAX_DRAFTS:
            raise HTTPException(status_code=409, detail=f"Already {MAX_DRAFTS} drafts waiting")
        drafts.append(draft)
        _store(drafts)
    print(f"drafts: created {draft['id']} source={draft['source']} account={accounts[body.accountId].name} mode={body.mode} uploads={len(uploads)}", flush=True)
    return {"id": draft["id"]}


@router.get("/api/drafts")
def list_drafts() -> dict[str, Any]:
    with _lock:
        return {"drafts": _load()}


@router.delete("/api/drafts/{draft_id}")
def delete_draft(draft_id: str) -> dict[str, bool]:
    with _lock:
        drafts = _load()
        kept = [draft for draft in drafts if draft.get("id") != draft_id]
        if len(kept) == len(drafts):
            raise HTTPException(status_code=404, detail="Unknown draft")
        _store(kept)
    print(f"drafts: removed {draft_id}", flush=True)
    return {"success": True}
