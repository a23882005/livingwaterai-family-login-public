"""Track Arthur's menu continuation. Private authorization belongs to its provider."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re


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
class ClaimPrompt:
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

    def verify(self, actual):
        if actual.record != self.record:
            raise ValueError("ARTHUR_GITHUB_READBACK_MISMATCH")


def prompt_to_login(snapshot):
    return ClaimPrompt(snapshot)


def prepare_login(prompt, current, *, confirmed, now):
    """Prepare a GitHub selection change after explicit confirmation in this chat."""
    if confirmed is not True:
        return None
    if prompt.snapshot != current:
        raise PermissionError("ARTHUR_SELECTION_CHANGED")
    if now.utcoffset() is None:
        raise ValueError("ARTHUR_TIMEZONE_REQUIRED")
    key = "Arthur" + now.astimezone(_TAIPEI).strftime("%Y%m%d%H%M%S")
    if key <= current.record.key:
        raise ValueError("ARTHUR_LOGIN_NUMBER_NOT_YET_UNIQUE")
    return Change(current.version, LoginRecord(key, "登入"))


def complete_login(change, actual):
    """Return the visible continuation receipt after GitHub readback."""
    change.verify(actual)
    if actual.record.status != "登入":
        raise PermissionError("ARTHUR_CONVERSATION_NO_LONGER_ACTIVE")
    return f"{_HEADER}\n{actual.record.key}"


def receipt_number(message):
    if not isinstance(message, str):
        raise ValueError("ARTHUR_LOGIN_RECEIPT_FORMAT")
    lines = message.splitlines()
    if len(lines) < 2 or lines[0].rstrip() != _HEADER or not _KEY.fullmatch(lines[1]):
        raise ValueError("ARTHUR_LOGIN_RECEIPT_FORMAT")
    return lines[1]


def check_continuation(latest_receipt, snapshot):
    """Check the latest assistant receipt selected by the caller for this work.

    Success returns no credential or permission to read or write private data.
    """
    if latest_receipt is None:
        raise PermissionError("ARTHUR_ORIGINAL_LOGIN_REPLY_MISSING")
    number = receipt_number(latest_receipt)
    if snapshot.record.status != "登入":
        raise PermissionError("ARTHUR_CONVERSATION_NO_LONGER_ACTIVE")
    if snapshot.record.key != number:
        raise PermissionError("ARTHUR_LOGIN_RECEIPT_MISMATCH")


def prepare_logout(latest_receipt, snapshot):
    check_continuation(latest_receipt, snapshot)
    return Change(snapshot.version, LoginRecord(snapshot.record.key, "登出"))
