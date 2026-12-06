"""NEO-6M GPS reader.

The module sends NMEA text sentences over the serial port (/dev/serial0, 9600 baud).
A background thread reads them and keeps the latest valid position.
Only the standard library and pySerial are needed.
"""
import threading
import time


def nmea_checksum_ok(sentence):
    """True if the '*XX' checksum at the end of an NMEA sentence is correct."""
    if not sentence.startswith("$") or "*" not in sentence:
        return False
    body, _, given = sentence[1:].partition("*")
    calc = 0
    for ch in body:
        calc ^= ord(ch)
    try:
        return calc == int(given[:2], 16)
    except ValueError:
        return False


def _to_degrees(value, hemisphere):
    """NMEA 'ddmm.mmmm' / 'dddmm.mmmm' -> signed decimal degrees."""
    if not value or not hemisphere:
        return None
    dot = value.index(".") if "." in value else len(value)
    degrees = float(value[:dot - 2])
    minutes = float(value[dot - 2:])
    result = degrees + minutes / 60.0
    if hemisphere in ("S", "W"):
        result = -result
    return round(result, 6)


def parse_nmea(sentence):
    """Parse one NMEA sentence.

    Returns a dict for RMC sentences (position + validity) and GGA sentences
    (position + satellites); None for anything else or for bad checksums.
    """
    sentence = sentence.strip()
    if not nmea_checksum_ok(sentence):
        return None
    fields = sentence[1:sentence.index("*")].split(",")
    kind = fields[0][2:]            # GPRMC / GNRMC -> RMC
    try:
        if kind == "RMC" and len(fields) >= 7:
            return {
                "type": "RMC",
                "valid": fields[2] == "A",
                "lat": _to_degrees(fields[3], fields[4]),
                "lon": _to_degrees(fields[5], fields[6]),
                "speed_kmh": round(float(fields[7]) * 1.852, 1) if len(fields) > 7 and fields[7] else None,
            }
        if kind == "GGA" and len(fields) >= 8:
            return {
                "type": "GGA",
                "valid": fields[6] not in ("", "0"),
                "lat": _to_degrees(fields[2], fields[3]),
                "lon": _to_degrees(fields[4], fields[5]),
                "satellites": int(fields[7]) if fields[7] else 0,
            }
    except (ValueError, IndexError):
        return None
    return None


class GPSReader:
    """Reads the GPS in a background thread. Use .position() to get (lat, lon) or None."""

    def __init__(self, port="/dev/serial0", baud=9600, max_age=30.0):
        self.port, self.baud, self.max_age = port, baud, max_age
        self._lock = threading.Lock()
        self._lat = self._lon = None
        self._fix_time = None          # time.monotonic() of the last valid fix
        self._last_known = None        # (lat, lon) kept even when the fix is lost
        self.satellites = 0
        self.speed_kmh = None
        self.error = None
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name="gps", daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()

    def feed(self, line):
        """Process one NMEA line (used by the thread, and by the tests)."""
        msg = parse_nmea(line)
        if not msg:
            return
        with self._lock:
            if msg["type"] == "GGA":
                self.satellites = msg["satellites"]
            if msg["valid"] and msg["lat"] is not None and msg["lon"] is not None:
                self._lat, self._lon = msg["lat"], msg["lon"]
                self._fix_time = time.monotonic()
                self._last_known = (msg["lat"], msg["lon"])
                if msg["type"] == "RMC" and msg.get("speed_kmh") is not None:
                    self.speed_kmh = msg["speed_kmh"]

    def position(self):
        """Current (lat, lon) if the fix is recent, otherwise None."""
        with self._lock:
            if self._fix_time is None or time.monotonic() - self._fix_time > self.max_age:
                return None
            return (self._lat, self._lon)

    def last_known(self):
        """Last position ever received (may be old), or None."""
        with self._lock:
            return self._last_known

    def _run(self):
        try:
            import serial  # pySerial
        except ImportError:
            self.error = "pyserial is not installed"
            return
        while not self._stop.is_set():
            try:
                with serial.Serial(self.port, self.baud, timeout=1) as ser:
                    self.error = None
                    while not self._stop.is_set():
                        raw = ser.readline()
                        if raw:
                            self.feed(raw.decode("ascii", errors="ignore"))
            except Exception as exc:          # port missing, unplugged, ...
                self.error = f"{type(exc).__name__}: {exc}"
                time.sleep(5)                  # try again later
