---
description: Open the agent-coord dashboard (sessions, peers, alerts, messages) in a new terminal window
allowed-tools: Bash
---

Open the agent-coord dashboard in a new terminal window, so the user can watch the hub live next to this session.

Run, with the Bash tool, the agent-coord CLI this session was given at start (the line
`[agent-coord] CLI: <path>` in your context; if it is missing, use `${CLAUDE_PLUGIN_ROOT}/bin/agent-coord`):

```
<path> dashboard --window
```

It returns at once. Tell the user in one line what it printed:
- "the dashboard is open in a new terminal window": say so, and that `q` closes it;
- "no way to open a terminal window here": give them the command it printed, to run in a terminal of their own
  (for example over SSH, where no window can be opened).

Do not run the dashboard itself in this session (it is interactive and would block it); `dashboard --once` prints
a single snapshot if the user asks to see it here instead.
