#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Sets this machine up the same way the packages will (spec §8.5), from the
# working copies of both repos:
#
#   sudo ./install.sh                 install, or update after a git pull
#   sudo ./install.sh --uninstall     undo (keeps the account, its saved
#                                     settings and /etc/buttery-smooth)
#
# Options:
#   --extension-dir DIR   the Buttery-Smooth-Scroll-Marker working copy
#                         (default: next to this repo)
#
# DESTDIR=/some/dir ./install.sh only copies files under that folder and runs
# no system commands; for checking what goes where.

set -euo pipefail

UUID=buttery-smooth-scroll-marker@technologyservices.dev
APP_ID=dev.technologyservices.ButterySmooth
AUTOSTART_NAME=$APP_ID.EnableExtension.desktop

LIB_DIR=/usr/local/lib/buttery-smooth
EXECUTABLE=$LIB_DIR/buttery-smoothd
LIBEXEC_DIR=/usr/local/libexec/buttery-smooth
EXT_DIR=/usr/local/share/gnome-shell/extensions/$UUID
ICON_DIR=/usr/local/share/icons/hicolor
CONFIG=/etc/buttery-smooth/config.toml
UDEV_RULES=/etc/udev/rules.d/70-buttery-smooth.rules
UNIT=/etc/systemd/system/buttery-smooth.service
SYSUSERS=/etc/sysusers.d/buttery-smooth.conf
AUTOSTART=/etc/xdg/autostart/$AUTOSTART_NAME
FIREFOX_PREF=/etc/firefox/defaults/pref/buttery-smooth.js

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
MARKER_REPO=$(cd "$REPO/.." && pwd)/Buttery-Smooth-Scroll-Marker
DESTDIR=${DESTDIR:-}
ACTION=install

die() { echo "install.sh: $*" >&2; exit 1; }
step() { echo "==> $*"; }
# System commands are skipped when only copying into DESTDIR.
sys() { if [ -z "$DESTDIR" ]; then "$@"; fi; }

while [ $# -gt 0 ]; do
    case $1 in
        --uninstall) ACTION=uninstall ;;
        --extension-dir) [ $# -ge 2 ] || die "--extension-dir needs a folder"
                         MARKER_REPO=$(cd "$2" && pwd); shift ;;
        -h|--help) sed -n '3,17p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) die "unknown option: $1 (try --help)" ;;
    esac
    shift
done

if [ -z "$DESTDIR" ] && [ "$(id -u)" -ne 0 ]; then
    die "run it with sudo"
fi

# The user who ran sudo, for the home-folder checks below.
invoking_home() {
    local user=${SUDO_USER:-}
    [ -n "$user" ] && [ "$user" != root ] || return 1
    getent passwd "$user" | cut -d: -f6
}

put() {   # put MODE SOURCE TARGET
    install -D -m "$1" "$2" "$DESTDIR$3"
}

final_message() {
    cat <<'EOF'

Buttery-Smooth is installed. Middle-click autoscroll works now.
To turn on smooth scrolling, log out and log back in.
Anyone else who is logged in right now needs to do the same; everyone else gets it automatically at their next login.
EOF
}

do_install() {
    step "Checking what is needed"
    command -v python3 >/dev/null || die "python3 is missing"
    python3 -c 'import evdev, pyudev' 2>/dev/null \
        || die "missing Python modules; run: sudo apt install python3-evdev python3-pyudev"
    [ -x /usr/bin/setfacl ] || die "setfacl is missing; run: sudo apt install acl"
    [ -f "$MARKER_REPO/extension.js" ] \
        || die "no extension at $MARKER_REPO (use --extension-dir)"
    if [ -z "$DESTDIR" ] && pgrep -f -- 'python3[^ ]* .*-m buttery_smooth' >/dev/null; then
        die "a copy started by hand is still running; press Ctrl+C in its terminal first"
    fi

    step "Service code -> $LIB_DIR"
    rm -rf "$DESTDIR$LIB_DIR/buttery_smooth"
    for f in "$REPO"/buttery_smooth/*.py; do
        put 644 "$f" "$LIB_DIR/buttery_smooth/$(basename "$f")"
    done
    put 644 "$REPO/config/default.toml" "$LIB_DIR/config/default.toml"
    install -d "$DESTDIR$LIB_DIR"
    cat > "$DESTDIR$EXECUTABLE" <<EOF
#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later
# Buttery-Smooth service, installed by install.sh from the working copy.
import sys
sys.path.insert(0, "$LIB_DIR")
from buttery_smooth.__main__ import main
sys.exit(main())
EOF
    chmod 755 "$DESTDIR$EXECUTABLE"
    # The sandbox makes /usr read-only, so compile now rather than never.
    python3 -m compileall -q "$DESTDIR$LIB_DIR/buttery_smooth" >/dev/null

    if [ -e "$DESTDIR$CONFIG" ]; then
        step "System default config: keeping $CONFIG"
    else
        step "System default config -> $CONFIG"
        put 644 "$REPO/config/default.toml" "$CONFIG"
    fi

    step "System account buttery-smooth"
    put 644 "$REPO/data/sysusers/buttery-smooth.conf" "$SYSUSERS"
    sys systemd-sysusers "$SYSUSERS"

    step "Device permissions -> $UDEV_RULES"
    put 644 "$REPO/data/udev/70-buttery-smooth.rules" "$UDEV_RULES"
    sys udevadm control --reload
    sys udevadm trigger --action=change --subsystem-match=misc --sysname-match=uinput
    sys udevadm trigger --action=change --subsystem-match=input --property-match=ID_INPUT_MOUSE=1
    sys udevadm settle

    step "App icons -> $ICON_DIR"
    (cd "$REPO/data/icons/hicolor" && find . -name "$APP_ID.png") | while read -r f; do
        put 644 "$REPO/data/icons/hicolor/$f" "$ICON_DIR/${f#./}"
    done

    step "GNOME Shell extension -> $EXT_DIR"
    rm -rf "$DESTDIR$EXT_DIR"
    put 644 "$MARKER_REPO/metadata.json" "$EXT_DIR/metadata.json"
    put 644 "$MARKER_REPO/extension.js" "$EXT_DIR/extension.js"
    for f in "$MARKER_REPO"/icons/*.png; do
        put 644 "$f" "$EXT_DIR/icons/$(basename "$f")"
    done

    step "Login item that turns the extension on -> $AUTOSTART"
    put 755 "$MARKER_REPO/data/enable-once" "$LIBEXEC_DIR/enable-once"
    install -d "$DESTDIR$(dirname "$AUTOSTART")"
    sed "s#^Exec=.*#Exec=$LIBEXEC_DIR/enable-once#" \
        "$MARKER_REPO/data/autostart/$AUTOSTART_NAME" > "$DESTDIR$AUTOSTART"
    chmod 644 "$DESTDIR$AUTOSTART"

    step "Firefox default -> $FIREFOX_PREF"
    put 644 "$MARKER_REPO/data/firefox/buttery-smooth.js" "$FIREFOX_PREF"

    step "Service -> $UNIT"
    install -d "$DESTDIR$(dirname "$UNIT")"
    sed "s#@EXECUTABLE@#$EXECUTABLE#" "$REPO/data/systemd/buttery-smooth.service.in" \
        > "$DESTDIR$UNIT"
    chmod 644 "$DESTDIR$UNIT"
    sys systemctl daemon-reload
    sys systemctl enable --quiet buttery-smooth.service
    if [ -z "$DESTDIR" ]; then
        # Type=notify: restart returns once the service has said it is ready.
        # A failed earlier attempt may have hit the start limit; clear it.
        systemctl reset-failed buttery-smooth.service 2>/dev/null || true
        systemctl restart buttery-smooth.service \
            && systemctl is-active --quiet buttery-smooth.service \
            || die "the service did not start; see: journalctl -u buttery-smooth -b"
    fi

    local home
    if home=$(invoking_home) && [ -e "$home/.local/share/gnome-shell/extensions/$UUID" ]; then
        echo
        echo "Note: $home/.local/share/gnome-shell/extensions/$UUID"
        echo "      is used instead of the copy just installed. Remove it with:"
        echo "      rm $home/.local/share/gnome-shell/extensions/$UUID"
    fi

    final_message
}

do_uninstall() {
    step "Stopping the service"
    if [ -z "$DESTDIR" ] && [ -e "$UNIT" ]; then
        systemctl disable --now --quiet buttery-smooth.service || true
    fi
    step "Removing files"
    rm -f "$DESTDIR$UNIT" "$DESTDIR$UDEV_RULES" "$DESTDIR$AUTOSTART" "$DESTDIR$FIREFOX_PREF"
    rm -rf "$DESTDIR$LIB_DIR" "$DESTDIR$LIBEXEC_DIR" "$DESTDIR$EXT_DIR"
    find "$DESTDIR$ICON_DIR" -name "$APP_ID.png" -delete 2>/dev/null || true
    sys systemctl daemon-reload
    sys udevadm control --reload
    sys udevadm trigger --action=change --subsystem-match=misc --sysname-match=uinput
    sys udevadm trigger --action=change --subsystem-match=input --property-match=ID_INPUT_MOUSE=1
    cat <<EOF

Buttery-Smooth is uninstalled. Log out and back in to finish removing smooth scrolling.
Kept: the buttery-smooth account ($SYSUSERS), saved settings in
/var/lib/buttery-smooth, and $CONFIG.
EOF
}

case $ACTION in
    install) do_install ;;
    uninstall) do_uninstall ;;
esac
