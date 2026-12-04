"""Main Application Window coordinating LoginScreen, Sidebar, ChatArea, and MessagingService."""

import dataclasses
import queue
import threading
import tkinter
from typing import Any, Callable, Optional
import customtkinter

from messaging_app.models.message import Message
from messaging_app.models.user import User
from messaging_app.services.protocol import MessagingServiceProtocol
from messaging_app.ui.components.add_user_modal import AddUserModal
from messaging_app.ui.components.chat_area import ChatArea
from messaging_app.ui.components.login_screen import LoginScreen
from messaging_app.ui.components.sidebar import Sidebar
from messaging_app.ui.icons import get_icon
from messaging_app.ui.theme import Theme


class MessagingApp(customtkinter.CTk):
    """Main Application Window coordinating LoginScreen, Sidebar, ChatArea, and MessagingService."""

    def __init__(self, service: MessagingServiceProtocol, **kwargs: Any) -> None:
        """Initialize main application window, configure layouts, and wire service events."""
        super().__init__(**kwargs)
        tkinter._default_root = self
        self.service: MessagingServiceProtocol = service

        self.title("NexusChat — Python Messaging App")
        self.geometry("1024x720")
        self.minsize(880, 580)
        self.configure(fg_color=Theme.BG_ROOT)

        # Set default appearance mode (Dark)
        customtkinter.set_appearance_mode("Dark")
        customtkinter.set_default_color_theme("blue")

        self._active_contact: Optional[User] = None
        self._modal_instance: Optional[AddUserModal] = None
        self._destroyed: bool = False
        self._ui_queue: queue.SimpleQueue[tuple[Callable[..., Any], tuple[Any, ...]]] = (
            queue.SimpleQueue()
        )
        self._pump_after_id: Optional[str] = None

        self.login_screen: Optional[LoginScreen] = None
        self.sidebar: Optional[Sidebar] = None
        self.chat_area: Optional[ChatArea] = None

        self._subscribe_to_service()

        if self._is_service_authenticated():
            self._show_chat_view()
        else:
            self._show_login_view()

        self._schedule_ui_pump()

    def _is_service_authenticated(self) -> bool:
        """Return True if the backing service already has an authenticated user."""
        check = getattr(self.service, "is_authenticated", None)
        if callable(check):
            return bool(check())
        return True

    def _clear_views(self) -> None:
        """Destroy current top-level view panes and any open modal."""
        if self._modal_instance and self._modal_instance.winfo_exists():
            self._modal_instance.destroy()
        self._modal_instance = None

        for attr in ("login_screen", "sidebar", "chat_area"):
            widget = getattr(self, attr, None)
            if widget is not None:
                try:
                    if widget.winfo_exists():
                        widget.destroy()
                except Exception:
                    pass
                setattr(self, attr, None)

    def _show_login_view(self) -> None:
        """Display the centered @username login screen."""
        self._clear_views()
        self._active_contact = None
        self.grid_columnconfigure(0, weight=1, minsize=0)
        self.grid_columnconfigure(1, weight=0, minsize=0)
        self.grid_rowconfigure(0, weight=1)

        self.login_screen = LoginScreen(self, on_login=self._handle_login_submit)
        self.login_screen.grid(row=0, column=0, columnspan=2, sticky="nsew")
        self._sync_initial_connection_status()

    def _show_chat_view(self) -> None:
        """Configure two-column chat layout, sync connection status, and load contacts."""
        self._clear_views()
        self.grid_columnconfigure(0, weight=0, minsize=300)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        logout_cb = (
            self._handle_logout_clicked
            if hasattr(self.service, "logout")
            else None
        )

        self.sidebar = Sidebar(
            self,
            current_user=self.service.get_current_user(),
            on_contact_selected=self.select_contact,
            on_add_contact_clicked=self.open_add_contact_dialog,
            on_theme_toggle_clicked=self.toggle_theme,
            on_logout_clicked=logout_cb,
        )
        self.sidebar.grid(row=0, column=0, sticky="nsew")

        self.chat_area = ChatArea(
            self,
            on_send_message=self.handle_send_message,
        )
        self.chat_area.grid(row=0, column=1, sticky="nsew")

        self._sync_initial_connection_status()
        self._load_initial_data()

    def _sync_initial_connection_status(self) -> None:
        """Apply current service connection state to whichever view is mounted."""
        getter = getattr(self.service, "get_connection_status", None)
        if callable(getter):
            status, detail = getter()
            self._apply_connection_status_ui(status, detail)

    def _subscribe_to_service(self) -> None:
        """Register callbacks for service-level asynchronous events."""
        self.service.subscribe_message_received(self._on_message_received_async)
        self.service.subscribe_contact_added(self._on_contact_added_async)

        if hasattr(self.service, "subscribe_connection_status"):
            self.service.subscribe_connection_status(self._on_connection_status_async)

        if hasattr(self.service, "subscribe_presence_updated"):
            self.service.subscribe_presence_updated(self._on_presence_updated_async)

        if hasattr(self.service, "subscribe_history_synced"):
            self.service.subscribe_history_synced(self._on_history_synced_async)

    def _load_initial_data(self) -> None:
        """Load contacts from service into sidebar and select the first active contact."""
        if self.sidebar is None:
            return
        contacts = self.service.get_contacts()
        self.sidebar.set_contacts(contacts)
        if contacts:
            self.select_contact(contacts[0])

    def _handle_login_submit(self, username: str) -> None:
        """Verify @username against server on a worker thread and transition on success."""
        login_fn = getattr(self.service, "login", None)
        if not callable(login_fn):
            self._show_chat_view()
            return

        def _worker() -> None:
            error_msg: Optional[str] = None
            try:
                login_fn(username)
            except Exception as err:
                error_msg = str(err)
            self._schedule_ui(self._on_login_complete, error_msg)

        threading.Thread(
            target=_worker,
            daemon=True,
            name="LoginWorkerThread",
        ).start()

    def _on_login_complete(self, error_msg: Optional[str]) -> None:
        """Finish login flow on the Tkinter main thread."""
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return

        if error_msg is not None:
            if self.login_screen and self.login_screen.winfo_exists():
                self.login_screen.set_error(error_msg)
            return

        self._show_chat_view()

    def _handle_logout_clicked(self) -> None:
        """Sign out current user and return to the login screen."""
        logout_fn = getattr(self.service, "logout", None)
        if callable(logout_fn):
            logout_fn()
        self._show_login_view()

    def select_contact(self, contact: User) -> None:
        """Switch active conversation, update sidebar selection, and populate message history."""
        if self.sidebar is None or self.chat_area is None:
            return
        self._active_contact = contact
        self.sidebar.select_contact(contact.id)
        self.chat_area.set_active_contact(contact)
        messages = self.service.get_messages(contact.id)
        self.chat_area.set_messages(messages)

    def handle_send_message(self, text: str) -> None:
        """Dispatch outgoing message via service and append to conversation stream."""
        if not self._active_contact or self.chat_area is None:
            return
        msg = self.service.send_message(self._active_contact.id, text)
        self.chat_area.append_message(msg)

    def destroy(self) -> None:
        """Stop UI queue pump and destroy application window."""
        self._destroyed = True
        if self._pump_after_id is not None:
            try:
                self.after_cancel(self._pump_after_id)
            except Exception:
                pass
            self._pump_after_id = None
        super().destroy()

    def _schedule_ui_pump(self) -> None:
        """Schedule periodic draining of cross-thread UI callbacks on the main thread."""
        if self._destroyed:
            return
        try:
            if self.winfo_exists():
                self._pump_after_id = self.after(20, self._drain_ui_queue)
        except Exception:
            pass

    def _drain_ui_queue(self) -> None:
        """Execute all queued cross-thread callbacks on the Tkinter main thread."""
        if self._destroyed:
            return
        while True:
            try:
                callback, args = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                if not self._destroyed and self.winfo_exists():
                    callback(*args)
            except Exception:
                pass
        self._schedule_ui_pump()

    def _schedule_ui(self, callback: Any, *args: Any) -> None:
        """Thread-safely enqueue a callback to run on the Tkinter main loop."""
        if not self._destroyed:
            self._ui_queue.put((callback, args))

    def _on_message_received_async(self, message: Message) -> None:
        """Ensure thread-safe GUI updates for incoming messages via after()."""
        self._schedule_ui(self._handle_incoming_message_ui, message)

    def _handle_incoming_message_ui(self, message: Message) -> None:
        """Append incoming message to active stream and ensure sender appears in sidebar."""
        if self.sidebar is not None and self.sidebar.winfo_exists():
            known_ids = {c.id for c in self.sidebar._all_contacts}
            if message.sender_id not in known_ids:
                self.sidebar.set_contacts(self.service.get_contacts())

        if (
            self._active_contact
            and self.chat_area is not None
            and message.sender_id == self._active_contact.id
        ):
            self.chat_area.append_message(message)

    def _on_contact_added_async(self, user: User) -> None:
        """Ensure thread-safe GUI updates for newly added contacts via after()."""
        self._schedule_ui(self._handle_contact_added_ui, user)

    def _handle_contact_added_ui(self, user: User) -> None:
        """Refresh contacts list in sidebar and auto-select the newly added contact."""
        if self.sidebar is None or not self.sidebar.winfo_exists():
            return
        self.sidebar.set_contacts(self.service.get_contacts())
        self.select_contact(user)

    def _on_history_synced_async(self) -> None:
        """Ensure thread-safe GUI refresh when history_sync updates SQLite cache."""
        self._schedule_ui(self._handle_history_synced_ui)

    def _handle_history_synced_ui(self) -> None:
        """Reload sidebar contacts and active chat stream after background sync."""
        if self.sidebar is None or self.chat_area is None:
            return
        if not self.sidebar.winfo_exists() or not self.chat_area.winfo_exists():
            return

        contacts = self.service.get_contacts()
        self.sidebar.set_contacts(contacts)
        if self._active_contact is not None:
            refreshed = next(
                (c for c in contacts if c.id == self._active_contact.id),
                self._active_contact,
            )
            if refreshed != self._active_contact:
                self._active_contact = refreshed
                self.chat_area.set_active_contact(refreshed)
            self.sidebar.select_contact(self._active_contact.id)
            self.chat_area.set_messages(self.service.get_messages(self._active_contact.id))
        elif contacts:
            self.select_contact(contacts[0])

    def _on_connection_status_async(self, status: str, detail: str = "") -> None:
        """Ensure thread-safe GUI updates for connection status transitions."""
        self._schedule_ui(self._apply_connection_status_ui, status, detail)

    def _apply_connection_status_ui(self, status: str, detail: str = "") -> None:
        """Update connection status pill on whichever view is currently active."""
        if self.login_screen is not None and self.login_screen.winfo_exists():
            self.login_screen.set_connection_status(status, detail)
        if self.sidebar is not None and self.sidebar.winfo_exists():
            self.sidebar.set_connection_status(status, detail)

    def _on_presence_updated_async(self, user_id: str, is_online: bool) -> None:
        """Ensure thread-safe GUI updates for contact presence updates."""
        self._schedule_ui(self._handle_presence_update_ui, user_id, is_online)

    def _handle_presence_update_ui(self, user_id: str, is_online: bool) -> None:
        """Update contact presence dot in sidebar and chat header."""
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return

        if self.sidebar is not None and hasattr(self.sidebar, "update_presence"):
            self.sidebar.update_presence(user_id, is_online)
        if self._active_contact and self._active_contact.id == user_id:
            self._active_contact = dataclasses.replace(self._active_contact, is_online=is_online)
        if self.chat_area is not None and hasattr(self.chat_area, "update_presence"):
            self.chat_area.update_presence(user_id, is_online)

    def open_add_contact_dialog(self) -> None:
        """Open contact creation modal dialog, focusing existing instance if already open."""
        if self._modal_instance and self._modal_instance.winfo_exists():
            self._modal_instance.focus()
            return
        self._modal_instance = AddUserModal(self, on_submit=self._handle_modal_submit)

    def _handle_modal_submit(self, username: str, display_name: str) -> None:
        """Handle contact creation from modal dialog without blocking GUI during network queries."""
        if hasattr(self.service, "query_user"):
            def _worker() -> None:
                error_msg: Optional[str] = None
                try:
                    self.service.add_contact(username, display_name)
                except (ValueError, ConnectionError, RuntimeError) as err:
                    error_msg = str(err)
                except Exception as err:
                    error_msg = str(err)
                self._schedule_ui(self._on_modal_add_complete, error_msg)

            threading.Thread(
                target=_worker,
                daemon=True,
                name="AddContactWorkerThread",
            ).start()
            return

        try:
            self.handle_add_contact(username, display_name)
            if self._modal_instance and self._modal_instance.winfo_exists():
                self._modal_instance.destroy()
                self._modal_instance = None
        except (ValueError, ConnectionError, RuntimeError) as err:
            if self._modal_instance and self._modal_instance.winfo_exists():
                self._modal_instance.set_error(str(err))

    def _on_modal_add_complete(self, error_msg: Optional[str]) -> None:
        """Complete async contact addition on the Tkinter main thread."""
        if error_msg is not None:
            if self._modal_instance and self._modal_instance.winfo_exists():
                self._modal_instance.set_error(error_msg)
            return

        if self._modal_instance and self._modal_instance.winfo_exists():
            self._modal_instance.destroy()
        self._modal_instance = None

    def handle_add_contact(self, username: str, display_name: str) -> User:
        """Create a new contact in the service layer."""
        user = self.service.add_contact(username, display_name)
        try:
            if self.winfo_exists():
                self.update()
        except Exception:
            pass
        return user

    def toggle_theme(self) -> None:
        """Toggle appearance mode between Dark and Light."""
        current = customtkinter.get_appearance_mode()
        new_mode = "Light" if current == "Dark" else "Dark"
        customtkinter.set_appearance_mode(new_mode)
        if (
            self.sidebar is not None
            and hasattr(self.sidebar, "theme_btn")
            and self.sidebar.theme_btn.winfo_exists()
        ):
            icon_name = "moon" if new_mode == "Light" else "sun"
            self.sidebar.theme_btn.configure(image=get_icon(icon_name, (18, 18)))
