"""Frozen backend entry point for the Mac app."""

import os
import secrets
import signal
import sys
import time
from http import HTTPStatus
from threading import Thread
from urllib.parse import urlsplit

from lbt_observer_app import server


class DesktopHandler(server.Handler):
    token: bytes

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        host = f"127.0.0.1:{self.server.server_port}"
        origin = self.headers.get("Origin")
        is_api = urlsplit(self.path).path.startswith("/api/")
        authorized = secrets.compare_digest(self.headers.get("X-LBT-Desktop", "").encode(), self.token)
        if self.headers.get("Host") != host or (origin and origin != f"http://{host}") or (is_api and not authorized):
            self.send_error(HTTPStatus.FORBIDDEN)
            return False
        return True


def watch_launcher(parent: int) -> None:
    """Release the run lock and stop scraper children if the app is killed."""
    while os.getppid() == parent:
        time.sleep(1)
    os.killpg(os.getpgrp(), signal.SIGTERM)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--scrape"]:
        from lbt_observer_app import lbt_selenium_extractor

        del sys.argv[1]
        raise SystemExit(lbt_selenium_extractor.main())

    DesktopHandler.token = os.environ.pop("LBT_DESKTOP_TOKEN").encode()
    parent = os.getppid()
    if os.getpgrp() != os.getpid():
        os.setpgid(0, 0)
    Thread(target=watch_launcher, args=(parent,), daemon=True).start()
    server.main(DesktopHandler)
