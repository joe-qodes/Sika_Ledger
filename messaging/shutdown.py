"""Stop cleanly on SIGTERM (Bit 14).

Docker, Kubernetes and systemd stop a process by sending SIGTERM, then
SIGKILL a few seconds later. Python's default for SIGTERM is to die at once,
skipping `finally:` blocks, so a Kafka consumer never told the broker it was
leaving. Its ghost stayed in the consumer group until the session timed out,
and the whole group stalled in a rebalance on every restart (measured: still
stalled 20 s later). Treating SIGTERM like Ctrl+C runs the normal exit path.
"""

import signal
import threading


def _raise_keyboard_interrupt(signum, frame):
    raise KeyboardInterrupt


def stop_on_sigterm() -> None:
    if threading.current_thread() is threading.main_thread():  # signals only work there
        signal.signal(signal.SIGTERM, _raise_keyboard_interrupt)
