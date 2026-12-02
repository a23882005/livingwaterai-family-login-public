"""Arthur login registration, exact-copy synchronization, and menu work gate.

The host supplies the real password verifier, the verified Arthur Space file
and its conditional writer, and conversation evidence from the platform. The
host must never fill those interfaces from chat text or a pasted receipt.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import re
from typing import Callable, Protocol
from zoneinfo import ZoneInfo

from family_login_check import LoginRecord, LoginStore

HOUSEHOLD = "Arthur"
ACCOUNT = "AR"
SPACE_FILENAME = "Arthur登入檔對話驗證檔.md"
_SUCCESS_TITLE = "🌿 Arthur，登入成功！"
_LOGIN_NUMBER_LABEL = "本次登入編號："
_TAIPEI = ZoneInfo("Asia/Taipei")


@dataclass(frozen=True, repr=False)
class VerifiedLoginReceipt:
    conversation_id: str
    key: str
    client_id: str
    expires_at: datetime


@dataclass(frozen=True, repr=False)
class VerifiedLoginReply:
    receipt: VerifiedLoginReceipt
    message: str


def _success_reply(receipt: VerifiedLoginReceipt) -> VerifiedLoginReply:
    deadline = receipt.expires_at.astimezone(_TAIPEI)
    date = f"{deadline.year} 年 {deadline.month} 月 {deadline.day} 日 {deadline:%H:%M:%S}"
    message = (
        f"{_SUCCESS_TITLE}\n\n"
        "已完成本人驗密、24 小時登記及登入證明讀回確認。 ✅\n\n"
        f"{_LOGIN_NUMBER_LABEL}{receipt.key}\n\n"
        f"有效至 **{date}（台灣時間）**。\n\n"
        "☰ **Menu**：輸入「Menu」展開功能選單。\n\n"
        "💡 **操作小幫手**：輸入「操作小幫手」查看使用指南。"
    )
    return VerifiedLoginReply(receipt, message)


def _read_login_number(message: str) -> str | None:
    lines = message.splitlines()
    if not lines or lines[0] != _SUCCESS_TITLE:
        return None
    numbers = [line.removeprefix(_LOGIN_NUMBER_LABEL)
               for line in lines if line.startswith(_LOGIN_NUMBER_LABEL)]
    if len(numbers) != 1 or not re.fullmatch(r"Arthur[0-9]{14}", numbers[0]):
        return None
    return numbers[0]


class ConversationEvidence(Protocol):
    def current_conversation_id(self) -> str | None:
        """Return the platform-supplied current conversation identity."""

    def record_verified_login(self, reply: VerifiedLoginReply) -> None:
        """Record the verified login reply and its visible text for its source chat."""

    def read_verified_login(self) -> VerifiedLoginReply | None:
        """Read the original login reply, with its platform-verified provenance."""

    def record_pending_sync(self, registered: "RegisteredLogin") -> None:
        """Keep confirmed GitHub registration privately in this original conversation."""

    def read_pending_sync(self) -> "RegisteredLogin | None":
        """Recover the same operation from the trusted original conversation."""


class ArthurSpaceCopy(Protocol):
    def read(self) -> tuple[str | None, str]:
        """Read exact UTF-8 text from the independently verified Arthur file."""

    def replace(self, version: str, markdown: str) -> bool:
        """Replace the known file only at its observed version."""


@dataclass(frozen=True, repr=False)
class PreparedLogin:
    conversation_id: str
    record: LoginRecord
    github_version: str


@dataclass(frozen=True, repr=False)
class RegisteredLogin:
    receipt: VerifiedLoginReceipt
    markdown: str


@dataclass(frozen=True, repr=False)
class ArthurMenuAuthorization:
    client_id: str
    expires_at: datetime
    clock: Callable[[], datetime]
    user_id: str = ACCOUNT

    def require_login(self):
        if self.clock() >= self.expires_at:
            raise PermissionError("ARTHUR_LOGIN_EXPIRED")
        return self.user_id


@dataclass(frozen=True)
class Outcome:
    status: str
    message: str | None = None
    auth: ArthurMenuAuthorization | None = None


class ArthurLogin:
    def __init__(
        self,
        *,
        client_id: str,
        verify_password: Callable[[str], datetime],
        github: LoginStore,
        space: ArthurSpaceCopy | None,
        conversation: ConversationEvidence,
        save_workspace_copy: Callable[[str], str],
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ):
        self.client_id = client_id
        self.verify_password = verify_password
        self.github = github
        self.space = space
        self.conversation = conversation
        self.save_workspace_copy = save_workspace_copy
        self.clock = clock

    def prepare_login(self, password: str) -> PreparedLogin:
        """Verify once and reserve the candidate Key and original 24 hours."""
        conversation_id = self.conversation.current_conversation_id()
        if not conversation_id or self.space is None:
            raise RuntimeError("ARTHUR_LOGIN_DESTINATION_OR_CONTEXT_UNVERIFIED")
        record = LoginRecord.from_verified_at(self.verify_password(password), household=HOUSEHOLD)
        previous, version = self.github.read(HOUSEHOLD)
        previous_key = LoginRecord.parse(previous).key.removeprefix(HOUSEHOLD)
        if previous_key and previous_key >= record.key.removeprefix(HOUSEHOLD):
            raise RuntimeError("ARTHUR_LOGIN_KEY_ALREADY_USED_OR_OLDER")
        return PreparedLogin(conversation_id, record, version)

    def register_login(self, pending: PreparedLogin) -> RegisteredLogin:
        """Write the prepared registration once and require actual GitHub readback."""
        if pending.conversation_id != self.conversation.current_conversation_id():
            raise PermissionError("ARTHUR_LOGIN_CONVERSATION_MISMATCH")
        if self.clock() >= pending.record.effective_deadline():
            raise PermissionError("ARTHUR_LOGIN_EXPIRED")
        if not self.github.compare_and_set(HOUSEHOLD, pending.github_version, pending.record.render()):
            raise RuntimeError("ARTHUR_GITHUB_REGISTRATION_CONFLICT")
        markdown, _ = self.github.read(HOUSEHOLD)
        if LoginRecord.parse(markdown) != pending.record:
            raise RuntimeError("ARTHUR_GITHUB_REGISTRATION_READBACK_MISMATCH")
        receipt = VerifiedLoginReceipt(
            pending.conversation_id, pending.record.key, self.client_id, pending.record.effective_deadline()
        )
        registered = RegisteredLogin(receipt, markdown)
        self.conversation.record_pending_sync(registered)
        return registered

    def _sync_copy(self, markdown: str) -> str | None:
        """Use the observed Space version and recheck GitHub around the write."""
        if self.space is None:
            return "SPACE_DESTINATION_UNVERIFIED"
        try:
            observed, version = self.space.read()
            if self.github.read(HOUSEHOLD)[0] != markdown:
                return "GITHUB_REGISTRATION_CHANGED"
            if observed != markdown and not self.space.replace(version, markdown):
                return "SPACE_COPY_PENDING"
            if self.space.read()[0] != markdown:
                return "SPACE_COPY_PENDING"
            if self.github.read(HOUSEHOLD)[0] != markdown:
                return "GITHUB_REGISTRATION_CHANGED"
        except OSError:
            return "SPACE_COPY_PENDING"
        return None

    def finish_login(self, registered: RegisteredLogin) -> Outcome:
        """Retry this step with the same registered login after a sync interruption."""
        receipt = registered.receipt
        if (receipt.conversation_id != self.conversation.current_conversation_id()
                or receipt.client_id != self.client_id):
            return Outcome("CONVERSATION_MISMATCH")
        record = LoginRecord.parse(registered.markdown)
        if not self._matches(receipt, record) or record.status != "登入":
            return Outcome("GITHUB_REGISTRATION_CHANGED")
        if self.clock() >= receipt.expires_at:
            return Outcome("LOGIN_EXPIRED")
        pending = self._sync_copy(registered.markdown)
        if pending:
            return Outcome(pending)
        try:
            if self.save_workspace_copy(registered.markdown) != registered.markdown:
                return Outcome("WORKSPACE_COPY_PENDING")
            reply = _success_reply(receipt)
            self.conversation.record_verified_login(reply)
            if self.conversation.read_verified_login() != reply:
                return Outcome("CONVERSATION_RECEIPT_PENDING")
        except OSError:
            return Outcome("LOGIN_READBACK_PENDING")
        if self.github.read(HOUSEHOLD)[0] != registered.markdown:
            return Outcome("GITHUB_REGISTRATION_CHANGED")
        if self.clock() >= receipt.expires_at:
            return Outcome("LOGIN_EXPIRED")
        return Outcome("LOGIN_CONFIRMED", reply.message)

    def retry_sync(self) -> Outcome:
        registered = self.conversation.read_pending_sync()
        if registered is None:
            return Outcome("ORIGINAL_CONVERSATION_RECEIPT_UNAVAILABLE")
        return self.finish_login(registered)

    def _verified_receipt(self) -> VerifiedLoginReceipt | None:
        try:
            current = self.conversation.current_conversation_id()
            reply = self.conversation.read_verified_login() if current else None
        except OSError:
            return None
        if not isinstance(reply, VerifiedLoginReply):
            return None
        receipt = reply.receipt
        if (
            not isinstance(receipt, VerifiedLoginReceipt)
            or receipt.conversation_id != current
            or receipt.client_id != self.client_id
            or not isinstance(reply.message, str)
            or _read_login_number(reply.message) != receipt.key
        ):
            return None
        return receipt

    @staticmethod
    def _matches(receipt: VerifiedLoginReceipt, record: LoginRecord) -> bool:
        return (
            record.key.startswith(HOUSEHOLD)
            and record.key == receipt.key
            and record.effective_deadline() == receipt.expires_at
        )

    def authorize_work(self) -> Outcome:
        """Read Space then GitHub once on a normal, active work entry."""
        receipt = self._verified_receipt()
        if receipt is None:
            return Outcome("ORIGINAL_CONVERSATION_RECEIPT_UNAVAILABLE")
        if self.space is None:
            return Outcome("SPACE_DESTINATION_UNVERIFIED")
        try:
            space_text, _ = self.space.read()
        except OSError:
            return Outcome("SPACE_COPY_UNAVAILABLE")
        markdown, _ = self.github.read(HOUSEHOLD)
        record = LoginRecord.parse(markdown)
        if not self._matches(receipt, record):
            return Outcome("GITHUB_REGISTRATION_CHANGED")
        if record.status != "登入":
            pending = self._sync_copy(markdown)
            return Outcome(pending or "LOGIN_INACTIVE")
        if self.clock() >= receipt.expires_at:
            return self._close(receipt, "逾時")
        if space_text != markdown:
            return Outcome("SPACE_COPY_MISMATCH")
        if self.clock() >= receipt.expires_at:
            return self._close(receipt, "逾時")
        return Outcome("MENU_WORK_AUTHORIZED", auth=ArthurMenuAuthorization(
            receipt.client_id, receipt.expires_at, self.clock
        ))

    def resume(self) -> Outcome:
        """Retain the existing isolated Menu 12 entry result contract."""
        result = self.authorize_work()
        if result.auth is None:
            return result
        return replace(result, status="MENU12_AUTHORIZED")

    def logout(self) -> Outcome:
        receipt = self._verified_receipt()
        if receipt is None:
            return Outcome("ORIGINAL_CONVERSATION_RECEIPT_UNAVAILABLE")
        status = "逾時" if self.clock() >= receipt.expires_at else "登出"
        return self._close(receipt, status)

    def _close(self, receipt: VerifiedLoginReceipt, status: str) -> Outcome:
        markdown, version = self.github.read(HOUSEHOLD)
        record = LoginRecord.parse(markdown)
        if not self._matches(receipt, record):
            return Outcome("GITHUB_REGISTRATION_CHANGED")
        if record.status == "登入":
            closed = replace(record, status=status)
            if not self.github.compare_and_set(HOUSEHOLD, version, closed.render()):
                return Outcome("GITHUB_REGISTRATION_CHANGED")
            markdown, _ = self.github.read(HOUSEHOLD)
            record = LoginRecord.parse(markdown)
            if record != closed:
                return Outcome("GITHUB_REGISTRATION_CHANGED")
        pending = self._sync_copy(markdown)
        return Outcome(pending or record.status)
