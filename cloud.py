"""Cloud part of the project.

Two free cloud services are used, both over HTTPS from the Raspberry Pi's Wi-Fi:

1. ThingSpeak (cloud IoT platform, MathWorks)
   Every `log_interval` seconds the Pi uploads latitude, longitude, eye ratio,
   status and drowsy-episode count. ThingSpeak stores the data in the cloud
   and shows it as charts on a web dashboard (the "cloud dashboard").

2. Telegram Bot API (cloud messaging)
   When an emergency is detected the Pi sends a message with the Google Maps
   link and a map pin to the emergency contact's Telegram app.

All network calls run in a background thread with a queue, so a slow or
missing internet connection never delays the buzzer. Failed messages are
retried until they are delivered (or become too old).
"""
import queue
import threading
import time
from datetime import datetime

THINGSPEAK_URL = "https://api.thingspeak.com/update"
TELEGRAM_URL = "https://api.telegram.org/bot{token}/{method}"

STATUS_AWAKE, STATUS_ALARM, STATUS_EMERGENCY = 0, 1, 2


def maps_link(lat, lon):
    return f"https://maps.google.com/?q={lat:.6f},{lon:.6f}"


def alert_text(vehicle, reason, position, last_known, when=None):
    when = when or datetime.now()
    lines = [f"🚨 DROWSINESS EMERGENCY – {vehicle}",
             f"Reason: {reason}",
             f"Time: {when:%d-%m-%Y %H:%M:%S}"]
    if position:
        lines.append(f"Location: {position[0]:.6f}, {position[1]:.6f}")
        lines.append(maps_link(*position))
    elif last_known:
        lines.append("Live GPS fix not available. Last known location:")
        lines.append(maps_link(*last_known))
    else:
        lines.append("Location: GPS fix not available yet.")
    return "\n".join(lines)


class CloudClient:
    def __init__(self, telegram_token="", telegram_chat_id="", thingspeak_key="",
                 vehicle="Vehicle", http=None, max_age=3600.0):
        self.token = telegram_token.strip()
        self.chat_id = str(telegram_chat_id).strip()
        self.ts_key = thingspeak_key.strip()
        self.vehicle = vehicle
        self.max_age = max_age                    # give up on a message after 1 hour
        if http is None:
            import requests
            http = requests.Session()
        self.http = http
        self._qs = {"telegram": queue.Queue(), "thingspeak": queue.Queue()}
        self._last_ts_upload = 0.0
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._busy = 0                            # jobs being sent or waiting for a retry
        self.sent = []                            # (kind, ok) history, used by --test-cloud
        self.last_error = None

    @property
    def telegram_enabled(self):
        return bool(self.token and self.chat_id)

    @property
    def thingspeak_enabled(self):
        return bool(self.ts_key)

    # ---------------- public API (never blocks) ----------------
    def start(self):
        # one worker per service, so a slow ThingSpeak upload never delays an emergency message
        for kind in self._qs:
            threading.Thread(target=self._worker, args=(kind,), name=f"cloud-{kind}", daemon=True).start()
        return self

    def stop(self):
        self._stop.set()

    def log_status(self, position, ear, status, episodes, note=""):
        """Queue one ThingSpeak data point (dropped if ThingSpeak is not set up)."""
        if not self.thingspeak_enabled:
            return
        params = {"api_key": self.ts_key, "field3": "" if ear is None else f"{ear:.3f}",
                  "field4": status, "field5": episodes}
        if position:
            params["field1"] = f"{position[0]:.6f}"
            params["field2"] = f"{position[1]:.6f}"
        if note:
            params["status"] = note
        self._qs["thingspeak"].put({"kind": "thingspeak", "params": params, "created": time.time()})

    def send_alert(self, reason, position, last_known=None):
        """Queue an emergency alert: Telegram message (+ map pin) and a ThingSpeak point."""
        text = alert_text(self.vehicle, reason, position, last_known)
        if self.telegram_enabled:
            self._qs["telegram"].put({"kind": "telegram", "method": "sendMessage",
                                      "data": {"chat_id": self.chat_id, "text": text,
                                               "disable_web_page_preview": False},
                                      "created": time.time()})
            pin = position or last_known
            if pin:
                self._qs["telegram"].put({"kind": "telegram", "method": "sendLocation",
                                          "data": {"chat_id": self.chat_id, "latitude": pin[0],
                                                   "longitude": pin[1]},
                                          "created": time.time()})
        return text

    def send_text(self, text):
        if self.telegram_enabled:
            self._qs["telegram"].put({"kind": "telegram", "method": "sendMessage",
                                      "data": {"chat_id": self.chat_id, "text": text},
                                      "created": time.time()})

    def pending(self):
        return sum(q.qsize() for q in self._qs.values()) + self._busy

    # ---------------- worker ----------------
    def _deliver(self, job):
        """Send one job. Returns True when done (sent, or not worth retrying)."""
        if job["kind"] == "thingspeak":
            wait = 16.0 - (time.time() - self._last_ts_upload)   # free plan: 1 update / 15 s
            if wait > 0:
                time.sleep(wait)
            r = self.http.get(THINGSPEAK_URL, params=job["params"], timeout=10)
            self._last_ts_upload = time.time()
            ok = r.status_code == 200 and r.text.strip() not in ("", "0")
            if not ok:
                self.last_error = f"ThingSpeak HTTP {r.status_code}: {r.text[:80]}"
            self.sent.append(("thingspeak", ok))
            return ok or r.status_code in (400, 401, 403)          # wrong key: do not retry
        url = TELEGRAM_URL.format(token=self.token, method=job["method"])
        r = self.http.post(url, json=job["data"], timeout=10)
        ok = r.status_code == 200
        if not ok:
            self.last_error = f"Telegram HTTP {r.status_code}: {r.text[:120]}"
        self.sent.append((job["method"], ok))
        return ok or r.status_code in (400, 401, 403, 404)         # bad token/chat id: do not retry

    def _worker(self, kind):
        q, retry = self._qs[kind], []
        while not self._stop.is_set():
            from_retry = bool(retry)
            try:
                job = retry.pop(0) if retry else q.get(timeout=1)
            except queue.Empty:
                continue
            if not from_retry:
                with self._lock:
                    self._busy += 1
            if time.time() - job["created"] > self.max_age:
                done = True                          # too old: drop it
            else:
                try:
                    done = self._deliver(job)
                except Exception as exc:             # no internet, DNS error, timeout ...
                    self.last_error = f"{type(exc).__name__}: {exc}"
                    done = False
            if done:
                with self._lock:
                    self._busy -= 1
            else:
                retry.append(job)
                time.sleep(10)                       # wait before trying again

    def flush(self, timeout=60.0):
        """Wait until the queue is empty (used by --test-cloud)."""
        end = time.time() + timeout
        while time.time() < end and self.pending():
            time.sleep(0.5)


def find_chat_id(token, http=None):
    """Return chat ids that have messaged the bot (helper for setting up Telegram)."""
    if http is None:
        import requests
        http = requests
    r = http.get(TELEGRAM_URL.format(token=token, method="getUpdates"), timeout=10)
    data = r.json()
    chats = {}
    for upd in data.get("result", []):
        msg = upd.get("message") or upd.get("channel_post") or {}
        chat = msg.get("chat")
        if chat:
            name = chat.get("first_name") or chat.get("title") or ""
            chats[chat["id"]] = name
    return chats
