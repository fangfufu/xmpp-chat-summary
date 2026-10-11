#!/usr/bin/env python3
"""Autoconfiguration script / setup wizard for xmpp-chat-summary."""

from __future__ import annotations

import sys
from pathlib import Path

# Add src/ to sys.path so the script can run before package installation
repo_root = Path(__file__).resolve().parent.parent
src_dir = repo_root / "src"
if src_dir.is_dir() and str(src_dir) not in sys.path:
    sys.path.insert(0, str(src_dir))

from xmpp_chat_summary.wizard import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
