"""Run a simulated provider: as its own process, or in a background thread for tests.

As a process (its own terminal):
    .venv\\Scripts\\python -m provider_sim.server --name volta-wallet --port 9001
"""

import argparse
import threading
import time

import uvicorn

from .app import create_app


class BackgroundServer:
    """Any ASGI app on a real localhost port, running in a daemon thread.

    Tests talk to it over real HTTP, so real timeouts and real connection
    errors happen, exactly as with a separate process.
    """

    def __init__(self, app):
        self.app = app
        config = uvicorn.Config(self.app, host="127.0.0.1", port=0, log_level="warning")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    @property
    def base_url(self) -> str:
        port = self.server.servers[0].sockets[0].getsockname()[1]  # port=0: the OS picked one
        return f"http://127.0.0.1:{port}"

    def start(self):
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("background server did not start")
            time.sleep(0.01)
        return self

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)


class BackgroundProvider(BackgroundServer):
    """A simulated provider in a background thread."""

    def __init__(self, name: str = "volta-wallet"):
        super().__init__(create_app(name))

    @property
    def state(self):
        return self.app.state.provider


def main():
    parser = argparse.ArgumentParser(description="Run a simulated payment provider.")
    parser.add_argument("--name", default="volta-wallet")
    parser.add_argument("--port", type=int, default=9001)
    # 127.0.0.1 = this machine only. In a container, 0.0.0.0 lets other containers reach it.
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    uvicorn.run(create_app(args.name), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
