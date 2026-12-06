"""Decision logic: when to sound the buzzer and when to send an emergency alert.

This file has no hardware code, so it can be tested on any computer
(see tests/test_monitor.py).

Rules (all numbers come from config.ini):
  * Eyes closed for `alarm_after` seconds (3 s)        -> buzzer ON
  * Eyes open again (for `open_grace` seconds)          -> buzzer OFF
  * Eyes still closed after `emergency_after` seconds (10 s)
                                                        -> emergency alert with location
  * `episodes_for_alert` buzzer episodes (5) within `episode_window` seconds
                                                        -> emergency alert with location
"""
from collections import deque

ALARM_ON = "ALARM_ON"
ALARM_OFF = "ALARM_OFF"
EMERGENCY_LONG_CLOSURE = "EMERGENCY_LONG_CLOSURE"
EMERGENCY_REPEATED = "EMERGENCY_REPEATED"


class DrowsinessMonitor:
    def __init__(self, alarm_after=3.0, emergency_after=10.0, episodes_for_alert=5,
                 episode_window=600.0, open_grace=0.3):
        if emergency_after <= alarm_after:
            raise ValueError("emergency_after must be longer than alarm_after")
        self.alarm_after = alarm_after
        self.emergency_after = emergency_after
        self.episodes_for_alert = episodes_for_alert
        self.episode_window = episode_window
        self.open_grace = open_grace

        self.closed_since = None      # when the current eye closure started
        self.open_since = None        # when the eyes re-opened (grace period)
        self.alarm_on = False
        self.long_alert_sent = False  # 10 s alert already sent for this closure
        self.episodes = deque()       # start times of buzzer episodes

    # ------------------------------------------------------------------
    def closed_for(self, now):
        """Seconds the eyes have been closed (0 when open)."""
        return 0.0 if self.closed_since is None else now - self.closed_since

    def episodes_in_window(self, now):
        self._forget_old_episodes(now)
        return len(self.episodes)

    def _forget_old_episodes(self, now):
        while self.episodes and now - self.episodes[0] > self.episode_window:
            self.episodes.popleft()

    # ------------------------------------------------------------------
    def update(self, now, eyes_closed):
        """Feed one camera frame.

        now          -- time in seconds (time.monotonic())
        eyes_closed  -- True (closed), False (open) or None (no face found).
                        With None the previous state is kept, so a head that
                        drops out of view while the eyes are closed still
                        counts as closed.
        Returns a list of events (strings defined at the top of this file).
        """
        events = []
        if eyes_closed is None:
            eyes_closed = self.closed_since is not None and self.open_since is None

        if eyes_closed:
            self.open_since = None
            if self.closed_since is None:
                self.closed_since = now
            closed = now - self.closed_since

            if closed >= self.alarm_after and not self.alarm_on:
                self.alarm_on = True
                events.append(ALARM_ON)
                self._forget_old_episodes(now)
                self.episodes.append(now)
                if len(self.episodes) >= self.episodes_for_alert:
                    events.append(EMERGENCY_REPEATED)
                    self.episodes.clear()          # start counting again

            if closed >= self.emergency_after and not self.long_alert_sent:
                self.long_alert_sent = True
                events.append(EMERGENCY_LONG_CLOSURE)
        else:
            if self.closed_since is not None:
                if self.open_since is None:
                    self.open_since = now
                if now - self.open_since >= self.open_grace:
                    if self.alarm_on:
                        events.append(ALARM_OFF)
                    self.closed_since = None
                    self.open_since = None
                    self.alarm_on = False
                    self.long_alert_sent = False
        return events
