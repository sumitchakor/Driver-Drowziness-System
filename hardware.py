"""Camera and buzzer.

Camera: Pi Camera Module on the CSI port (Picamera2), or a USB webcam as a fallback.
Buzzer: 3.3V buzzer, + leg on GPIO23 (physical pin 16), - leg on GND (pin 20).
"""
import threading
import time

import cv2


class Camera:
    def __init__(self, source="auto", width=640, height=480):
        self.kind = None
        self.picam = self.cap = None
        if source in ("auto", "picamera"):
            try:
                from picamera2 import Picamera2
                self.picam = Picamera2()
                cfg = self.picam.create_video_configuration(
                    main={"size": (width, height), "format": "RGB888"})
                self.picam.configure(cfg)
                self.picam.start()
                time.sleep(1.0)                    # let exposure settle
                self.kind = "picamera"
                return
            except Exception as exc:
                self.picam = None
                if source == "picamera":
                    raise RuntimeError(f"Pi Camera not available: {exc}")
        index = 0 if source in ("auto", "usb") else int(source)
        self.cap = cv2.VideoCapture(index)
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        if not self.cap.isOpened():
            raise RuntimeError("No camera found. Check the ribbon cable (blue side towards the "
                               "USB/Ethernet ports) and run:  rpicam-hello --list-cameras")
        self.kind = "usb"

    def read(self):
        """Return a BGR frame (numpy array) or None."""
        if self.picam is not None:
            return self.picam.capture_array()      # 'RGB888' is BGR byte order = OpenCV order
        ok, frame = self.cap.read()
        return frame if ok else None

    def close(self):
        try:
            if self.picam is not None:
                self.picam.stop()
            if self.cap is not None:
                self.cap.release()
        except Exception:
            pass


class Buzzer:
    """3.3V buzzer on a GPIO pin.

    kind = "active"  : buzzer has its own oscillator (sounds when the pin is HIGH) - most 2-leg 3.3V buzzers
    kind = "passive" : needs a tone, so the pin is driven with a 2.5 kHz PWM signal
    While the alarm is on, the buzzer beeps fast (0.3 s on / 0.1 s off) from a background thread.
    """

    def __init__(self, pin=23, kind="active", enabled=True):
        self.dev = None
        self.kind = kind
        self._alarm = threading.Event()
        self._stop = threading.Event()
        if enabled:
            try:
                if kind == "passive":
                    from gpiozero import PWMOutputDevice
                    self.dev = PWMOutputDevice(pin, frequency=2500, initial_value=0)
                else:
                    from gpiozero import OutputDevice
                    self.dev = OutputDevice(pin, initial_value=False)
            except Exception as exc:
                print(f"[buzzer] GPIO not available ({exc}); buzzer actions will only be printed")
        threading.Thread(target=self._run, name="buzzer", daemon=True).start()

    @property
    def is_on(self):
        return self._alarm.is_set()

    def _set(self, level):
        if self.dev is None:
            return
        if self.kind == "passive":
            self.dev.value = 0.5 if level else 0
        else:
            self.dev.value = 1 if level else 0

    def _run(self):
        while not self._stop.is_set():
            if self._alarm.wait(timeout=0.2):
                self._set(True)
                time.sleep(0.3)
                self._set(False)
                time.sleep(0.1)

    def on(self):
        if not self._alarm.is_set():
            if self.dev is None:
                print("[buzzer] ON")
            self._alarm.set()

    def off(self):
        if self._alarm.is_set():
            self._alarm.clear()
            self._set(False)
            if self.dev is None:
                print("[buzzer] OFF")

    def beep(self, times=1, length=0.15, gap=0.15):
        """Short beeps used as signals (start-up, calibration). Blocks for a moment."""
        for _ in range(times):
            self._set(True)
            time.sleep(length)
            self._set(False)
            time.sleep(gap)

    def close(self):
        self._alarm.clear()
        self._stop.set()
        self._set(False)
        if self.dev is not None:
            self.dev.close()
