"""How `init` talks to the user: translated lines out, yes/no questions in (or --yes and explicit flags)."""
from agent_coord.i18n import t

YES = ("y", "yes", "d", "da")


class Ui:
    def __init__(self, yes, prompt=input, out=print):
        self.yes, self.prompt, self.out = yes, prompt, out

    def say(self, key, /, **kw):
        self.out(t(key, **kw))

    def ask(self, key, flag, flag_name, /, **kw):
        """True to go ahead: the explicit flag, else the user's yes; with --yes and no flag: skip with a hint."""
        if flag:
            return True
        if self.yes:
            self.say("init.skipped", what=t(key, **kw).rstrip("?"), flag=flag_name)
            return False
        try:
            return self.prompt(t(key, **kw) + " [y/N] ").strip().lower() in YES
        except EOFError:
            return False

    def line(self, key, /, **kw):
        if self.yes:
            return ""
        try:
            return self.prompt(t(key, **kw))
        except EOFError:
            return ""
