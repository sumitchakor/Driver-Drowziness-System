#!/usr/bin/env python3
"""Driver Drowsiness Detection System - Raspberry Pi 3

  * Eyes closed > 3 s                               -> buzzer beeps until the eyes open
  * Eyes still closed after 10 s                    -> emergency alert with GPS location (cloud)
  * Buzzer went off 5 times within 10 minutes       -> emergency alert with GPS location (cloud)
  * Every 20 s: location + status uploaded to the ThingSpeak cloud dashboard

Run:                python3 drowsiness.py
With video window:  python3 drowsiness.py --show
Set-up helpers:     --calibrate  --test-buzzer  --test-gps  --test-cloud  --get-chat-id
"""
import argparse
import configparser
import csv
import json
import os
import signal
import sys
import time
from collections import deque
from datetime import datetime

from monitor import (DrowsinessMonitor, ALARM_ON, ALARM_OFF,
                     EMERGENCY_LONG_CLOSURE, EMERGENCY_REPEATED)
from gps_reader import GPSReader
from cloud import CloudClient, find_chat_id, maps_link, STATUS_AWAKE, STATUS_ALARM, STATUS_EMERGENCY

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(HERE, "config.ini")
CALIBRATION_FILE = os.path.join(HERE, "calibration.json")
LOG_DIR = os.path.join(HERE, "logs")


# ---------------------------------------------------------------- settings
def load_settings(path=CONFIG_FILE):
    cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    if not cp.read(path):
        sys.exit(f"Settings file not found: {path}")
    d, h, c = cp["detection"], cp["hardware"], cp["cloud"]
    s = {
        "alarm_after": d.getfloat("alarm_after_seconds", 3),
        "emergency_after": d.getfloat("emergency_after_seconds", 10),
        "episodes_for_alert": d.getint("episodes_for_alert", 5),
        "episode_window": d.getfloat("episode_window_minutes", 10) * 60,
        "open_grace": d.getfloat("open_grace_seconds", 0.3),
        "ear_threshold": d.getfloat("ear_threshold", 0.22),
        "frame_width": d.getint("frame_width", 320),
        "backend": d.get("backend", "auto").strip(),
        "buzzer_pin": h.getint("buzzer_pin", 23),
        "buzzer_type": h.get("buzzer_type", "active").strip(),
        "gps_port": h.get("gps_port", "/dev/serial0").strip(),
        "gps_baud": h.getint("gps_baud", 9600),
        "camera": h.get("camera", "auto").strip(),
        "vehicle": c.get("vehicle_name", "Vehicle").strip(),
        "tg_token": c.get("telegram_bot_token", "").strip(),
        "tg_chat": c.get("telegram_chat_id", "").strip(),
        "ts_key": c.get("thingspeak_write_api_key", "").strip(),
        "log_interval": max(16.0, c.getfloat("log_interval_seconds", 20)),
    }
    s["threshold_source"] = "config.ini"
    if os.path.exists(CALIBRATION_FILE):
        try:
            with open(CALIBRATION_FILE) as f:
                s["ear_threshold"] = float(json.load(f)["ear_threshold"])
                s["threshold_source"] = "calibration.json"
        except (ValueError, KeyError, OSError):
            pass
    return s


# ---------------------------------------------------------------- local event log
class EventLog:
    """Every event is also written to logs/events.csv on the SD card."""

    def __init__(self):
        os.makedirs(LOG_DIR, exist_ok=True)
        self.path = os.path.join(LOG_DIR, "events.csv")
        new = not os.path.exists(self.path)
        self.f = open(self.path, "a", newline="")
        self.w = csv.writer(self.f)
        if new:
            self.w.writerow(["time", "event", "detail", "latitude", "longitude"])

    def write(self, event, detail="", position=None):
        lat, lon = position if position else ("", "")
        self.w.writerow([datetime.now().isoformat(timespec="seconds"), event, detail, lat, lon])
        self.f.flush()
        print(f"[{datetime.now():%H:%M:%S}] {event} {detail}")


# ---------------------------------------------------------------- main loop
class DrowsinessSystem:
    def __init__(self, s, camera, detector, buzzer, gps, cloud, log, show=False, clock=time.monotonic):
        self.s, self.camera, self.detector = s, camera, detector
        self.buzzer, self.gps, self.cloud, self.log = buzzer, gps, cloud, log
        self.show, self.clock = show, clock
        self.monitor = DrowsinessMonitor(s["alarm_after"], s["emergency_after"],
                                         s["episodes_for_alert"], s["episode_window"],
                                         s["open_grace"])
        self.ears = deque(maxlen=3)           # smooth the EAR over the last 3 frames
        self.running = True
        self.status = STATUS_AWAKE
        self.last_upload = -1e9
        self.last_print = -1e9
        self.followup_until = None            # send the location later if GPS had no fix
        self.frames = 0

    def eyes_closed(self, result):
        """True / False / None (no face) for one frame."""
        if result.face is None:
            return None
        if result.ear is not None:
            self.ears.append(result.ear)
            return sum(self.ears) / len(self.ears) < self.s["ear_threshold"]
        return result.eyes_closed                 # Haar-eye backend

    def emergency(self, reason):
        pos = self.gps.position()
        last = self.gps.last_known()
        self.status = STATUS_EMERGENCY
        self.log.write("EMERGENCY", reason, pos or last)
        self.cloud.send_alert(reason, pos, last)
        self.cloud.log_status(pos or last, self.ears[-1] if self.ears else None,
                              STATUS_EMERGENCY, self.monitor.episodes_in_window(self.clock()),
                              note=reason)
        self.last_upload = self.clock()
        if pos is None:                            # try again for 10 minutes once GPS has a fix
            self.followup_until = self.clock() + 600

    def handle(self, events, now):
        for ev in events:
            if ev == ALARM_ON:
                self.buzzer.on()
                self.status = STATUS_ALARM
                self.log.write("BUZZER_ON", f"eyes closed {self.s['alarm_after']:g}s "
                               f"(episode {self.monitor.episodes_in_window(now) or self.s['episodes_for_alert']}"
                               f"/{self.s['episodes_for_alert']})", self.gps.position())
            elif ev == ALARM_OFF:
                self.buzzer.off()
                self.status = STATUS_AWAKE
                self.log.write("BUZZER_OFF", "eyes open again")
            elif ev == EMERGENCY_LONG_CLOSURE:
                self.emergency(f"Eyes closed for more than {self.s['emergency_after']:g} seconds")
            elif ev == EMERGENCY_REPEATED:
                self.emergency(f"Buzzer went off {self.s['episodes_for_alert']} times within "
                               f"{self.s['episode_window'] / 60:g} minutes")

    def step(self):
        frame = self.camera.read()
        if frame is None:
            time.sleep(0.05)
            return
        now = self.clock()
        small, gray = self.detector.prepare(frame)
        result = self.detector.analyse(gray)
        events = self.monitor.update(now, self.eyes_closed(result))
        self.handle(events, now)
        self.frames += 1

        if self.followup_until is not None:
            pos = self.gps.position()
            if pos:
                self.cloud.send_text(f"📍 Updated location for the last alert ({self.s['vehicle']}):\n"
                                     f"{maps_link(*pos)}")
                self.followup_until = None
            elif now > self.followup_until:
                self.followup_until = None

        if now - self.last_upload >= self.s["log_interval"]:
            self.last_upload = now
            self.cloud.log_status(self.gps.position(), self.ears[-1] if self.ears else None,
                                  STATUS_ALARM if self.monitor.alarm_on else STATUS_AWAKE,
                                  self.monitor.episodes_in_window(now))

        if now - self.last_print >= 2:
            self.last_print = now
            ear = "--" if not self.ears else f"{self.ears[-1]:.2f}"
            pos = self.gps.position()
            print(f"face={'yes' if result.face is not None else 'no '} EAR={ear} "
                  f"closed={self.monitor.closed_for(now):4.1f}s buzzer={'ON ' if self.buzzer.is_on else 'off'} "
                  f"episodes={self.monitor.episodes_in_window(now)} "
                  f"gps={'%.5f,%.5f' % pos if pos else 'no fix'} cloud_queue={self.cloud.pending()}",
                  flush=True)

        if self.show:
            import cv2
            label = {STATUS_AWAKE: "AWAKE", STATUS_ALARM: "ALARM", STATUS_EMERGENCY: "EMERGENCY"}[self.status]
            self.detector.draw(small, result, self.monitor.closed_for(now), self.s["ear_threshold"], label)
            cv2.imshow("Driver drowsiness (press q to quit)", small)
            if cv2.waitKey(1) & 0xFF == ord("q"):
                self.running = False

    def run(self):
        while self.running:
            self.step()


# ---------------------------------------------------------------- helpers / tests
def calibrate(camera, detector, buzzer):
    if detector.backend == "haar":
        print("Calibration is only needed for the EAR backends (dlib / lbf).")
        return

    def collect(seconds, skip=0.7):
        vals, start = [], time.monotonic()
        while time.monotonic() - start < seconds:
            frame = camera.read()
            if frame is None:
                continue
            r = detector.analyse(detector.prepare(frame)[1])
            if r.ear is not None and time.monotonic() - start > skip:
                vals.append(r.ear)
        return sorted(vals)

    print("\nCALIBRATION - sit in the driving position facing the camera.")
    print("1 beep  = keep your eyes OPEN (5 s)")
    print("2 beeps = CLOSE your eyes (4 s)")
    print("3 beeps = done\n")
    time.sleep(2)
    buzzer.beep(1)
    open_vals = collect(5)
    buzzer.beep(2)
    closed_vals = collect(4, skip=1.0)
    buzzer.beep(3)
    if len(open_vals) < 5:
        print("Face not found clearly enough. Improve the lighting / camera position and try again.")
        return
    med = lambda v: v[len(v) // 2]
    open_ear = med(open_vals)
    closed_ear = med(closed_vals) if len(closed_vals) >= 3 else None
    if closed_ear is not None and open_ear - closed_ear >= 0.04:
        thr = (open_ear + closed_ear) / 2
    else:
        thr = open_ear * 0.75
        print("Closed-eye value not clear; using 75% of the open-eye value.")
    thr = round(min(max(thr, 0.12), 0.35), 3)
    with open(CALIBRATION_FILE, "w") as f:
        json.dump({"ear_threshold": thr, "open_ear": round(open_ear, 3),
                   "closed_ear": None if closed_ear is None else round(closed_ear, 3),
                   "backend": detector.backend, "date": datetime.now().isoformat(timespec="seconds")},
                  f, indent=2)
    print(f"Open-eye EAR {open_ear:.3f}, closed-eye EAR "
          f"{'--' if closed_ear is None else f'{closed_ear:.3f}'} -> threshold {thr}")
    print(f"Saved to {CALIBRATION_FILE}")


def test_buzzer(s):
    from hardware import Buzzer
    b = Buzzer(s["buzzer_pin"], s["buzzer_type"])
    print(f"Buzzer on GPIO{s['buzzer_pin']}: 3 short beeps, then 3 seconds of alarm beeping ...")
    b.beep(3)
    time.sleep(0.5)
    b.on()
    time.sleep(3)
    b.off()
    b.close()
    print("Done. If you heard nothing: check + leg -> pin 16, - leg -> pin 20; "
          "or set buzzer_type = passive in config.ini.")


def test_gps(s):
    g = GPSReader(s["gps_port"], s["gps_baud"]).start()
    print(f"Reading GPS on {s['gps_port']} for 60 s (Ctrl+C to stop). "
          "First fix outdoors can take 1-5 minutes; the module LED blinks once it has a fix.")
    try:
        for i in range(60):
            time.sleep(1)
            pos = g.position()
            state = g.error or (f"FIX {pos[0]:.6f}, {pos[1]:.6f}  {maps_link(*pos)}" if pos
                                else f"no fix yet (satellites: {g.satellites})")
            print(f"{i + 1:2d}s  {state}")
    except KeyboardInterrupt:
        pass


def test_cloud(s):
    c = CloudClient(s["tg_token"], s["tg_chat"], s["ts_key"], s["vehicle"]).start()
    if not (c.telegram_enabled or c.thingspeak_enabled):
        sys.exit("No cloud keys in config.ini yet (see README steps 6 and 7).")
    print("Checking the GPS for 5 s ...")
    gps = GPSReader(s["gps_port"], s["gps_baud"]).start()
    time.sleep(5)
    pos, last = gps.position(), gps.last_known()
    print("Sending a TEST alert to Telegram and one data point to ThingSpeak ...")
    c.send_alert("TEST message - the system is working", pos, last)
    c.log_status(pos or last, 0.30, STATUS_AWAKE, 0, note="test")
    c.flush(timeout=60)
    for kind, ok in c.sent:
        print(f"  {kind:12s} {'OK' if ok else 'FAILED'}")
    if c.last_error:
        print("Last error:", c.last_error)


# ---------------------------------------------------------------- entry point
def main():
    ap = argparse.ArgumentParser(description="Driver drowsiness detection (Raspberry Pi 3)")
    ap.add_argument("--show", action="store_true", help="show the camera window (needs a monitor)")
    ap.add_argument("--camera", help="override camera: picamera, usb, a device number or a video file")
    ap.add_argument("--no-cloud", action="store_true", help="do not send anything to the cloud")
    ap.add_argument("--calibrate", action="store_true", help="measure the EAR threshold for this driver")
    ap.add_argument("--test-buzzer", action="store_true")
    ap.add_argument("--test-gps", action="store_true")
    ap.add_argument("--test-cloud", action="store_true")
    ap.add_argument("--get-chat-id", action="store_true", help="show the Telegram chat id(s) for the bot token")
    args = ap.parse_args()
    s = load_settings()

    if args.test_buzzer:
        return test_buzzer(s)
    if args.test_gps:
        return test_gps(s)
    if args.test_cloud:
        return test_cloud(s)
    if args.get_chat_id:
        if not s["tg_token"]:
            sys.exit("Put telegram_bot_token in config.ini first.")
        chats = find_chat_id(s["tg_token"])
        if not chats:
            print("No messages found. Open your bot in Telegram, send it 'hi', then run this again.")
        for cid, name in chats.items():
            print(f"chat id {cid}   ({name})   -> put this in config.ini as telegram_chat_id")
        return

    from detector import EyeDetector
    from hardware import Camera, Buzzer
    detector = EyeDetector(s["backend"], s["frame_width"])
    source = args.camera or s["camera"]
    camera = VideoFileCamera(source) if os.path.isfile(str(source)) else Camera(source)
    buzzer = Buzzer(s["buzzer_pin"], s["buzzer_type"])
    print(f"Camera: {getattr(camera, 'kind', 'file')}   detector: {detector.backend}   "
          f"EAR threshold: {s['ear_threshold']} (from {s['threshold_source']})")

    if args.calibrate:
        try:
            calibrate(camera, detector, buzzer)
        finally:
            camera.close()
            buzzer.close()
        return

    gps = GPSReader(s["gps_port"], s["gps_baud"]).start()
    if args.no_cloud:
        s["tg_token"] = s["ts_key"] = ""
    cloud = CloudClient(s["tg_token"], s["tg_chat"], s["ts_key"], s["vehicle"]).start()
    print(f"Cloud: Telegram {'ON' if cloud.telegram_enabled else 'off'}, "
          f"ThingSpeak {'ON' if cloud.thingspeak_enabled else 'off'}")
    log = EventLog()
    system = DrowsinessSystem(s, camera, detector, buzzer, gps, cloud, log, show=args.show)

    def stop(*_):
        system.running = False
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    log.write("START", f"detector={detector.backend} threshold={s['ear_threshold']}")
    cloud.send_text(f"✅ Driver drowsiness system started ({s['vehicle']}).")
    buzzer.beep(2)                                 # 2 short beeps = system ready
    try:
        system.run()
    finally:
        buzzer.off()
        buzzer.close()
        camera.close()
        gps.stop()
        log.write("STOP")
        if system.show:
            import cv2
            cv2.destroyAllWindows()


class VideoFileCamera:
    """Lets you test the program with a recorded video instead of the camera."""
    kind = "video file"

    def __init__(self, path):
        import cv2
        self.cap = cv2.VideoCapture(path)
        fps = self.cap.get(cv2.CAP_PROP_FPS) or 15
        self.delay = 1.0 / fps

    def read(self):
        time.sleep(self.delay)                     # play at real speed so the timers make sense
        ok, frame = self.cap.read()
        if not ok:
            raise SystemExit("End of video file.")
        return frame

    def close(self):
        self.cap.release()


if __name__ == "__main__":
    main()
