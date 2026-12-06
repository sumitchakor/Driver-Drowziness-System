"""Tests that run on any computer (no camera, GPS, buzzer or internet needed).

    python3 -m unittest discover tests -v
"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from monitor import (DrowsinessMonitor, ALARM_ON, ALARM_OFF,
                     EMERGENCY_LONG_CLOSURE, EMERGENCY_REPEATED)
from gps_reader import GPSReader, parse_nmea, nmea_checksum_ok
from cloud import CloudClient, alert_text, maps_link, STATUS_ALARM


def run(monitor, pattern, fps=10, start=0.0):
    """pattern: list of (seconds, state). Returns [(time, event), ...]."""
    t, out = start, []
    for seconds, state in pattern:
        for _ in range(int(round(seconds * fps))):
            for ev in monitor.update(t, state):
                out.append((round(t, 2), ev))
            t += 1.0 / fps
    return out


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.m = DrowsinessMonitor(alarm_after=3, emergency_after=10, episodes_for_alert=5,
                                   episode_window=600, open_grace=0.3)

    def test_blink_does_not_alarm(self):
        ev = run(self.m, [(5, False), (0.3, True), (5, False)] * 10)
        self.assertEqual(ev, [])

    def test_2_9_seconds_is_not_enough(self):
        self.assertEqual(run(self.m, [(2, False), (2.9, True), (2, False)]), [])

    def test_buzzer_after_3_seconds_and_off_when_open(self):
        ev = run(self.m, [(1, False), (4, True), (1, False)])
        self.assertEqual([e for _, e in ev], [ALARM_ON, ALARM_OFF])
        self.assertAlmostEqual(ev[0][0], 1 + 3, delta=0.11)        # 3 s after the eyes closed
        self.assertAlmostEqual(ev[1][0], 5 + 0.3, delta=0.11)      # 0.3 s after they opened

    def test_location_alert_after_10_seconds(self):
        ev = run(self.m, [(1, False), (12, True), (1, False)])
        self.assertEqual([e for _, e in ev], [ALARM_ON, EMERGENCY_LONG_CLOSURE, ALARM_OFF])
        self.assertAlmostEqual(ev[1][0], 11, delta=0.11)
        self.assertEqual(sum(e == EMERGENCY_LONG_CLOSURE for _, e in ev), 1)  # only once

    def test_five_episodes_send_alert(self):
        ev = run(self.m, [(4, True), (5, False)] * 5)
        kinds = [e for _, e in ev]
        self.assertEqual(kinds.count(ALARM_ON), 5)
        self.assertEqual(kinds.count(EMERGENCY_REPEATED), 1)
        self.assertEqual(kinds.index(EMERGENCY_REPEATED), 9)   # right after the 5th buzzer (ON,OFF x4, ON)
        # counting starts again: 4 more episodes -> no new alert, the 5th -> alert
        ev2 = run(self.m, [(4, True), (5, False)] * 4, start=100)
        self.assertNotIn(EMERGENCY_REPEATED, [e for _, e in ev2])
        ev3 = run(self.m, [(4, True), (5, False)], start=200)
        self.assertIn(EMERGENCY_REPEATED, [e for _, e in ev3])

    def test_old_episodes_are_forgotten(self):
        run(self.m, [(4, True), (5, False)] * 4)                  # 4 episodes ...
        ev = run(self.m, [(4, True), (5, False)], start=1000)     # ... 5th one 16 min later
        self.assertNotIn(EMERGENCY_REPEATED, [e for _, e in ev])

    def test_short_open_glitch_keeps_counting(self):
        ev = run(self.m, [(2, True), (0.1, False), (1.5, True), (1, False)])
        self.assertIn(ALARM_ON, [e for _, e in ev])

    def test_face_lost_while_closed_keeps_counting(self):
        ev = run(self.m, [(2, True), (9, None), (1, False)])
        kinds = [e for _, e in ev]
        self.assertEqual(kinds, [ALARM_ON, EMERGENCY_LONG_CLOSURE, ALARM_OFF])

    def test_face_lost_while_open_does_nothing(self):
        self.assertEqual(run(self.m, [(2, False), (20, None), (2, False)]), [])


class GPSTests(unittest.TestCase):
    RMC = "$GPRMC,123519,A,1902.6160,N,07252.9340,E,022.4,084.4,230394,003.1,W*{cs}"
    GGA = "$GPGGA,123519,1902.6160,N,07252.9340,E,1,08,0.9,545.4,M,46.9,M,,*{cs}"

    @staticmethod
    def with_cs(s):
        body = s[1:s.index("*")]
        cs = 0
        for ch in body:
            cs ^= ord(ch)
        return s.format(cs=f"{cs:02X}")

    def test_checksum(self):
        good = self.with_cs(self.RMC)
        self.assertTrue(nmea_checksum_ok(good))
        self.assertFalse(nmea_checksum_ok(good[:-2] + "00"))
        self.assertIsNone(parse_nmea(good[:-2] + "00"))

    def test_parse_rmc(self):
        m = parse_nmea(self.with_cs(self.RMC))
        self.assertTrue(m["valid"])
        self.assertAlmostEqual(m["lat"], 19 + 2.6160 / 60, places=5)
        self.assertAlmostEqual(m["lon"], 72 + 52.9340 / 60, places=5)
        self.assertAlmostEqual(m["speed_kmh"], 41.5, places=1)

    def test_south_west_negative(self):
        s = self.with_cs("$GNRMC,123519,A,3352.0000,S,15112.0000,W,0.0,0.0,230394,,*{cs}")
        m = parse_nmea(s)
        self.assertLess(m["lat"], 0)
        self.assertLess(m["lon"], 0)

    def test_reader_fix_and_no_fix(self):
        g = GPSReader()
        self.assertIsNone(g.position())
        g.feed(self.with_cs("$GPRMC,123519,V,,,,,,,230394,,*{cs}"))       # no fix
        self.assertIsNone(g.position())
        g.feed(self.with_cs(self.GGA))
        g.feed(self.with_cs(self.RMC))
        self.assertEqual(g.satellites, 8)
        lat, lon = g.position()
        self.assertAlmostEqual(lat, 19.0436, places=4)
        g.max_age = 0                                                     # fix too old
        time.sleep(0.01)
        self.assertIsNone(g.position())
        self.assertIsNotNone(g.last_known())

    def test_garbage_is_ignored(self):
        g = GPSReader()
        for line in ["", "hello", "$GPRMC,broken*ZZ", "\x00\xff$GP"]:
            g.feed(line)
        self.assertIsNone(g.position())


class FakeResponse:
    def __init__(self, code=200, text="1"):
        self.status_code, self.text = code, text


class FakeHTTP:
    def __init__(self, fail_times=0):
        self.calls, self.fail_times = [], fail_times

    def _call(self, kind, url, **kw):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise ConnectionError("no internet")
        self.calls.append((kind, url, kw))
        return FakeResponse()

    def get(self, url, **kw):
        return self._call("GET", url, **kw)

    def post(self, url, **kw):
        return self._call("POST", url, **kw)


class CloudTests(unittest.TestCase):
    def test_alert_text(self):
        t = alert_text("Car 1", "Eyes closed for more than 10 seconds", (19.0436, 72.8634), None)
        self.assertIn("Car 1", t)
        self.assertIn(maps_link(19.0436, 72.8634), t)
        t2 = alert_text("Car 1", "x", None, (19.0, 72.0))
        self.assertIn("Last known location", t2)
        self.assertIn("not available", alert_text("Car 1", "x", None, None))

    def test_alert_sends_message_and_pin(self):
        http = FakeHTTP()
        c = CloudClient("TOKEN", "123", "", "Car 1", http=http).start()
        c.send_alert("Eyes closed for more than 10 seconds", (19.0436, 72.8634))
        c.flush(timeout=5)
        urls = [u for _, u, _ in http.calls]
        self.assertTrue(urls[0].endswith("/botTOKEN/sendMessage"))
        self.assertTrue(urls[1].endswith("/botTOKEN/sendLocation"))
        self.assertEqual(http.calls[1][2]["json"]["latitude"], 19.0436)
        self.assertEqual(c.pending(), 0)

    def test_thingspeak_fields(self):
        http = FakeHTTP()
        c = CloudClient("", "", "KEY", http=http).start()
        c.log_status((19.0436, 72.8634), 0.287, STATUS_ALARM, 2, note="hello")
        c.flush(timeout=20)
        kind, url, kw = http.calls[0]
        self.assertEqual(url, "https://api.thingspeak.com/update")
        p = kw["params"]
        self.assertEqual((p["api_key"], p["field1"], p["field2"], p["field3"], p["field4"], p["field5"]),
                         ("KEY", "19.043600", "72.863400", "0.287", 1, 2))

    def test_retry_when_offline(self):
        import cloud
        http = FakeHTTP(fail_times=1)
        c = CloudClient("TOKEN", "123", "", http=http)
        orig = cloud.time.sleep
        cloud.time.sleep = lambda s: orig(min(s, 0.05))        # do not wait 10 s in the test
        try:
            c.start()
            c.send_text("hello")
            c.flush(timeout=5)
        finally:
            cloud.time.sleep = orig
        self.assertEqual(len(http.calls), 1)                   # delivered on the second try
        self.assertEqual(c.pending(), 0)

    def test_disabled_without_keys(self):
        http = FakeHTTP()
        c = CloudClient("", "", "", http=http).start()
        c.send_alert("x", (1, 2))
        c.log_status((1, 2), 0.3, 0, 0)
        c.flush(timeout=2)
        self.assertEqual(http.calls, [])


class SystemTests(unittest.TestCase):
    """The whole main loop with a fake camera, detector, buzzer, GPS and clock."""

    def test_full_scenario(self):
        import drowsiness
        from detector import FrameResult

        clock = {"t": 0.0}
        script = [(2, 0.32), (4, 0.12), (2, 0.32), (12, 0.10), (2, 0.33)]  # (seconds, EAR)
        frames = []
        for sec, ear in script:
            frames += [ear] * int(sec * 10)

        class Cam:
            def read(self):
                return "frame"

        class Det:
            backend = "lbf"
            i = 0

            def prepare(self, f):
                return f, f

            def analyse(self, g):
                ear = frames[min(Det.i, len(frames) - 1)]
                Det.i += 1
                clock["t"] += 0.1
                return FrameResult(face=(0, 0, 10, 10), ear=ear)

        class Buz:
            is_on = False
            history = []

            def on(self):
                Buz.is_on = True
                Buz.history.append(("on", round(clock["t"], 1)))

            def off(self):
                Buz.is_on = False
                Buz.history.append(("off", round(clock["t"], 1)))

        gps = GPSReader()
        gps.feed(GPSTests.with_cs(GPSTests.RMC))
        http = FakeHTTP()
        cloud = CloudClient("TOKEN", "123", "", "Car 1", http=http).start()

        class Log:
            rows = []

            def write(self, ev, detail="", position=None):
                Log.rows.append((ev, detail, position))

        s = drowsiness.load_settings(os.path.join(os.path.dirname(drowsiness.__file__), "config.ini"))
        s["ear_threshold"] = 0.2
        sysm = drowsiness.DrowsinessSystem(s, Cam(), Det(), Buz(), gps, cloud, Log(),
                                           clock=lambda: clock["t"])
        sysm.last_print = 1e9                                  # keep the test output quiet
        for _ in range(len(frames)):
            sysm.step()
        cloud.flush(timeout=5)

        self.assertEqual([h[0] for h in Buz.history], ["on", "off", "on", "off"])
        emergencies = [r for r in Log.rows if r[0] == "EMERGENCY"]
        self.assertEqual(len(emergencies), 1)
        self.assertIn("10 seconds", emergencies[0][1])
        self.assertAlmostEqual(emergencies[0][2][0], 19.0436, places=4)
        sent = [kw["json"] for _, _, kw in http.calls]
        self.assertTrue(any("maps.google.com" in j.get("text", "") for j in sent))
        self.assertTrue(any("latitude" in j for j in sent))


if __name__ == "__main__":
    unittest.main()
