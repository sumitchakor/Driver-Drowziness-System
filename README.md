# Driver Drowsiness Detection System – Raspberry Pi 3

**What it does:**
- **Eyes closed for 3 seconds:** the buzzer beeps until the driver opens their eyes.
- **Eyes still closed after 10 seconds:** an **emergency alert with the GPS location** goes to the emergency contact's phone through the cloud.
- **Buzzer goes off 5 times within 10 minutes:** an **emergency alert with the GPS location** is sent the same way.
- **Every 20 seconds:** the location and status are uploaded to a **cloud dashboard** (ThingSpeak).

You can change all of these numbers in `config.ini`.

```
 Pi Camera ──► Raspberry Pi 3 (Python + OpenCV: face → eye landmarks → Eye Aspect Ratio)
 NEO-6M GPS ─►      │                     │
                    ▼                     ▼ Wi-Fi (phone hotspot), HTTPS
              3.3V buzzer        ┌──────── CLOUD ────────┐
                                 │ ThingSpeak: stores the │──► web dashboard (charts)
                                 │ location + status      │
                                 │ Telegram Bot API:      │──► alert + map pin on the
                                 │ emergency message      │    emergency contact's phone
                                 └────────────────────────┘
```

---

## 1. What you need
- **Board:** Raspberry Pi 3 (Model B or B+), with a 5V 2.5A micro-USB power supply.
- **microSD card:** 16 GB or more.
- **Parts:**
  - Pi Camera Module with its ribbon cable
  - NEO-6M GPS module
  - 2-leg 3.3V buzzer
  - jumper wires
- **Internet:** a phone hotspot, for internet in the car.

## 2. Wiring

| Part | Part pin | Raspberry Pi pin |
|---|---|---|
| NEO-6M GPS | VCC | Pin 4 (5V) |
| | GND | Pin 14 (GND) |
| | TX | Pin 10 (GPIO15 / RXD) |
| | RX | Pin 8 (GPIO14 / TXD) |
| Buzzer | + (long leg) | Pin 16 (GPIO23) |
| | − (short leg) | Pin 20 (GND) |
| Pi Camera | ribbon cable | CSI port (between HDMI and audio jack), **blue side facing the USB/Ethernet ports** |

Pins are counted from the top: pin 1 is the corner pin nearest the SD card end. Odd pins are on the inner row and even pins on the outer row.

## 3. Prepare the microSD card (on your laptop)
1. Install **Raspberry Pi Imager** from raspberrypi.com/software.
2. Choose these options:
   - **Device:** Raspberry Pi 3.
   - **OS:** *Raspberry Pi OS (other) → Raspberry Pi OS (32-bit)*. On 32-bit the more accurate dlib model installs in minutes; 64-bit also works, using the OpenCV model.
   - **Storage:** your microSD card.
3. Click **Edit settings** (OS customisation) and set:
   - a username and password
   - **Wi-Fi:** your phone hotspot's name and password
   - **Services:** turn on SSH
4. Write the card.
5. Take the card out and put it back into the laptop. A drive called **bootfs** appears. Copy the whole `driver-drowsiness-pi` folder onto **bootfs**.
6. Put the card in the Raspberry Pi and switch it on. The first start takes a few minutes.

## 4. Install (on the Raspberry Pi, once)
1. Open a terminal on the Pi: use a monitor and keyboard, or connect with `ssh <username>@<hostname>.local` from the laptop.
2. Run:
   ```bash
   cp -r /boot/firmware/driver-drowsiness-pi ~/      # on older systems: /boot/driver-drowsiness-pi
   cd ~/driver-drowsiness-pi
   bash install.sh
   sudo reboot
   ```
   - The install takes about 10–20 minutes and needs internet.
   - At the end it prints the detector that will be used: `dlib` (best), `lbf` (good) or `haar` (basic).

## 5. Test each part
```bash
cd ~/driver-drowsiness-pi
./run.sh --test-buzzer          # 3 beeps, then 3 s of alarm beeping
./run.sh --test-gps             # needs open sky; first fix can take 1–5 minutes
rpicam-hello -t 5000            # camera check (older OS: libcamera-hello -t 5000)
./run.sh --calibrate            # 1 beep: eyes OPEN, 2 beeps: eyes CLOSED, 3 beeps: done
./run.sh --show --no-cloud      # full system with a video window (needs a monitor); q to quit
```
- **If the buzzer is silent:** check the wiring. If it is a passive buzzer, set `buzzer_type = passive` in `config.ini`.
- **Calibration:** run it once with the real driver in the driving seat. It saves that driver's eye threshold in `calibration.json`.

## 6. Cloud alert to a phone – Telegram (free)
1. In Telegram, open **@BotFather**, send `/newbot` and follow the steps. Copy the **token** it gives you.
2. Paste the token in `config.ini` → `telegram_bot_token = ...`
3. On the **emergency contact's phone**, open your new bot, press **Start** and send `hi`.
4. On the Pi run `./run.sh --get-chat-id`. Copy the number it shows into `telegram_chat_id = ...`

To alert several people, make a Telegram group, add the bot and send `hi` in the group. Then use the group's chat id; it starts with `-`.

## 7. Cloud dashboard – ThingSpeak (free)
1. Make a free account at **thingspeak.com**.
2. Go to **Channels → New Channel** and turn on 5 fields:
   1. Latitude
   2. Longitude
   3. Eye ratio
   4. Status (0 = awake, 1 = buzzer, 2 = emergency)
   5. Drowsy episodes
3. Save the channel.
4. On the **API Keys** tab, copy the **Write API Key** into `config.ini` → `thingspeak_write_api_key = ...`
5. To show the dashboard to others, set the channel to **Public** under *Sharing*.

Test both cloud parts:
```bash
./run.sh --test-cloud           # sends a TEST alert to Telegram + one point to ThingSpeak
```

## 8. Start automatically when the car is switched on
```bash
bash enable_autostart.sh        # 2 short beeps = system ready
journalctl -u drowsiness -f     # live output (Ctrl+C to leave it)
```
- **Stop it:** `sudo systemctl stop drowsiness`
- **Turn autostart off:** `bash disable_autostart.sh`
- **After editing `config.ini`:** `sudo systemctl restart drowsiness`

Every event is also saved on the SD card in `logs/events.csv`.

## How the cloud part works
The Raspberry Pi is the **edge device**:
- It processes the video itself, so the buzzer works with **no internet**.
- When it has internet through the phone hotspot, it sends small HTTPS requests to two cloud services.

**ThingSpeak** (MathWorks IoT cloud):
- `GET https://api.thingspeak.com/update?api_key=…&field1=lat&field2=lon…`
- The cloud **stores** every reading and shows **charts** on a web dashboard that anyone can open from anywhere.

**Telegram Bot API:**
- `POST https://api.telegram.org/bot<token>/sendMessage` and `/sendLocation`
- The cloud delivers the alert text, a Google Maps link and a map pin to the emergency contact's phone within seconds.

If the internet is down, the messages wait in a queue and are retried every 10 seconds for up to one hour.

If the GPS has no fix at the moment of the alert, the last known location is sent. A follow-up message with the live location is sent when the fix returns, within 10 minutes.

## Settings (config.ini)

| Setting | Default | Meaning |
|---|---|---|
| `alarm_after_seconds` | 3 | eyes closed this long → buzzer |
| `emergency_after_seconds` | 10 | eyes closed this long → location alert |
| `episodes_for_alert` | 5 | number of buzzer episodes … |
| `episode_window_minutes` | 10 | … within this time → location alert |
| `ear_threshold` | 0.22 | below = eyes closed (replaced by `calibration.json` after calibrating) |
| `log_interval_seconds` | 20 | ThingSpeak upload interval (minimum 16; free plan limit) |

## Files

| File | Purpose |
|---|---|
| `drowsiness.py` | main program, test helpers, calibration |
| `monitor.py` | decision rules (3 s buzzer, 10 s alert, 5 episodes) |
| `detector.py` | face detection and Eye Aspect Ratio |
| `gps_reader.py` | reads the NEO-6M (NMEA sentences) |
| `cloud.py` | ThingSpeak and Telegram |
| `hardware.py` | camera and buzzer |
| `config.ini` | all settings and cloud keys |
| `tests/test_all.py` | 20 tests: `python3 -m unittest discover tests -v` (they run on a laptop too) |

## Troubleshooting

| Problem | Fix |
|---|---|
| `No camera found` | Reseat the ribbon cable (blue side towards USB/Ethernet), then `rpicam-hello --list-cameras` |
| GPS always "no fix" | Go outdoors or near a window and wait 1–5 minutes. Check that TX goes to pin 10 and RX to pin 8, and that `install.sh` ran (serial port on) |
| `face=no` all the time | Improve the lighting and point the camera at the driver's face from 50–80 cm |
| Buzzer goes off while the eyes are open | Run `./run.sh --calibrate` again, or lower `ear_threshold` |
| Telegram `401` / `400` | Wrong token or chat id. Run `--get-chat-id` again after sending `hi` to the bot |
| ThingSpeak `0` response | Wrong Write API key, or more than one update every 15 s |

**Safety note:** this is a student prototype. It is not a certified safety device, and drivers must not rely on it instead of resting.
