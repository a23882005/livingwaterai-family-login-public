"""Arthur's conversation selection, separate from project access control."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from uuid import uuid4


_TAIPEI = timezone(timedelta(hours=8))
_KEY = re.compile(r"Arthur[0-9]{14}")
_HEADER = "登入成功｜本次登入編號："


@dataclass(frozen=True)
class LoginRecord:
    key: str
    status: str

    @classmethod
    def parse(cls, markdown):
        match = re.fullmatch(r"Key (Arthur[0-9]{14})\nStatus (登入|登出)\n?", markdown)
        if match is None:
            raise ValueError("ARTHUR_RECORD_FORMAT")
        return cls(*match.groups())

    def markdown(self):
        return f"Key {self.key}\nStatus {self.status}\n"


@dataclass(frozen=True)
class Snapshot:
    version: str
    record: LoginRecord

    @classmethod
    def from_github(cls, payload):
        if payload.get("encoding") != "utf-8" or not payload.get("sha"):
            raise ValueError("ARTHUR_GITHUB_RECORD_UNAVAILABLE")
        return cls(payload["sha"], LoginRecord.parse(payload["content"]))


@dataclass(frozen=True)
class Connection:
    """Supplied only by the host, bound to the original conversation."""

    conversation_id: str
    key: str


class PrivateConversation:
    """Use the host's private work directory for this conversation only."""

    def __init__(self, workspace):
        root = Path(workspace).absolute()
        if not root.is_dir() or root.resolve() != root:
            raise PermissionError("ARTHUR_PRIVATE_WORKSPACE_UNAVAILABLE")
        self.path = root / ".arthur-active-conversation.json"

    def load(self):
        if self.path.is_symlink():
            raise PermissionError("ARTHUR_PRIVATE_WORKSPACE_UNAVAILABLE")
        try:
            fields = json.loads(self.path.read_bytes())
        except FileNotFoundError:
            return None
        if not re.fullmatch(r"[0-9a-f]{32}", fields.get("conversation_id", "")) or not _KEY.fullmatch(fields.get("key", "")):
            raise PermissionError("ARTHUR_PRIVATE_WORKSPACE_UNAVAILABLE")
        return Connection(fields["conversation_id"], fields["key"])

    def save(self, connection):
        if self.path.is_symlink():
            raise PermissionError("ARTHUR_PRIVATE_WORKSPACE_UNAVAILABLE")
        with NamedTemporaryFile(dir=self.path.parent, delete=False) as tempfile:
            temporary = Path(tempfile.name)
            body = {"conversation_id": connection.conversation_id, "key": connection.key}
            try:
                tempfile.write(json.dumps(body).encode("utf-8"))
                tempfile.flush()
                os.replace(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)

    def fresh_id(self):
        return uuid4().hex


@dataclass(frozen=True)
class ClaimPrompt:
    conversation_id: str
    snapshot: Snapshot

    @property
    def message(self):
        if self.snapshot.record.status == "登入":
            return "已有對話登入。要把登入切換到這個對話嗎？"
        return "要在這個對話登入嗎？"


@dataclass(frozen=True)
class Change:
    version: str
    record: LoginRecord
    conversation_id: str

    def verify(self, actual):
        if actual.record != self.record:
            raise ValueError("ARTHUR_GITHUB_READBACK_MISMATCH")


def prompt_to_login(conversation_id, snapshot):
    if not conversation_id:
        raise PermissionError("ARTHUR_CONVERSATION_SOURCE_UNAVAILABLE")
    return ClaimPrompt(conversation_id, snapshot)


def prepare_login(prompt, current_conversation_id, current, *, confirmed, now):
    """Call only for an explicit answer to the host's own current prompt."""
    if confirmed is not True:
        return None
    if not current_conversation_id or prompt.conversation_id != current_conversation_id:
        raise PermissionError("ARTHUR_CONVERSATION_MISMATCH")
    if prompt.snapshot != current:
        raise PermissionError("ARTHUR_SELECTION_CHANGED")
    if now.utcoffset() is None:
        raise ValueError("ARTHUR_TIMEZONE_REQUIRED")
    key = "Arthur" + now.astimezone(_TAIPEI).strftime("%Y%m%d%H%M%S")
    if key <= current.record.key:
        raise ValueError("ARTHUR_LOGIN_NUMBER_NOT_YET_UNIQUE")
    return Change(current.version, LoginRecord(key, "登入"), current_conversation_id)


def complete_login(change, actual, current_conversation_id, *, save_connection):
    """Persist trusted host evidence before returning a visible receipt."""
    change.verify(actual)
    if (current_conversation_id != change.conversation_id
            or not current_conversation_id or actual.record.status != "登入"):
        raise PermissionError("ARTHUR_CONVERSATION_SOURCE_UNAVAILABLE")
    save_connection(Connection(current_conversation_id, actual.record.key))
    return f"{_HEADER}\n{actual.record.key}"


def receipt_number(message):
    lines = message.splitlines()
    if len(lines) < 2 or lines[0].rstrip() != _HEADER or not _KEY.fullmatch(lines[1]):
        raise ValueError("ARTHUR_LOGIN_RECEIPT_FORMAT")
    return lines[1]


@dataclass(frozen=True)
class MenuAuthorization:
    client_id: str
    user_id: str = "AR"

    def require_login(self):
        return self.user_id


@dataclass(frozen=True)
class OriginalLoginReply:
    """A native login reply whose origin is verified by the conversation host."""

    conversation_id: str
    text: str


def authorize(verified_replies, current_conversation_id, snapshot, *, client_id):
    """Authorize menu 12 using original replies, in oldest-to-newest order."""
    if not current_conversation_id or verified_replies is None:
        raise PermissionError("ARTHUR_CONVERSATION_SOURCE_UNAVAILABLE")
    latest_reply = next(
        (
            reply for reply in reversed(verified_replies)
            if isinstance(reply, OriginalLoginReply)
            and reply.conversation_id == current_conversation_id
        ),
        None,
    )
    if latest_reply is None:
        raise PermissionError("ARTHUR_ORIGINAL_LOGIN_REPLY_MISSING")
    number = receipt_number(latest_reply.text)
    if snapshot.record.status != "登入":
        raise PermissionError("ARTHUR_CONVERSATION_NO_LONGER_ACTIVE")
    if snapshot.record.key != number:
        raise PermissionError("ARTHUR_LOGIN_RECEIPT_MISMATCH")
    return MenuAuthorization(client_id)


def authorize_private_connection(connection, current_conversation_id, original_receipt, snapshot, *, client_id):
    if (not isinstance(connection, Connection) or not current_conversation_id
            or connection.conversation_id != current_conversation_id):
        raise PermissionError("ARTHUR_CONVERSATION_SOURCE_UNAVAILABLE")
    if receipt_number(original_receipt) != connection.key:
        raise PermissionError("ARTHUR_LOGIN_RECEIPT_MISMATCH")
    if snapshot.record != LoginRecord(connection.key, "登入"):
        raise PermissionError("ARTHUR_CONVERSATION_NO_LONGER_ACTIVE")
    return MenuAuthorization(client_id)


def prepare_logout(connection, current_conversation_id, original_receipt, snapshot, *, client_id):
    authorize_private_connection(connection, current_conversation_id, original_receipt, snapshot, client_id=client_id)
    return Change(snapshot.version, LoginRecord(snapshot.record.key, "登出"), current_conversation_id)
