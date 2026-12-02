"""Register Arthur's login and authorize work from its original conversation."""

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import re
from typing import Callable, Iterable, Protocol
from uuid import uuid4

from family_login_check import LoginRecord, LoginStore
from family_login_store import LoginStoreError
from menu_work import BoundWorkAuthorization, MenuWork

HOUSEHOLD = "Arthur"
ACCOUNT = "AR"
_SUCCESS_HEADER = "登入成功｜本次登入編號："
_STORE_ERRORS = (LoginStoreError, OSError, ValueError)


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


def _read_login_number(message: str) -> str | None:
    lines = message.splitlines()
    if len(lines) < 2:
        return None
    header = lines[0].rstrip(" \t").removesuffix("\\")
    if header != _SUCCESS_HEADER:
        return None
    key = lines[1].rstrip(" \t")
    return key if re.fullmatch(r"Arthur[0-9]{14}", key) else None


@dataclass(frozen=True, repr=False)
class PreparedLogin:
    receipt: VerifiedLoginReceipt
    record: LoginRecord
    operation_id: str


class ConversationEvidence(Protocol):
    """Store and load evidence using identities authenticated by the chat host."""

    def current_conversation_id(self) -> str | None: ...

    def record_pending_login(self, pending: PreparedLogin) -> None:
        """Persist the successful verification privately before any GitHub write."""

    def read_pending_login(self) -> PreparedLogin | None: ...

    def record_verified_login(self, reply: VerifiedLoginReply) -> None:
        """Record the verified success reply and its original chat identity."""

    def verified_replies_newest_first(self) -> Iterable[VerifiedLoginReply]:
        """Yield host-verified password confirmations in reverse order.

        Bind the original assistant message to its verification and originating
        chat. A displayed transcript alone cannot supply this binding. Never
        promote quoted, pasted or inherited messages to this chat's evidence.
        """


class ArthurRegistrationStore(LoginStore, Protocol):
    def write_observed(self, household: str, *, previous: str, version: str,
                       markdown: str, operation_id: str | None = None) -> bool:
        """Write at the observed version and identify a new login attempt when supplied."""

    def latest_registration_is(self, household: str, operation_id: str) -> bool:
        """Confirm the most recent write of this file belongs to this retry."""


@dataclass(frozen=True, repr=False)
class ArthurMenuAuthorization:
    conversation_id: str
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


class _ReadOnlyMenu12:
    def __init__(self, auth: BoundWorkAuthorization, select_target: Callable[[BoundWorkAuthorization], object]):
        self.auth = auth
        self.select_target = select_target

    def select(self, number, *, payload=None):
        if number != 12 or payload is not None:
            raise ValueError("ARTHUR_READONLY_MENU12_ONLY")
        return self.select_target(self.auth)


class ArthurLogin:
    def __init__(
        self,
        *,
        client_id: str,
        verify_password: Callable[[str], datetime],
        github: ArthurRegistrationStore,
        conversation: ConversationEvidence,
        save_workspace_copy: Callable[[str], str],
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ):
        self.client_id = client_id
        self.verify_password = verify_password
        self.github = github
        self.conversation = conversation
        self.save_workspace_copy = save_workspace_copy
        self.clock = clock

    def prepare_login(self, password: str) -> PreparedLogin:
        """Verify once and retain the original registration before contacting GitHub."""
        conversation_id = self.conversation.current_conversation_id()
        if not conversation_id:
            raise RuntimeError("ARTHUR_LOGIN_CONTEXT_UNVERIFIED")
        record = LoginRecord.from_verified_at(self.verify_password(password), household=HOUSEHOLD)
        receipt = VerifiedLoginReceipt(conversation_id, record.key, self.client_id, record.effective_deadline())
        pending = PreparedLogin(receipt, record, uuid4().hex)
        self.conversation.record_pending_login(pending)
        return pending

    def retry_login(self) -> Outcome:
        """Complete an already verified attempt, preserving its original Key and time."""
        try:
            pending = self.conversation.read_pending_login()
        except OSError:
            return Outcome("ORIGINAL_CONVERSATION_RECEIPT_UNAVAILABLE")
        if not isinstance(pending, PreparedLogin):
            return Outcome("ORIGINAL_CONVERSATION_RECEIPT_UNAVAILABLE")
        receipt, record = pending.receipt, pending.record
        if not self._same_conversation(receipt):
            return Outcome("CONVERSATION_MISMATCH")
        if not self._matches(receipt, record) or record.status != "登入":
            return Outcome("GITHUB_REGISTRATION_CHANGED")
        if self.clock() >= receipt.expires_at:
            return Outcome("LOGIN_EXPIRED")

        try:
            markdown, version = self.github.read(HOUSEHOLD)
            current = LoginRecord.parse(markdown)
            if current == record:
                if not self.github.latest_registration_is(HOUSEHOLD, pending.operation_id):
                    return Outcome("GITHUB_REGISTRATION_CHANGED")
            else:
                if current.key.removeprefix(HOUSEHOLD) >= record.key.removeprefix(HOUSEHOLD):
                    return Outcome("GITHUB_REGISTRATION_CHANGED")
                if not self.github.write_observed(HOUSEHOLD, previous=markdown, version=version,
                                                  markdown=record.render(), operation_id=pending.operation_id):
                    return Outcome("GITHUB_REGISTRATION_CHANGED")
                markdown, _ = self.github.read(HOUSEHOLD)
                if LoginRecord.parse(markdown) != record:
                    return Outcome("GITHUB_REGISTRATION_CHANGED")
        except _STORE_ERRORS:
            return Outcome("GITHUB_REGISTRATION_PENDING")

        if self.clock() >= receipt.expires_at:
            return Outcome("LOGIN_EXPIRED")
        try:
            if self.save_workspace_copy(markdown) != markdown:
                return Outcome("WORKSPACE_COPY_PENDING")
        except OSError:
            return Outcome("WORKSPACE_COPY_PENDING")
        reply = VerifiedLoginReply(receipt, f"{_SUCCESS_HEADER}\n{receipt.key}")
        try:
            self.conversation.record_verified_login(reply)
            if self._verified_receipt() != receipt:
                return Outcome("CONVERSATION_RECEIPT_PENDING")
        except OSError:
            return Outcome("CONVERSATION_RECEIPT_PENDING")
        if self.clock() >= receipt.expires_at:
            return Outcome("LOGIN_EXPIRED")
        return Outcome("LOGIN_CONFIRMED", reply.message, self._authorization(receipt))

    def _same_conversation(self, receipt: VerifiedLoginReceipt) -> bool:
        return (isinstance(receipt, VerifiedLoginReceipt) and receipt.client_id == self.client_id
                and receipt.conversation_id == self.conversation.current_conversation_id())

    def _latest_reply(self) -> VerifiedLoginReply | None:
        try:
            current = self.conversation.current_conversation_id()
            if not current:
                return None
            for reply in self.conversation.verified_replies_newest_first():
                if (isinstance(reply, VerifiedLoginReply)
                        and isinstance(reply.receipt, VerifiedLoginReceipt)
                        and reply.receipt.conversation_id == current):
                    return reply
        except OSError:
            return None
        return None

    def _verified_receipt(self) -> VerifiedLoginReceipt | None:
        reply = self._latest_reply()
        if reply is None or reply.receipt.client_id != self.client_id or not isinstance(reply.message, str):
            return None
        key = _read_login_number(reply.message)
        if key is None or key != reply.receipt.key:
            return None
        return reply.receipt

    @staticmethod
    def _matches(receipt: VerifiedLoginReceipt, record: LoginRecord) -> bool:
        return (record.key.startswith(HOUSEHOLD) and record.key == receipt.key
                and record.effective_deadline() == receipt.expires_at)

    def _authorization(self, receipt: VerifiedLoginReceipt) -> ArthurMenuAuthorization:
        return ArthurMenuAuthorization(receipt.conversation_id, receipt.client_id, receipt.expires_at, self.clock)

    def authorize_work(self) -> Outcome:
        """Check the verified original reply and read the active GitHub login once."""
        receipt = self._verified_receipt()
        if receipt is None:
            return Outcome("ORIGINAL_CONVERSATION_RECEIPT_UNAVAILABLE")
        try:
            markdown, version = self.github.read(HOUSEHOLD)
            record = LoginRecord.parse(markdown)
            if not self._matches(receipt, record):
                return Outcome("GITHUB_REGISTRATION_CHANGED")
            if record.status != "登入":
                return Outcome("LOGIN_INACTIVE")
            if self.clock() >= receipt.expires_at:
                return self._close(record, markdown, version, "逾時")
        except _STORE_ERRORS:
            return Outcome("GITHUB_LOGIN_CHECK_PENDING")
        return Outcome("MENU_WORK_AUTHORIZED", auth=self._authorization(receipt))

    def resume(self) -> Outcome:
        """Retain the Menu 12 entry result contract."""
        result = self.authorize_work()
        return replace(result, status="MENU12_AUTHORIZED") if result.auth else result

    def readonly_menu12_work(self, select_target: Callable[[BoundWorkAuthorization], object]) -> MenuWork:
        """Bind the official target reader to an authorized bare Menu 12 selection."""
        return MenuWork(
            account=ACCOUNT,
            client_id=self.client_id,
            current_context=self.conversation.current_conversation_id,
            authorize_entry=self.authorize_work,
            build_menu=lambda auth: _ReadOnlyMenu12(auth, select_target),
            logout=self.logout,
        )

    def logout(self) -> Outcome:
        receipt = self._verified_receipt()
        if receipt is None:
            return Outcome("ORIGINAL_CONVERSATION_RECEIPT_UNAVAILABLE")
        try:
            markdown, version = self.github.read(HOUSEHOLD)
            record = LoginRecord.parse(markdown)
            if not self._matches(receipt, record):
                return Outcome("GITHUB_REGISTRATION_CHANGED")
            status = "逾時" if self.clock() >= receipt.expires_at else "登出"
            return self._close(record, markdown, version, status)
        except _STORE_ERRORS:
            return Outcome("GITHUB_LOGIN_CHECK_PENDING")

    def _close(self, record: LoginRecord, raw: str, version: str, status: str) -> Outcome:
        if record.status != "登入":
            return Outcome(record.status)
        closed = replace(record, status=status)
        if not self.github.write_observed(HOUSEHOLD, previous=raw, version=version, markdown=closed.render()):
            return Outcome("GITHUB_REGISTRATION_CHANGED")
        markdown, _ = self.github.read(HOUSEHOLD)
        if LoginRecord.parse(markdown) != closed:
            return Outcome("GITHUB_REGISTRATION_CHANGED")
        return Outcome(closed.status)
