#!/usr/bin/env python3
"""Claude Code hook entry for the agent-coord plugin: ac_hook.py <EventName> < payload.json"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, ROOT)

from agent_coord.plugin import dispatch  # noqa: E402

sys.exit(dispatch.main(sys.argv[1:], plugin_root=ROOT))
