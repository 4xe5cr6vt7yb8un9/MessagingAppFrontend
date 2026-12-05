"""Real TCP Messaging Service implementing MessagingServiceProtocol with SQLite cache."""

from datetime import datetime
import re
import threading
from typing import Any, Callable
import uuid

from messaging_app.cache.database import DatabaseCache
from messaging_app.config import AppConfig
from messaging_app.models.message import Message
from messaging_app.models.user import User
from messaging_app.network.protocol_frames import (
    build_identify,
    build_query_user,
    build_send_message,
)
from messaging_app.network.tcp_client import TcpClient


class TcpMessagingService:
    """Coordinates local SQLite cache, user login, and background TcpClient socket."""

    def __init__(
        self,
        config: AppConfig,
        db_cache: DatabaseCache | None = None,
    ) -> None:
        self.config = config
        self._injected_db = db_cache is not None
        self.db: DatabaseCache | None = db_cache

        if config.client_user_id and config.client_username:
            display = config.client_display_name or config.client_username
            self._current_user: User | None = User(
                id=config.client_user_id,
                username=config.client_username,
                display_name=display,
                avatar_initials=self._compute_initials(display),
                is_online=True,
            )
            if self.db is None:
                self.db = DatabaseCache(config.user_db_path(config.client_username))
        else:
            self._current_user = None

        self._message_callbacks: list[Callable[[Message], None]] = []
        self._contact_callbacks: list[Callable[[User], None]] = []
        self._status_callbacks: list[Callable[[str, str], None]] = []
        self._presence_callbacks: list[Callable[[str, bool], None]] = []
        self._history_callbacks: list[Callable[[], None]] = []

        self._last_status: tuple[str, str] = ("DISCONNECTED", "")
        self._status_lock = threading.Lock()

        # Query response tracking (query_id -> (threading.Event, dict))
        self._pending_queries: dict[str, tuple[threading.Event, dict[str, Any]]] = {}
        self._query_lock = threading.Lock()

        self._client = TcpClient(
            host=config.server_ip,
            port=config.server_port,
            on_packet=self._handle_server_packet,
            on_status=self._handle_connection_status,
        )

    def _compute_initials(self, name: str) -> str:
        """Compute 1-2 character uppercase initials from a display name."""
        parts = name.strip().split()
        if not parts:
            return "??"
        if len(parts) == 1:
            return parts[0][:2].upper()
        return (parts[0][0] + parts[-1][0]).upper()

    def _format_display_name(self, username: str) -> str:
        """Convert a @username handle into a readable fallback display name."""
        parts = re.split(r"[_.\-\s]+", username.strip())
        words = [part.capitalize() for part in parts if part]
        return " ".join(words) if words else username

    def is_authenticated(self) -> bool:
        """Return True if a user is currently signed in."""
        return self._current_user is not None

    def get_connection_status(self) -> tuple[str, str]:
        """Return the latest observed TCP connection status tuple."""
        with self._status_lock:
            return self._last_status

    def start(self) -> None:
        """Start the background TCP connection."""
        self._client.start()

    def stop(self) -> None:
        """Stop socket worker and wake any waiting query callers."""
        self._client.stop()
        with self._query_lock:
            for event, _ in self._pending_queries.values():
                event.set()
            self._pending_queries.clear()

    def login(self, username: str, timeout: float = 5.0) -> User:
        """Sign in as @username, creating the user on the server if it does not exist."""
        clean_user = username.strip().lstrip("@")
        if not clean_user:
            raise ValueError("Please enter your @username.")

        if not self._client.is_connected():
            raise ConnectionError("Cannot sign in: not connected to server.")

        result = self._send_raw_query(
            lambda qid: build_query_user(query_id=qid, username=clean_user),
            timeout=timeout,
        )
        if result is None:
            raise ConnectionError("Server did not respond in time. Please check your connection.")

        if result.get("exists", False):
            raw_display = result.get("display_name")
            display_name = str(raw_display) if raw_display else self._format_display_name(clean_user)
            user_id = str(result.get("user_id") or clean_user)
            user_name = str(result.get("username") or clean_user)
        else:
            user_id = f"user_{uuid.uuid4().hex[:8]}"
            user_name = clean_user
            display_name = self._format_display_name(clean_user)

        authenticated = User(
            id=user_id,
            username=user_name,
            display_name=display_name,
            avatar_initials=self._compute_initials(display_name),
            is_online=True,
        )
        self._current_user = authenticated

        if not self._injected_db or self.db is None:
            self.db = DatabaseCache(self.config.user_db_path(authenticated.username))

        ident = build_identify(
            user_id=authenticated.id,
            username=authenticated.username,
            display_name=authenticated.display_name,
        )
        self._client.send_priority_packet(ident)
        self._refresh_cached_contacts_presence_async()
        return authenticated

    def logout(self) -> None:
        """Sign out current user and reset the TCP session back to pre-identify state."""
        self._current_user = None
        if not self._injected_db:
            self.db = None
        self._client.stop()
        with self._query_lock:
            for event, _ in self._pending_queries.values():
                event.set()
            self._pending_queries.clear()
        self._client.start()

    def get_current_user(self) -> User:
        """Return the currently authenticated user."""
        if self._current_user is None:
            raise RuntimeError("No user is currently signed in.")
        return self._current_user

    def get_contacts(self) -> list[User]:
        """Return the list of contacts for the current user from SQLite cache."""
        if self.db is None:
            return []
        return self.db.get_contacts()

    def get_messages(self, contact_id: str) -> list[Message]:
        """Return all messages for the specified contact conversation from SQLite cache."""
        if self.db is None:
            return []
        current_id = self._current_user.id if self._current_user is not None else None
        return self.db.get_messages(contact_id, current_user_id=current_id)

    def send_message(self, recipient_id: str, content: str) -> Message:
        """Send a message to a recipient, save locally, and transmit over TCP."""
        if self._current_user is None or self.db is None:
            raise RuntimeError("Cannot send message before signing in.")

        cleaned = content.strip()
        if not cleaned:
            raise ValueError("Message content cannot be empty.")

        msg_id = str(uuid.uuid4()).replace("-", "")[:12]
        msg = Message(
            id=msg_id,
            sender_id=self._current_user.id,
            recipient_id=recipient_id,
            content=cleaned,
            timestamp=datetime.now(),
            is_outgoing=True,
        )

        # Save immediately to local SQLite cache
        self.db.save_message(msg)

        # Transmit over TCP (replaces sender_id with receiver_id)
        packet = build_send_message(
            message_id=msg.id,
            receiver_id=recipient_id,
            content=cleaned,
        )
        self._client.send_packet(packet)

        return msg

    def _send_raw_query(
        self,
        packet_builder: Callable[[str], dict[str, Any]],
        timeout: float = 5.0,
    ) -> dict[str, Any] | None:
        """Send a query_user packet and return the raw response dict, or None on timeout/disconnect."""
        if timeout <= 0 or not self._client.is_connected():
            return None

        query_id = str(uuid.uuid4()).replace("-", "")[:8]
        event = threading.Event()
        result_holder: dict[str, Any] = {}

        with self._query_lock:
            self._pending_queries[query_id] = (event, result_holder)

        self._client.send_packet(packet_builder(query_id))

        if not event.wait(timeout=timeout):
            with self._query_lock:
                self._pending_queries.pop(query_id, None)
            return None

        with self._query_lock:
            self._pending_queries.pop(query_id, None)

        return result_holder if result_holder else None

    def _send_query_packet(
        self,
        packet_builder: Callable[[str], dict[str, Any]],
        fallback_name: str,
        timeout: float = 5.0,
    ) -> User | None:
        """Send a query_user packet, wait for reply, and construct a User model if found."""
        result_holder = self._send_raw_query(packet_builder, timeout=timeout)
        if not result_holder or not result_holder.get("exists", False):
            return None

        raw_display = result_holder.get("display_name")
        display_name = str(raw_display) if raw_display else fallback_name.capitalize()
        user_id = str(result_holder.get("user_id") or fallback_name)
        user_name = str(result_holder.get("username") or fallback_name)

        return User(
            id=user_id,
            username=user_name,
            display_name=display_name,
            avatar_initials=self._compute_initials(display_name),
            is_online=bool(result_holder.get("is_online", False)),
        )

    def query_user(self, username: str, timeout: float = 5.0) -> User | None:
        """Query remote server over TCP to check if username exists."""
        clean_user = username.strip().lstrip("@")
        if not clean_user:
            return None
        return self._send_query_packet(
            lambda qid: build_query_user(query_id=qid, username=clean_user),
            fallback_name=clean_user,
            timeout=timeout,
        )

    def query_user_by_id(self, user_id: str, timeout: float = 5.0) -> User | None:
        """Query remote server over TCP to resolve profile details for a user_id."""
        clean_id = user_id.strip()
        if not clean_id:
            return None
        return self._send_query_packet(
            lambda qid: build_query_user(query_id=qid, user_id=clean_id),
            fallback_name=clean_id,
            timeout=timeout,
        )

    def add_contact(self, username: str, display_name: str) -> User:
        """Verify user via server query, save to SQLite, and dispatch callbacks."""
        if self._current_user is None or self.db is None:
            raise RuntimeError("Cannot add contact before signing in.")

        clean_user = username.strip().lstrip("@")
        if not clean_user:
            raise ValueError("Username cannot be empty.")

        if clean_user.lower() == self._current_user.username.lower():
            raise ValueError("Cannot add yourself as a contact.")

        if not self._client.is_connected():
            raise ConnectionError("Cannot add contact: not connected to server.")

        # Query server
        remote_user = self.query_user(clean_user)
        if remote_user is None:
            raise ValueError(f"User '@{clean_user}' does not exist on server.")

        if remote_user.id == self._current_user.id:
            raise ValueError("Cannot add yourself as a contact.")

        # Override display name if provided by user
        final_name = display_name.strip() if display_name.strip() else remote_user.display_name
        contact = User(
            id=remote_user.id,
            username=remote_user.username,
            display_name=final_name,
            avatar_initials=self._compute_initials(final_name),
            is_online=remote_user.is_online,
        )

        self.db.upsert_contact(contact)

        for cb in list(self._contact_callbacks):
            try:
                cb(contact)
            except Exception:
                pass

        return contact

    def subscribe_message_received(self, callback: Callable[[Message], None]) -> None:
        """Subscribe a callback to be notified when a new incoming message is received."""
        self._message_callbacks.append(callback)

    def subscribe_contact_added(self, callback: Callable[[User], None]) -> None:
        """Subscribe a callback to be notified when a new contact is added."""
        self._contact_callbacks.append(callback)

    def subscribe_connection_status(self, callback: Callable[[str, str], None]) -> None:
        """Subscribe a callback to be notified of connection status transitions."""
        self._status_callbacks.append(callback)

    def subscribe_presence_updated(self, callback: Callable[[str, bool], None]) -> None:
        """Subscribe a callback to be notified when a contact presence status changes."""
        self._presence_callbacks.append(callback)

    def subscribe_history_synced(self, callback: Callable[[], None]) -> None:
        """Subscribe a callback to refresh contacts and active chat stream after sync."""
        self._history_callbacks.append(callback)

    def _notify_history_synced(self) -> None:
        for cb in list(self._history_callbacks):
            try:
                cb()
            except Exception:
                pass

    def _ensure_contact_for_peer(
        self,
        peer_id: str,
        username: str = "",
        display_name: str = "",
        is_online: bool = False,
    ) -> bool:
        """Ensure peer exists in local contacts and upgrade placeholder rows with real profile data."""
        if (
            self.db is None
            or self._current_user is None
            or not peer_id
            or peer_id == self._current_user.id
        ):
            return False

        clean_username = username.strip()
        clean_display = display_name.strip()
        has_profile = bool(clean_username or clean_display)

        if has_profile:
            final_username = clean_username or peer_id
            final_display = clean_display or final_username
            existing = next(
                (c for c in self.db.get_contacts() if c.id == peer_id),
                None,
            )
            if existing is None or (
                existing.display_name == existing.id or existing.username == existing.id
            ):
                self.db.upsert_contact(
                    User(
                        id=peer_id,
                        username=final_username,
                        display_name=final_display,
                        avatar_initials=self._compute_initials(final_display),
                        is_online=is_online if existing is None else existing.is_online,
                    )
                )
                return True
            return False

        placeholder = User(
            id=peer_id,
            username=peer_id,
            display_name=peer_id,
            avatar_initials=self._compute_initials(peer_id),
            is_online=is_online,
        )
        return self.db.insert_contact_if_missing(placeholder)

    def _is_placeholder_contact(self, contact: User) -> bool:
        """Return True if a contact only holds a raw user_id placeholder."""
        return contact.display_name == contact.id or contact.username == contact.id

    def _refresh_cached_contacts_presence_async(self) -> None:
        """Resolve placeholder display names and refresh online flags in a background thread."""
        if self.db is None or self._current_user is None:
            return

        def _worker() -> None:
            db = self.db
            if db is None:
                return
            contacts_upgraded = False
            for contact in db.get_contacts():
                if not self._client.is_connected() or self._current_user is None:
                    break

                is_placeholder = self._is_placeholder_contact(contact)
                remote = (
                    self.query_user_by_id(contact.id, timeout=2.5)
                    if is_placeholder
                    else self.query_user(contact.username, timeout=2.5)
                )
                if remote is None:
                    continue

                if is_placeholder or remote.display_name != contact.display_name or remote.username != contact.username:
                    db.upsert_contact(remote)
                    contacts_upgraded = True
                elif remote.is_online != contact.is_online:
                    db.update_contact_status(contact.id, remote.is_online)
                    for cb in list(self._presence_callbacks):
                        try:
                            cb(contact.id, remote.is_online)
                        except Exception:
                            pass

            if contacts_upgraded:
                self._notify_history_synced()

        threading.Thread(
            target=_worker,
            daemon=True,
            name="PresenceRefreshThread",
        ).start()

    def _handle_connection_status(self, status: str, detail: str) -> None:
        """Handle socket state changes and send identify handshake if authenticated."""
        with self._status_lock:
            self._last_status = (status, detail)

        if status == "CONNECTED" and self._current_user is not None:
            ident = build_identify(
                user_id=self._current_user.id,
                username=self._current_user.username,
                display_name=self._current_user.display_name,
            )
            self._client.send_priority_packet(ident)
            self._refresh_cached_contacts_presence_async()

        for cb in list(self._status_callbacks):
            try:
                cb(status, detail)
            except Exception:
                pass

    def _handle_server_packet(self, packet: dict[str, Any]) -> None:
        """Dispatch incoming parsed NDJSON packets according to action."""
        action = packet.get("action")

        if action == "query_user_response":
            qid = packet.get("query_id")
            with self._query_lock:
                entry = self._pending_queries.get(qid)
                if entry:
                    event, holder = entry
                    holder.update(packet)
                    event.set()

        elif action == "message":
            if self.db is None or self._current_user is None:
                return

            msg_id = packet.get("message_id", str(uuid.uuid4()).replace("-", "")[:8])
            sender_id = str(packet.get("sender_id") or "unknown")
            recipient_id = str(
                packet.get("receiver_id")
                or packet.get("recipient_id")
                or self._current_user.id
            )
            content = str(packet.get("content", ""))
            ts_str = packet.get("timestamp")
            try:
                ts = datetime.fromisoformat(ts_str) if ts_str else datetime.now()
            except Exception:
                ts = datetime.now()

            msg = Message(
                id=msg_id,
                sender_id=sender_id,
                recipient_id=recipient_id,
                content=content,
                timestamp=ts,
                is_outgoing=False,
            )
            self.db.save_message(msg)
            sender_username = str(packet.get("sender_username") or "")
            sender_display = str(packet.get("sender_display_name") or "")
            added_or_upgraded = self._ensure_contact_for_peer(
                sender_id,
                username=sender_username,
                display_name=sender_display,
                is_online=True,
            )
            if not (sender_username and sender_display):
                existing = next(
                    (c for c in self.db.get_contacts() if c.id == sender_id),
                    None,
                )
                if existing and self._is_placeholder_contact(existing):
                    self._refresh_cached_contacts_presence_async()
            if added_or_upgraded:
                self._notify_history_synced()

            for cb in list(self._message_callbacks):
                try:
                    cb(msg)
                except Exception:
                    pass

        elif action == "history_sync":
            if self.db is None or self._current_user is None:
                return

            raw_messages = packet.get("messages", [])
            parsed_messages: list[Message] = []
            peer_profiles: dict[str, tuple[str, str, bool]] = {}
            if isinstance(raw_messages, list):
                for item in raw_messages:
                    if not isinstance(item, dict):
                        continue
                    m_id = str(item.get("message_id") or uuid.uuid4().hex[:8])
                    s_id = str(item.get("sender_id", ""))
                    r_id = str(
                        item.get("receiver_id")
                        or item.get("recipient_id")
                        or self._current_user.id
                    )
                    cnt = str(item.get("content", ""))
                    is_out = (s_id == self._current_user.id)
                    ts_val = item.get("timestamp")
                    try:
                        t_stamp = datetime.fromisoformat(ts_val) if ts_val else datetime.now()
                    except Exception:
                        t_stamp = datetime.now()
                    parsed_messages.append(Message(m_id, s_id, r_id, cnt, t_stamp, is_out))
                    peer_id = r_id if is_out else s_id
                    if peer_id and peer_id != self._current_user.id:
                        prefix = "receiver" if is_out else "sender"
                        p_user = str(item.get(f"{prefix}_username") or "")
                        p_disp = str(item.get(f"{prefix}_display_name") or "")
                        p_online = bool(item.get(f"{prefix}_is_online", False))
                        if peer_id not in peer_profiles or (p_user or p_disp):
                            peer_profiles[peer_id] = (p_user, p_disp, p_online)

            new_count, _ = self.db.merge_history(parsed_messages)
            contacts_updated = False
            needs_background_resolve = False
            for pid in sorted(peer_profiles):
                p_user, p_disp, p_online = peer_profiles[pid]
                if self._ensure_contact_for_peer(
                    pid,
                    username=p_user,
                    display_name=p_disp,
                    is_online=p_online,
                ):
                    contacts_updated = True
                if not (p_user or p_disp):
                    needs_background_resolve = True
            if needs_background_resolve:
                self._refresh_cached_contacts_presence_async()
            if new_count > 0 or contacts_updated:
                self._notify_history_synced()

        elif action == "user_status":
            if self.db is None:
                return
            u_id = packet.get("user_id")
            online = bool(packet.get("is_online", False))
            if u_id:
                self.db.update_contact_status(u_id, online)
                for cb in list(self._presence_callbacks):
                    try:
                        cb(u_id, online)
                    except Exception:
                        pass
