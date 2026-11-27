"""The UI's connection to the repository. Passwords are resolved on the UI thread (a prompt may be needed);
the connection itself is opened and used only on the worker thread."""
from __future__ import annotations

from tkinter import simpledialog
from typing import Any, Callable

from ..adapters import create_adapter
from ..adapters.base import ConnectionProfile
from ..connections import resolve_password
from ..engine.errors import ConfigError
from ..repository import RepoSettings, Repository
from .widgets import show_error


class RepoSession:
    def __init__(self, app) -> None:
        self.app = app
        self.repo: Repository | None = None
        self._key: tuple | None = None

    @property
    def settings(self) -> RepoSettings:
        return RepoSettings.load(self.app.state.base_dir)

    @property
    def enabled(self) -> bool:
        return self.settings.enabled

    def profile_for(self, settings: RepoSettings, prompt: bool) -> ConnectionProfile:
        """UI thread: the repository's own connection with its (decrypted) password, or a prompt for it."""
        s = self.app.state
        profile = settings.profile(s.base_dir)  # raises ConfigError when not set up or the key file is missing
        if not profile.password and not profile.options.get("trusted_connection"):
            try:
                profile.password = resolve_password(profile, prompt=False)  # TDG_PASSWORD_REPOSITORY / keyring
            except ConfigError:
                if not prompt:
                    raise
                password = simpledialog.askstring(
                    "Repository", f"Password for {profile.user} on the repository database {profile.database}:",
                    show="*", parent=self.app.root)
                if password is None:
                    raise ConfigError("Repository login cancelled")
                profile.password = password
        return profile

    def prepare(self, prompt: bool = True, settings: RepoSettings | None = None
                ) -> tuple[RepoSettings, ConnectionProfile] | None:
        """UI thread: None when the repository is not enabled; raises ConfigError when it cannot be used.
        Passing settings (e.g. from the Repository window) uses them even when not enabled yet."""
        if settings is None:
            settings = self.settings
            if not settings.enabled:
                return None
        return settings, self.profile_for(settings, prompt)

    def connect(self, settings: RepoSettings, profile: ConnectionProfile, require_tables: bool = True) -> Repository:
        """Worker thread: reuse or open the repository connection."""
        key = (profile.db_type, profile.host, profile.port, profile.database, profile.user, settings.schema,
               settings.prefix)
        if self.repo is None or self._key != key:
            self.close()
            adapter = create_adapter(profile)
            adapter.connect()
            self.repo, self._key = Repository(adapter, settings.schema, settings.prefix), key
        if require_tables:
            missing = self.repo.missing_objects()
            if missing:
                raise ConfigError(f"Repository objects are missing: {', '.join(missing)}. Create them in "
                                  f"Tools > Repository.")
        return self.repo

    def call(self, label: str, fn: Callable[[Repository], Any], on_done: Callable[[Any], None],
             on_error: Callable[[BaseException, str], None] | None = None, prompt: bool = True,
             require_tables: bool = True, settings: RepoSettings | None = None) -> bool:
        if self.app.worker.busy:  # e.g. the prerequisite check at startup: wait for it, don't drop the request
            self.app.root.after(200, lambda: self.call(label, fn, on_done, on_error, prompt, require_tables, settings))
            return True
        try:
            prepared = self.prepare(prompt, settings)
        except ConfigError as exc:
            if on_error:
                on_error(exc, "")
            else:
                show_error(self.app.root, "Repository", exc)
            return False
        if prepared is None:
            message = "The repository is not enabled. Set it up in Tools > Repository."
            if on_error:
                on_error(ConfigError(message), "")
            else:
                show_error(self.app.root, "Repository", message)
            return False
        settings, profile = prepared

        def work():
            return fn(self.connect(settings, profile, require_tables))

        def failed(exc, tb):
            self.close()  # a broken connection is reopened next time
            if on_error:
                on_error(exc, tb)
            else:
                show_error(self.app.root, "Repository", exc, tb)

        return self.app.worker.run(label, work, on_done, failed)

    def close(self) -> None:
        if self.repo is not None:
            try:
                self.repo.a.close()
            except Exception:
                pass
        self.repo, self._key = None, None
