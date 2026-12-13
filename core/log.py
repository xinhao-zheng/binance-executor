"""Local run log · 本地运行日志。"""

import logging
import time
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler

log = logging.getLogger("perp")
log.setLevel(logging.INFO)
log.propagate = False


@contextmanager
def run_log(root):
    folder = root / "logs"
    folder.mkdir(mode=0o700, exist_ok=True)
    handler = RotatingFileHandler(
        folder / "run.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    formatter = logging.Formatter("%(asctime)sZ  %(message)s", "%Y-%m-%dT%H:%M:%S")
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    log.addHandler(handler)
    try:
        yield
    finally:
        log.removeHandler(handler)
        handler.close()


def say(text):
    log.info("%s", text)
    try:
        print(text, flush=True)
    except (OSError, UnicodeError):
        pass  # A closed terminal must not interrupt reconciliation.
