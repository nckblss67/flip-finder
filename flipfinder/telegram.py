"""Telegram: send alerts and handle the owner's commands. Plain Bot API over HTTPS."""
from __future__ import annotations

import logging
import threading
import time

import requests

from .config import env

log = logging.getLogger(__name__)

HELP = (
    "Flip Finder commands:\n"
    "/check 45 Durham, Bosch washing machine 8kg: profit maths for a listing you found (e.g. Facebook)\n"
    "/pause: stop scanning and alerts\n"
    "/resume: start again\n"
    "/threshold 50: set minimum profit to £50\n"
    "/threshold: show the current minimum profit\n"
    "/bought 12 45: mark alert #12 as bought for £45\n"
    "/status: what's running and this month's spend"
)


class Telegram:
    def __init__(self):
        self.token = env("TELEGRAM_BOT_TOKEN")
        self.chat_id = env("TELEGRAM_CHAT_ID")
        if not self.token or not self.chat_id:
            raise RuntimeError("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID missing from .env")
        self.base = f"https://api.telegram.org/bot{self.token}"

    def send(self, text: str, html: bool = True) -> bool:
        payload = {"chat_id": self.chat_id, "text": text[:4000], "disable_web_page_preview": False}
        if html:
            payload["parse_mode"] = "HTML"
        for attempt in range(3):
            try:
                r = requests.post(f"{self.base}/sendMessage", json=payload, timeout=20)
                if r.ok:
                    return True
                if r.status_code == 429:
                    time.sleep(int(r.json().get("parameters", {}).get("retry_after", 5)))
                    continue
                log.warning("Telegram send failed: %s %s", r.status_code, r.text[:200])
                if html and r.status_code == 400:  # bad HTML: retry as plain text
                    payload.pop("parse_mode", None)
                    continue
                return False
            except requests.RequestException as e:
                log.warning("Telegram send error: %s", e)
                time.sleep(3)
        return False

    def process_pending(self, handler, db) -> int:
        """Scheduled mode: answer any commands sent since the last run, then return."""
        offset = db.kv_get("tg_offset")
        try:
            r = requests.get(f"{self.base}/getUpdates",
                             params={"timeout": 0, "offset": offset, "allowed_updates": '["message"]'}, timeout=30)
            r.raise_for_status()
        except requests.RequestException as e:
            log.info("Telegram poll error: %s", e)
            return 0
        n = 0
        for upd in r.json().get("result", []):
            db.kv_set("tg_offset", upd["update_id"] + 1)
            msg = upd.get("message") or {}
            if str((msg.get("chat") or {}).get("id")) != str(self.chat_id):
                continue
            text = (msg.get("text") or "").strip()
            if not text.startswith("/"):
                continue
            try:
                reply = handler(text)
            except Exception as e:
                log.exception("Command failed")
                reply = f"Sorry, that failed: {e}"
            if reply:
                self.send(reply, html=False)
            n += 1
        return n

    def start_command_listener(self, handler) -> threading.Thread:
        """Long-poll getUpdates in a background thread; only obeys messages from TELEGRAM_CHAT_ID."""
        def loop():
            offset = None
            while True:
                try:
                    r = requests.get(
                        f"{self.base}/getUpdates",
                        params={"timeout": 50, "offset": offset, "allowed_updates": '["message"]'},
                        timeout=60,
                    )
                    r.raise_for_status()
                    for upd in r.json().get("result", []):
                        offset = upd["update_id"] + 1
                        msg = upd.get("message") or {}
                        if str((msg.get("chat") or {}).get("id")) != str(self.chat_id):
                            continue
                        text = (msg.get("text") or "").strip()
                        if text.startswith("/"):
                            try:
                                reply = handler(text)
                            except Exception as e:  # never let a bad command kill the listener
                                log.exception("Command failed")
                                reply = f"Sorry, that failed: {e}"
                            if reply:
                                self.send(reply, html=False)
                except requests.RequestException as e:
                    log.info("Telegram poll error: %s", e)
                    time.sleep(5)
        t = threading.Thread(target=loop, daemon=True, name="telegram-commands")
        t.start()
        return t


def print_chat_ids() -> None:
    """Helper for setup: shows the chat ID of anyone who has messaged the bot."""
    token = env("TELEGRAM_BOT_TOKEN")
    if not token:
        print("Put TELEGRAM_BOT_TOKEN in .env first.")
        return
    me = requests.get(f"https://api.telegram.org/bot{token}/getMe", timeout=20)
    if not me.ok:
        print("Telegram doesn't recognise TELEGRAM_BOT_TOKEN. Copy it again from @BotFather.")
        return
    print(f"Bot: @{me.json()['result'].get('username')}")
    r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=20)
    r.raise_for_status()
    seen = {}
    for upd in r.json().get("result", []):
        chat = (upd.get("message") or {}).get("chat") or {}
        if chat.get("id"):
            seen[chat["id"]] = chat.get("first_name") or chat.get("title") or ""
    if not seen:
        print("No messages found. Open your bot in Telegram, send it 'hi', then run this again.")
    for cid, name in seen.items():
        print(f"TELEGRAM_CHAT_ID={cid}    ({name})")
