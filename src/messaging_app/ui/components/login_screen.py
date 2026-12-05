"""Login screen component allowing users to sign in with their @username."""

from typing import Any, Callable
import customtkinter

from messaging_app.ui.icons import get_icon
from messaging_app.ui.theme import Theme, format_connection_status


class LoginScreen(customtkinter.CTkFrame):
    """Centered sign-in screen requiring only the user's @username."""

    def __init__(
        self,
        master: Any,
        on_login: Callable[[str], None],
        **kwargs: Any,
    ) -> None:
        """Initialize LoginScreen with connection badge, @username entry, and submit button."""
        super().__init__(master, fg_color=Theme.BG_ROOT, corner_radius=0, **kwargs)
        self.on_login = on_login

        self.card: customtkinter.CTkFrame
        self.connection_pill: customtkinter.CTkLabel
        self.username_entry: customtkinter.CTkEntry
        self.error_label: customtkinter.CTkLabel
        self.submit_btn: customtkinter.CTkButton

        self._build_ui()

    def _build_ui(self) -> None:
        """Construct centered login card layout."""
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self.card = customtkinter.CTkFrame(
            self,
            width=400,
            corner_radius=Theme.RADIUS_CARD,
            fg_color=Theme.BG_SURFACE,
            border_width=1,
            border_color=Theme.BORDER,
        )
        self.card.grid(row=0, column=0, padx=24, pady=24)

        icon_badge = customtkinter.CTkLabel(
            self.card,
            text="",
            image=get_icon("message-square", (28, 28)),
            width=56,
            height=56,
            corner_radius=28,
            fg_color=Theme.PRIMARY,
        )
        icon_badge.pack(pady=(28, 12))

        title_lbl = customtkinter.CTkLabel(
            self.card,
            text="Sign in to NexusChat",
            font=(Theme.FONT_FAMILY, 20, "bold"),
            text_color=Theme.TEXT_PRIMARY,
        )
        title_lbl.pack(padx=32)

        subtitle_lbl = customtkinter.CTkLabel(
            self.card,
            text="Enter your @username to sign in or create an account",
            font=(Theme.FONT_FAMILY, 12),
            text_color=Theme.TEXT_SECONDARY,
        )
        subtitle_lbl.pack(padx=32, pady=(4, 12))

        self.connection_pill = customtkinter.CTkLabel(
            self.card,
            text="✕ Disconnected",
            font=(Theme.FONT_FAMILY, 11),
            text_color="#EF4444",
        )
        self.connection_pill.pack(pady=(0, 16))

        field_label = customtkinter.CTkLabel(
            self.card,
            text="Username (@)",
            font=(Theme.FONT_FAMILY, 11, "bold"),
            text_color=Theme.TEXT_SECONDARY,
            anchor="w",
        )
        field_label.pack(fill="x", padx=32, pady=(0, 4))

        self.username_entry = customtkinter.CTkEntry(
            self.card,
            width=336,
            height=Theme.HIT_AREA_HEIGHT,
            placeholder_text="@alice",
            corner_radius=Theme.RADIUS_INPUT,
            border_width=1,
            border_color=Theme.BORDER,
            font=(Theme.FONT_FAMILY, 13),
        )
        self.username_entry.pack(fill="x", padx=32)
        self.username_entry.bind("<Return>", self._handle_return)
        self.after(50, self._focus_entry)

        self.error_label = customtkinter.CTkLabel(
            self.card,
            text="",
            font=(Theme.FONT_FAMILY, 11),
            text_color="#EF4444",
            wraplength=330,
        )
        self.error_label.pack(fill="x", padx=32, pady=(8, 12))

        self.submit_btn = customtkinter.CTkButton(
            self.card,
            text="Sign In",
            width=336,
            height=Theme.HIT_AREA_HEIGHT,
            corner_radius=Theme.RADIUS_BUTTON,
            fg_color=Theme.PRIMARY,
            hover_color=Theme.PRIMARY_HOVER,
            text_color=Theme.TEXT_ON_PRIMARY,
            font=(Theme.FONT_FAMILY, 13, "bold"),
            command=self._handle_submit,
        )
        self.submit_btn.pack(fill="x", padx=32, pady=(0, 28))

    def _focus_entry(self) -> None:
        try:
            if self.winfo_exists() and self.username_entry.winfo_exists():
                self.username_entry.focus()
        except Exception:
            pass

    def set_connection_status(self, status: str, detail: str = "") -> None:
        """Update server connection status pill on the login screen."""
        text, color = format_connection_status(status)
        if hasattr(self, "connection_pill") and self.connection_pill.winfo_exists():
            self.connection_pill.configure(text=text, text_color=color)

    def set_error(self, message: str) -> None:
        """Display sign-in error text and re-enable the Sign In button."""
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return

        if hasattr(self, "error_label") and self.error_label.winfo_exists():
            self.error_label.configure(text=message)
        if hasattr(self, "submit_btn") and self.submit_btn.winfo_exists():
            self.submit_btn.configure(state="normal", text="Sign In")

    def _handle_return(self, _event: Any = None) -> None:
        self._handle_submit()

    def _handle_submit(self) -> None:
        """Validate @username input, lock button state, and invoke on_login callback."""
        if hasattr(self, "submit_btn") and self.submit_btn.cget("state") == "disabled":
            return

        username = self.username_entry.get().strip().lstrip("@")
        if not username:
            self.set_error("Username is required.")
            return

        if hasattr(self, "error_label") and self.error_label.winfo_exists():
            self.error_label.configure(text="")
        if hasattr(self, "submit_btn") and self.submit_btn.winfo_exists():
            self.submit_btn.configure(state="disabled", text="Signing in...")
        try:
            self.update_idletasks()
        except Exception:
            pass

        try:
            self.on_login(username)
        except Exception as err:
            self.set_error(str(err))
