"""Keep tests off the real chat-history file (data/threads.db)."""

import os

os.environ.setdefault("FIZZWELL_THREADS_DB", "")  # empty = in-memory only; set before fizzwell.api.app is imported
