"""The dashboard's Settings page: the alerts' state, and a step-by-step assistant to set them up.

Menu: set up Telegram alerts / use desktop notifications / stop the alerts. Telegram: paste the token (shown
masked) -> checked with Telegram -> press Start in the bot -> the chat is found -> a test message -> saved ->
start the supervisor in the background. Nothing is written until the end of a successful path; Esc cancels.
Network work runs as `pending`, after the screen says "checking…", so the view never looks frozen."""
from agent_coord import alerts_setup as backend
from agent_coord.dashboard_pages import Selected
from agent_coord.dashboard_view import Heading
from agent_coord.i18n import t

MENU = ("telegram", "desktop", "stop")


class Setup:
    def __init__(self, backend_=backend):
        self.b, self.step, self.sel, self.buffer, self.note = backend_, "menu", 0, "", ""
        self.bot = self.chat = self.chat_name = ""
        self.pending, self.state = None, None

    # --- state -------------------------------------------------------------------------------------------
    def refresh(self):
        self.state = self.b.status()

    def wants_text(self):
        return self.step == "token"

    def active(self):
        return self.step != "menu"

    def cancel(self):
        self.step, self.buffer, self.note, self.pending = "menu", "", t("set.cancelled"), None

    # --- keys --------------------------------------------------------------------------------------------
    def handle(self, name, raw=""):
        """One key on the Settings page; returns True when it was used here."""
        if self.pending is not None:
            return True
        if self.step == "menu":
            return self._menu(name)
        if name == "esc":
            self.cancel()
            return True
        if self.step == "token":
            return self._token(name, raw)
        yes, no = raw.lower() in ("d", "y"), raw.lower() == "n"
        if self.step == "replace":
            self.step, self.note = ("token", "") if yes else ("menu", t("set.cancelled") if no else self.note)
        elif self.step == "chat" and name == "enter":
            self.pending = self._find_chat
        elif self.step == "test" and (yes or no):
            if yes:
                self.b.save_telegram(self.buffer, self.chat)
                self.step, self.note = "service", t("set.saved")
            else:
                self.step, self.note = "chat", t("set.test_retry")
        elif self.step == "desktop_test" and (yes or no):
            if yes:
                self.b.save_desktop()
                self.step, self.note = "service", t("set.saved")
            else:
                self.step, self.note = "menu", t("set.desktop_no")
        elif self.step == "service" and (yes or no):
            self.pending = self._start if yes else None
            if no:
                self._done(t("set.service_later"))
        elif self.step == "stop" and (yes or no):
            if yes:
                removed = self.b.stop_service()
                self._done(t("set.stopped") if removed else t("set.nothing_to_stop"))
            else:
                self.step, self.note = "menu", t("set.cancelled")
        elif self.step == "done" and name == "enter":
            self.step, self.note = "menu", ""
        return True

    def _menu(self, name):
        if name in ("up", "down"):
            self.sel = max(0, min(len(MENU) - 1, self.sel + (1 if name == "down" else -1)))
            return True
        if name != "enter":
            return False
        choice, self.note = MENU[self.sel], ""
        if choice == "telegram":
            self.buffer = ""
            self.step = "replace" if (self.state or {}).get("configured") else "token"
        elif choice == "desktop":
            self.pending = self._desktop
        else:
            self.step = "stop"
        return True

    def _token(self, name, raw):
        if name == "enter":
            self.pending = self._check_token
        elif name == "back":
            self.buffer = self.buffer[:-1]
        elif raw and raw.isprintable() and len(raw) == 1 and len(self.buffer) < 200:
            self.buffer += raw
        return True

    # --- work that talks to Telegram or the system (run by the loop after drawing "checking…") -----------
    def run_pending(self):
        work, self.pending = self.pending, None
        if work is not None:
            try:
                work()
            except backend.SetupError as e:
                self.note = t(e.key, **e.kw)
            self.refresh()

    def _check_token(self):
        self.buffer = self.buffer.strip()
        self.bot = self.b.check_token(self.buffer)
        self.step, self.note = "chat", t("set.token_ok", bot=self.bot)

    def _find_chat(self):
        self.chat, self.chat_name = self.b.find_chat(self.buffer)
        ok = self.b.send_test(self.buffer, self.chat, t("set.test_text"))
        self.step, self.note = ("test", "") if ok else ("chat", t("set.err_send"))

    def _desktop(self):
        if not self.b.desktop_available():
            self.note = t("sup.no_desktop")
            return
        self.b.desktop_test(t("set.test_text"))
        self.step = "desktop_test"

    def _start(self):
        problem = self.b.start_service()
        self._done(t("set.started") if problem is None else t("set.not_started", why=problem))

    def _done(self, text):
        self.step, self.note = "done", text

    # --- drawing -----------------------------------------------------------------------------------------
    def lines(self):
        if self.state is None:
            self.refresh()
        out = [Heading(t("set.title")), "", "  " + self._state_line(), ""]
        if self.pending is not None:
            return out + ["  " + t("set.busy")]
        out += self._step_lines()
        if self.note:
            out += ["", "  " + self.note]
        return out

    def _state_line(self):
        s = self.state or {}
        via = {"telegram": t("set.via_telegram"), "channel": t("set.via_channel"),
               "desktop": t("set.via_desktop")}.get(s.get("via"), t("set.via_none"))
        how = t("set.running") if s.get("running") else (t("set.service_only") if s.get("service") else t("set.off"))
        return t("set.state", via=via if s.get("configured") else t("set.via_none"), how=how)

    def _step_lines(self):
        if self.step == "menu":
            labels = (t("set.menu_telegram"), t("set.menu_desktop"), t("set.menu_stop"))
            return [Selected(f"▶ {label}") if i == self.sel else f"  {label}" for i, label in enumerate(labels)]
        if self.step == "token":
            shown = (self.buffer[:12] + "•" * max(0, len(self.buffer) - 12)) if self.buffer else ""
            return ["  " + t("set.token_help1"), "  " + t("set.token_help2"), "",
                    "  " + t("set.token_field") + " " + (shown or "_")]
        texts = {"replace": ("set.replace",), "chat": ("set.chat_help1", "set.chat_help2"),
                 "test": ("set.test_ask",), "desktop_test": ("set.desktop_ask",), "service": ("set.service_ask",),
                 "stop": ("set.stop_ask",), "done": ("set.done",)}
        return ["  " + t(key, bot=self.bot, name=self.chat_name) for key in texts.get(self.step, ())]

    def hints(self):
        if self.step == "menu":
            return (("↑↓", "key.select"), ("Enter", "key.open"), ("Esc", "key.overview"))
        if self.step == "token":
            return (("Ctrl+Shift+V", "set.k_paste"), ("Enter", "set.k_check"), ("Esc", "set.k_cancel"))
        if self.step in ("chat", "done"):
            return (("Enter", "set.k_continue"), ("Esc", "set.k_cancel"))
        return (("d", "set.k_yes"), ("n", "set.k_no"), ("Esc", "set.k_cancel"))
