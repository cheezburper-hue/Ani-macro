"""Discord notifications, sent from a background thread and retried until they arrive."""
import itertools
import json
import logging
import queue
import re
import threading

import keyring
import requests

log = logging.getLogger("hunter")
_URL = re.compile(r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/[\w-]+")
_STORE = ("animon-shiny-hunter", "discord-webhook")


def valid(url):
    return bool(_URL.fullmatch(url))


def valid_id(user_id):
    """A Discord user ID is a number; a @name cannot be pinged by a webhook."""
    return bool(re.fullmatch(r"[0-9]{17,20}", user_id))


def load_url():
    """The webhook URL from Windows Credential Manager (never written to a file)."""
    return keyring.get_password(*_STORE) or ""


def save_url(url):
    if url:
        keyring.set_password(*_STORE, url)
    elif load_url():
        keyring.delete_password(*_STORE)


def post(url, content, details=None, image=None, ping="", routine=False):
    """Send one message. Returns (delivered, status text, seconds to wait before a retry)."""
    if not valid(url):
        return False, "no valid webhook URL set", None
    payload = {"content": content, "allowed_mentions": {"parse": []}}
    if valid_id(ping):                  # a malformed ID would make Discord refuse the message
        payload["content"] = f"<@{ping}> {content}"
        payload["allowed_mentions"]["users"] = [ping]
    if routine:
        payload["flags"] = 1 << 12      # SUPPRESS_NOTIFICATIONS: posted without a sound
    files = {}
    if details or image:
        embed = {"fields": [{"name": k, "value": str(v), "inline": True}
                            for k, v in (details or {}).items()]}
        if image:
            name = "goku.png" if image.startswith(b"\x89PNG") else "goku.jpg"
            embed["image"] = {"url": f"attachment://{name}"}
            files["files[0]"] = (name, image)
        payload["embeds"] = [embed]
    files["payload_json"] = (None, json.dumps(payload), "application/json")
    try:
        reply = requests.post(url, files=files, timeout=20)
    except requests.RequestException as error:
        # The exception text contains the URL, so only its type is reported.
        return False, f"connection failed ({type(error).__name__})", 5
    if reply.ok:
        return True, "delivered", None
    if reply.status_code == 429:
        try:
            return False, "rate limited", float(reply.json().get("retry_after", 5))
        except ValueError:
            return False, "rate limited", 5
    if reply.status_code in (401, 403, 404):
        return False, "Discord rejected the webhook: check the URL", None
    return False, f"Discord answered {reply.status_code}", 5


class Notifier:
    def __init__(self, get_url=load_url, on_status=lambda text: None, send=post):
        self.get_url, self.on_status, self.send = get_url, on_status, send
        self.seen = set()
        self.jobs = queue.PriorityQueue()     # (routine, number, job): routine ones come last
        self.numbers = itertools.count()
        self.closed = threading.Event()
        threading.Thread(target=self._work, daemon=True, name="discord").start()

    def notify(self, key, content, details=None, image=None, ping="", routine=False):
        """Queue a message once per key; repeats of the same key are ignored.

        A shiny always goes before waiting routine messages.
        """
        if key in self.seen:
            return
        self.seen.add(key)
        self.on_status("sending...")
        self.jobs.put((routine, next(self.numbers), (content, details, image, ping, routine)))

    def close(self):
        self.closed.set()

    def _work(self):
        while not self.closed.is_set():
            try:
                entry = self.jobs.get(timeout=0.5)
            except queue.Empty:
                continue
            routine, _, job = entry
            delay = 2
            while not self.closed.is_set():
                delivered, status, wait = self.send(self.get_url(), *job)
                if delivered:
                    log.info("Discord: delivered")
                    self.on_status("delivered")
                    break
                if routine:
                    # Back in the queue, unless the URL is wrong or too many pictures wait already.
                    again = wait is not None and self.jobs.qsize() < 50
                    log.warning("Discord: %s, normal encounter %s", status,
                                "message waits" if again else "message dropped")
                    self.on_status(status)
                    if again:
                        self.jobs.put(entry)
                        self.closed.wait(wait)
                    break
                # Keep trying even after a rejected URL: the user can fix it while we wait.
                delay = max(wait or 0, min(delay * 2, 60))
                log.warning("Discord: %s, next try in %.0f s", status, delay)
                self.on_status(f"{status}; retrying in {delay:.0f} s")
                self.closed.wait(delay)
