"""Logging to logs/hunter.log. Webhook URLs are scrubbed whatever the source."""
import logging
import re
from logging.handlers import RotatingFileHandler

from config import ROOT

_SECRET = re.compile(r"(webhooks/)[^\s\"']+")


class _Scrub(logging.Formatter):
    def format(self, record):
        return _SECRET.sub(r"\1[hidden]", super().format(record))


def formatter():
    return _Scrub("%(asctime)s  %(levelname)-7s %(message)s", "%H:%M:%S")


def setup():
    (ROOT / "logs").mkdir(exist_ok=True)
    handler = RotatingFileHandler(ROOT / "logs" / "hunter.log", maxBytes=2_000_000,
                                  backupCount=3, encoding="utf-8")
    handler.setFormatter(_Scrub("%(asctime)s  %(levelname)-7s %(message)s"))
    log = logging.getLogger("hunter")
    log.setLevel(logging.INFO)
    log.addHandler(handler)
    return log
