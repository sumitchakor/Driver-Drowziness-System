#!/bin/bash
# Stop the program from starting automatically.
sudo systemctl disable --now drowsiness 2>/dev/null || true
echo "Autostart is OFF."
