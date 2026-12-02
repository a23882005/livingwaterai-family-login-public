"""Keep one verified Family menu authorization in the current execution environment."""
from dataclasses import dataclass
from threading import RLock
from typing import Callable, Protocol


class MenuAuthorization(Protocol):
    conversation_id: str
    user_id: str
    client_id: str

    def require_login(self) -> str:
        """Check local state and the original deadline without reading login stores."""


class MenuEntryResult(Protocol):
    status: str
    auth: MenuAuthorization | None


class Menu(Protocol):
    def select(self, number: int, *, payload=None): ...


@dataclass(frozen=True, repr=False)
class PendingMenuWork:
    conversation_id: str
    number: int
    payload: object


def _work_number(number):
    if type(number) is int and 1 <= number <= 14:
        return number
    if isinstance(number, str):
        for i in range(1, 15):
            if number in (str(i), f"{i:02}"):
                return i
    raise ValueError("MENU_WORK_NUMBER_OUTSIDE_01_TO_14")


class BoundWorkAuthorization:
    """Pass the original menu a local check scoped to one active work item."""

    def __init__(self, auth: MenuAuthorization, context: str, current_context: Callable[[], str | None]):
        self._auth = auth
        self._context = context
        self._current_context = current_context
        self._open = True
        self.user_id = auth.user_id
        self.client_id = auth.client_id

    def require_login(self):
        if not self._open or self._current_context() != self._context:
            raise PermissionError("MENU_WORK_CONTEXT_UNAVAILABLE")
        return self._auth.require_login()

    def close(self):
        self._open = False


class MenuWork:
    def __init__(
        self,
        *,
        account: str,
        client_id: str,
        current_context: Callable[[], str | None],
        authorize_entry: Callable[[], MenuEntryResult],
        build_menu: Callable[[BoundWorkAuthorization], Menu],
        logout: Callable[[], object],
    ):
        self._account = account
        self._client_id = client_id
        self._current_context = current_context
        self._authorize_entry = authorize_entry
        self._build_menu = build_menu
        self._logout = logout
        self._lock = RLock()
        self._active = None
        self._pending = None

    @property
    def pending_selection(self) -> PendingMenuWork | None:
        """Return the waiting selection for the current trusted conversation."""
        with self._lock:
            if self._pending and self._pending.conversation_id == self._current_context():
                return self._pending
            return None

    def start(self, number, *, payload=None):
        """An explicit selection or a cold recovery verifies the login once."""
        number = _work_number(number)
        with self._lock:
            self.finish()
            context = self._current_context()
            if not context:
                raise PermissionError("MENU_WORK_CONTEXT_UNAVAILABLE")
            selection = PendingMenuWork(context, number, payload)
            self._pending = selection
            checked = self._authorize_entry()
            if checked.auth is None:
                raise PermissionError(checked.status)
            return self._open(selection, checked.auth)

    def continue_after_login(self, confirmed: MenuEntryResult, *, pending: PendingMenuWork | None = None):
        """Start the waiting item with the login just checked by the trusted host."""
        with self._lock:
            selection = pending or self.pending_selection
            if selection is None:
                return None
            if confirmed.status != "LOGIN_CONFIRMED" or confirmed.auth is None:
                raise PermissionError(confirmed.status)
            return self._open(selection, confirmed.auth)

    def _open(self, selection: PendingMenuWork, checked: MenuAuthorization):
        number = _work_number(selection.number)
        if checked.conversation_id != selection.conversation_id:
            raise PermissionError("MENU_WORK_CONTEXT_UNAVAILABLE")
        if checked.user_id != self._account or checked.client_id != self._client_id:
            raise PermissionError("MENU_WORK_ACCOUNT_MISMATCH")
        auth = BoundWorkAuthorization(checked, selection.conversation_id, self._current_context)
        auth.require_login()
        menu = self._build_menu(auth)
        if self._active is not None:
            self._active[1].close()
            self._active = None
        try:
            result = menu.select(number, payload=selection.payload)
        except Exception:
            auth.close()
            raise
        self._active = (number, auth, menu)
        self._pending = None
        return result

    def advance(self, number, *, payload=None):
        """Use the in-memory authorization for a substep of the active menu."""
        number = _work_number(number)
        with self._lock:
            if self._active is None or self._active[0] != number:
                raise PermissionError("MENU_WORK_NEEDS_ENTRY_CHECK")
            _, auth, menu = self._active
            auth.require_login()
            return menu.select(number, payload=payload)

    def finish(self):
        """Close the active work or invalidate it on a trusted session change event."""
        with self._lock:
            if self._active is not None:
                self._active[1].close()
                self._active = None
            self._pending = None

    def logout(self):
        """Close the work locally and use the existing Menu 15 logout flow."""
        with self._lock:
            self.finish()
            return self._logout()
