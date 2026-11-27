from __future__ import annotations

from tkinter import ttk
from typing import Callable


class Screen(ttk.Frame):
    """One step. on_show() refreshes from AppState; save() writes edits back; leave() validates before Next."""

    def __init__(self, parent, app) -> None:
        super().__init__(parent, padding=4)
        self.app = app
        self.app_state = app.state
        self.build()

    def build(self) -> None:
        pass

    def on_show(self) -> None:
        pass

    def save(self) -> None:
        pass

    def can_leave(self) -> bool:
        return True

    def leave(self, proceed: Callable[[], None]) -> None:
        """Override for asynchronous validation; call proceed() when it is OK to move on."""
        if self.can_leave():
            proceed()
