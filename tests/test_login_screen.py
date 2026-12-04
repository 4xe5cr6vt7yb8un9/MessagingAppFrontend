"""Tests for LoginScreen component and MessagingApp login-to-chat workflow."""

from datetime import datetime
from pathlib import Path
import sys
import time

import customtkinter
import pytest

_SRC_PATH = str(Path(__file__).resolve().parent.parent / "src")
if _SRC_PATH not in sys.path:
    sys.path.insert(0, _SRC_PATH)

from messaging_app.models.message import Message
from messaging_app.models.user import User
from messaging_app.services.dummy_service import DummyMessagingService
from messaging_app.ui.app import MessagingApp
from messaging_app.ui.components import LoginScreen
from messaging_app.ui.components.login_screen import LoginScreen as DirectLoginScreen
from messaging_app.ui.icons import _ICON_CACHE


@pytest.fixture(autouse=True)
def _clean_icons():
    _ICON_CACHE.clear()
    yield
    _ICON_CACHE.clear()
    time.sleep(0.05)


class _AuthFlowFakeService(DummyMessagingService):
    """Fake service supporting deferred @username login, history sync, and logout."""

    def __init__(self) -> None:
        super().__init__(simulation_delay=0)
        self._authenticated = False
        self._status = ("CONNECTED", "127.0.0.1:9000")
        self._status_cbs = []
        self._history_cbs = []

    def is_authenticated(self) -> bool:
        return self._authenticated

    def get_connection_status(self) -> tuple[str, str]:
        return self._status

    def subscribe_connection_status(self, callback) -> None:
        self._status_cbs.append(callback)

    def subscribe_history_synced(self, callback) -> None:
        self._history_cbs.append(callback)

    def login(self, username: str) -> User:
        clean = username.strip().lstrip("@").lower()
        if clean != "alice":
            raise ValueError(f"User '@{clean}' does not exist on server.")
        self._authenticated = True
        self._current_user = User("user_101", "alice", "Alice Smith", "AS", True)
        return self._current_user

    def logout(self) -> None:
        self._authenticated = False

    def trigger_history_sync(self, new_msg: Message) -> None:
        self._messages.setdefault(new_msg.sender_id, []).append(new_msg)
        for cb in self._history_cbs:
            cb()


def test_login_screen_exports() -> None:
    """Verify LoginScreen is exported from components package."""
    assert LoginScreen is DirectLoginScreen


def test_login_screen_validation_and_states() -> None:
    """Verify empty validation, @ stripping, Signing in state, and error re-enable."""
    root = customtkinter.CTk()
    submitted: list[str] = []
    try:
        screen = LoginScreen(root, on_login=lambda u: submitted.append(u))
        screen.pack(fill="both", expand=True)

        # Empty submission stays disabled? No, shows error immediately
        screen._handle_submit()
        assert submitted == []
        assert "required" in screen.error_label.cget("text").lower()

        # Connection status updates
        screen.set_connection_status("CONNECTED")
        assert "Connected" in screen.connection_pill.cget("text")

        # Valid @username submission
        screen.username_entry.insert(0, "  @alice  ")
        screen._handle_submit()
        assert submitted == ["alice"]
        assert screen.submit_btn.cget("state") == "disabled"
        assert screen.submit_btn.cget("text") == "Signing in..."

        # Error re-enables button
        screen.set_error("Not connected")
        assert screen.error_label.cget("text") == "Not connected"
        assert screen.submit_btn.cget("state") == "normal"
        assert screen.submit_btn.cget("text") == "Sign In"
    finally:
        root.destroy()


def test_app_starts_at_login_signs_in_and_syncs_history() -> None:
    """Verify MessagingApp renders LoginScreen until login succeeds, then mounts Sidebar + ChatArea."""
    service = _AuthFlowFakeService()
    app = MessagingApp(service=service)
    try:
        assert app.login_screen is not None
        assert app.sidebar is None
        assert app.chat_area is None
        assert "Connected" in app.login_screen.connection_pill.cget("text")

        # Failed login keeps user on LoginScreen with error message
        app._handle_login_submit("unknown")
        deadline = time.time() + 2.0
        while time.time() < deadline and not app.login_screen.error_label.cget("text"):
            app.update()
            time.sleep(0.02)
        assert "does not exist" in app.login_screen.error_label.cget("text")
        assert app.sidebar is None

        # Successful login transitions to chat view
        app._handle_login_submit("@alice")
        deadline = time.time() + 2.0
        while time.time() < deadline and app.sidebar is None:
            app.update()
            time.sleep(0.02)

        assert app.login_screen is None
        assert app.sidebar is not None
        assert app.chat_area is not None
        assert "Connected" in app.sidebar.connection_pill.cget("text")

        # Simulate background history_sync refreshing active conversation UI
        active = app.chat_area.active_contact
        assert active is not None
        synced_msg = Message(
            id="sync_99",
            sender_id=active.id,
            recipient_id="user_101",
            content="Synced from server!",
            timestamp=datetime.now(),
            is_outgoing=False,
        )
        service.trigger_history_sync(synced_msg)
        app.update()
        assert any(m.id == "sync_99" for m in app.chat_area.get_messages())

        # Sign out returns to LoginScreen
        app._handle_logout_clicked()
        assert app.login_screen is not None
        assert app.sidebar is None
        assert service.is_authenticated() is False
    finally:
        app.destroy()
