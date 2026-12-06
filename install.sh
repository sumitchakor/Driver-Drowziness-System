#!/bin/bash
# ------------------------------------------------------------------
#  Driver Drowsiness System - one-time installation on the Raspberry Pi
#  Run:   cd ~/driver-drowsiness-pi   then   bash install.sh
#  Needs internet (Wi-Fi). Takes about 10-20 minutes on a Raspberry Pi 3.
# ------------------------------------------------------------------
set -e
cd "$(dirname "$0")"
DIR="$(pwd)"
PY="$DIR/venv/bin/python"

echo "=== 1/6  System packages (apt) ==="
sudo apt-get update
sudo apt-get install -y python3-opencv python3-numpy python3-picamera2 python3-serial \
                        python3-requests python3-gpiozero python3-venv wget bzip2
sudo apt-get install -y python3-lgpio || true          # GPIO back-end used by gpiozero on newer OS

echo "=== 2/6  Python environment (uses the system packages above) ==="
python3 -m venv --system-site-packages venv

echo "=== 3/6  Face landmark model ==="
mkdir -p models
# dlib = most accurate. Only a ready-made wheel is used (piwheels, 32-bit Raspberry Pi OS);
# compiling dlib on a Pi 3 takes hours, so it is skipped when no wheel exists.
if "$PY" -m pip install --only-binary=:all: dlib; then
    if [ ! -f models/shape_predictor_68_face_landmarks.dat ]; then
        wget -O models/sp.dat.bz2 http://dlib.net/files/shape_predictor_68_face_landmarks.dat.bz2 \
        || wget -O models/sp.dat.bz2 https://github.com/davisking/dlib-models/raw/master/shape_predictor_68_face_landmarks.dat.bz2 \
        || echo "WARNING: could not download the dlib model; the OpenCV model will be used instead"
        if [ -f models/sp.dat.bz2 ]; then
            bunzip2 -c models/sp.dat.bz2 > models/shape_predictor_68_face_landmarks.dat && rm -f models/sp.dat.bz2
        fi
    fi
else
    echo "No ready-made dlib for this system - using the OpenCV landmark model instead (fine)."
fi

# OpenCV landmark model (LBF) - used when dlib is not available
if ! "$PY" -c "import cv2; cv2.face" 2>/dev/null; then
    echo "Adding the OpenCV 'face' module ..."
    "$PY" -m pip install --no-deps --only-binary=:all: "opencv-contrib-python-headless==4.10.0.84" \
        || echo "WARNING: OpenCV face module not available - the simpler eye detector will be used"
fi
if [ ! -f models/lbfmodel.yaml ]; then
    wget -O models/lbfmodel.yaml https://raw.githubusercontent.com/kurnianggoro/GSOC2017/master/data/lbfmodel.yaml \
        || echo "WARNING: could not download lbfmodel.yaml"
fi

echo "=== 4/6  Serial port for the NEO-6M GPS ==="
sudo raspi-config nonint do_serial_cons 1 || true      # no login console on the serial port
sudo raspi-config nonint do_serial_hw 0 || sudo raspi-config nonint do_serial 2 || true   # serial hardware ON

echo "=== 5/6  Permissions (GPIO, serial, camera) ==="
sudo usermod -aG gpio,dialout,video "$USER" || true
chmod +x run.sh enable_autostart.sh disable_autostart.sh || true

echo "=== 6/6  Check ==="
"$PY" -c "import cv2, numpy, serial, requests; from detector import EyeDetector; \
print('OpenCV', cv2.__version__, '| detector backend:', EyeDetector().backend)"

echo
echo "Installation finished.  Now reboot:   sudo reboot"
echo "After the reboot follow README step 5 (tests)."
