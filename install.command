#!/bin/sh
# Double-click to install or update wrong-number on macOS. No admin rights needed.
# It runs the same installer as the one-line command in the README.
# If macOS says it cannot be opened: right-click > Open, or System Settings > Privacy & Security > Open Anyway.
curl -LsSf https://raw.githubusercontent.com/onetrickpony1/wrong-number/main/install.sh | sh
printf '\nPress Return to close this window. '
read -r _
