"""The Settings page (5): the assistant's steps driven by keys, with a fake backend (no network, no files)."""
import pytest

from agent_coord import alerts_setup, dashboard_nav
from agent_coord.dashboard_setup import Setup

TOKEN = "123456789:" + "A" * 35


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setenv("AGENT_COORD_LANG", "en")


class Fake:
    SetupError = alerts_setup.SetupError

    def __init__(self, configured=False, chat_error=False, send_ok=True, desktop=True, start_problem=None):
        self.configured, self.chat_error, self.send_ok = configured, chat_error, send_ok
        self.desktop, self.start_problem, self.saved, self.calls = desktop, start_problem, None, []

    def status(self):
        return {"configured": self.configured, "via": "telegram" if self.configured else "", "running": False,
                "service": False}

    def check_token(self, token):
        self.calls.append(("check", token))
        if token != TOKEN:
            raise alerts_setup.SetupError("set.err_token_rejected")
        return "my_bot"

    def find_chat(self, token):
        if self.chat_error:
            raise alerts_setup.SetupError("set.err_no_chat")
        return "42", "Alice"

    def send_test(self, token, chat, text):
        self.calls.append(("send", chat))
        return self.send_ok

    def save_telegram(self, token, chat):
        self.saved = ("telegram", token, chat)

    def save_desktop(self):
        self.saved = ("desktop",)

    def desktop_available(self):
        return self.desktop

    def desktop_test(self, text):
        self.calls.append(("notify", text))

    def start_service(self):
        self.calls.append(("start",))
        return self.start_problem

    def stop_service(self):
        self.calls.append(("stop",))
        return "/x/agent-coord-supervise.service"


def _nav(fake):
    nav = dashboard_nav.Nav(setup=Setup(fake))
    nav.handle("5", {})
    return nav


def _keys(nav, *keys):
    for k in keys:
        if isinstance(k, tuple):            # ("raw", text): typed characters
            for ch in k[1]:
                nav.handle(None, {}, raw=ch)
        else:
            nav.handle(k, {}, raw=k if len(k) == 1 else "")
        while nav.pending():                # the loop draws "checking…", then runs the work
            nav.run_pending()


def _screen(nav):
    return "\n".join(nav.view({}, 200, 40))


def test_the_settings_page_shows_the_state_and_the_menu():
    nav = _nav(Fake())
    text = _screen(nav)
    assert "5 Settings" in text and "Alerts: not set up" in text and "▶ Set up Telegram alerts" in text


def test_the_whole_telegram_path():
    fake = Fake()
    nav = _nav(fake)
    _keys(nav, "enter")
    assert "@BotFather" in _screen(nav)
    _keys(nav, ("raw", TOKEN + "q12"))       # q and digits are typed into the field, they don't quit/switch
    assert nav.page == "settings" and TOKEN not in _screen(nav)   # shown masked
    _keys(nav, "back", "back", "back", "enter")
    assert "Bot found: @my_bot" in _screen(nav)
    _keys(nav, "enter")                      # pressed Start in Telegram
    assert ("send", "42") in fake.calls and "Did you get it?" in _screen(nav)
    assert fake.saved is None                # nothing written before the user confirms
    _keys(nav, "d")
    assert fake.saved == ("telegram", TOKEN, "42") and "Start the supervisor" in _screen(nav)
    _keys(nav, "d")
    assert ("start",) in fake.calls and "You are done" in _screen(nav)


def test_a_wrong_token_and_no_chat_are_explained_and_retried():
    fake = Fake(chat_error=True)
    nav = _nav(fake)
    _keys(nav, "enter", ("raw", "123456789:" + "B" * 35), "enter")
    assert "didn't accept" in _screen(nav) and nav.setup.step == "token"
    nav.setup.buffer = ""
    _keys(nav, ("raw", TOKEN), "enter", "enter")
    assert "press Start" in _screen(nav) and nav.setup.step == "chat"


def test_esc_cancels_without_writing_anything():
    fake = Fake()
    nav = _nav(fake)
    _keys(nav, "enter", ("raw", TOKEN), "esc")
    assert nav.page == "settings" and nav.setup.step == "menu" and "nothing changed" in _screen(nav)
    assert fake.saved is None
    _keys(nav, "esc")                        # from the menu, Esc goes to the overview as everywhere
    assert nav.page == "overview"


def test_existing_alerts_are_replaced_only_after_asking():
    fake = Fake(configured=True)
    nav = _nav(fake)
    _keys(nav, "enter")
    assert "Replace them?" in _screen(nav)
    _keys(nav, "n")
    assert nav.setup.step == "menu" and fake.saved is None


def test_desktop_notifications_path():
    fake = Fake()
    nav = _nav(fake)
    _keys(nav, "down", "enter")
    assert fake.calls[0][0] == "notify" and "Did you see it?" in _screen(nav)
    _keys(nav, "d", "n")
    assert fake.saved == ("desktop",) and "Start it later" in _screen(nav)


def test_desktop_without_a_notifier_explains():
    nav = _nav(Fake(desktop=False))
    _keys(nav, "down", "enter")
    assert "notify-send" in _screen(nav) and nav.setup.step == "menu"


def test_stop_the_alerts_asks_first():
    fake = Fake()
    nav = _nav(fake)
    _keys(nav, "down", "down", "enter")
    assert "Stop the supervisor" in _screen(nav) and ("stop",) not in fake.calls
    _keys(nav, "d")
    assert ("stop",) in fake.calls and "stopped and removed" in _screen(nav)


def test_the_tab_bar_fits_80_columns_with_six_tabs():
    nav = _nav(Fake())
    lines = nav.view({}, 80, 24)
    assert all(len(line) <= 80 for line in lines) and "5 Settings" in lines[2] and " ? " in lines[2]
