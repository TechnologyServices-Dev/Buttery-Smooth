Buttery-Smooth — Design Spec

Windows-style middle-click autoscroll for Linux. First target: Ubuntu (GNOME on Wayland).

Status: draft v0.1 — 2026-12-01

1. Goals
Click the middle mouse button to toggle autoscroll on/off.
While on, the click point is the origin (0,0). Moving the mouse away from it scrolls in the same direction, faster the farther you move.
Works in every app, on Wayland and X11, without patching GNOME.
Every behavior is adjustable in a native-looking settings app.
2. Non-goals
Integrating with GNOME Settings. It has no plugin system, and patching it means maintaining a fork.
Keeping middle-click paste or open-in-new-tab as the default (available as an option, see §5.1).
Detecting games automatically (the user toggles the feature off manually, see §5.6).
3. Components
#	Component	Repo	Required
1	Service: reads the mouse, freezes the cursor and sends smooth scroll events	Buttery-Smooth	Yes
2	Settings app: GTK4/libadwaita GUI	Buttery-Smooth	Yes
3	CLI: buttery-smooth toggle|enable|disable|status	Buttery-Smooth	Yes
4	Marker extension: GNOME Shell extension that only draws the origin marker	separate repo	Optional

The service never depends on the extension. If the extension is missing or broken, only the marker disappears.

 real mouse ──► /dev/input/eventX ──(exclusive grab)──► SERVICE ──► /dev/uinput virtual mouse ──► GNOME/libinput ──► apps
                                                          │
                                   config file ◄──────────┤
                                                          │ D-Bus (session bus)
                                    settings app / CLI ◄──┼──► marker extension (optional)
4. Service
4.1 Language and runtime
Python 3 prototype using python-evdev (reading devices, uinput) and pyudev (hotplug). Can be rewritten in a compiled language later if CPU use or latency demands it.
Runs as a systemd user service, so it lives in the user's session and can use the session D-Bus.
4.2 Device handling
Finds pointer devices (ID_INPUT_MOUSE=1) via udev, both at startup and on hotplug.
Takes exclusive control of each selected mouse (EVIOCGRAB) and creates one uinput virtual mouse that copies the real mouse's buttons and axes.
Idle: every event is forwarded untouched, so the mouse feels unchanged.
Scroll mode: relative motion (REL_X/REL_Y) is not forwarded, which freezes the cursor. Motion goes into the offset instead. The virtual device also advertises and emits REL_WHEEL, REL_WHEEL_HI_RES, REL_HWHEEL and REL_HWHEEL_HI_RES.
Only mouse interfaces are grabbed. Keyboard interfaces on gaming mice are left alone.
4.3 Permissions
A udev rule grants the logged-in user access (TAG+="uaccess") to:
mouse event nodes only (ID_INPUT_MOUSE=="1"), not keyboards;
/dev/uinput.
⚠️ Open item: any process running as that user could then use uinput to inject input. Compare against how input-remapper and keyd handle this, and decide whether to use a small privileged helper instead (§10).
4.4 Scroll mode state machine
Activation mode	Behavior
Click to toggle (default)	Middle press+release turns scroll mode on; the next middle click turns it off.
Hold	Scroll mode lasts only while the middle button is held.
Both (Windows behavior)	On press, scroll mode turns on. On release: if the mouse moved more than the threshold, it turns off (momentary); otherwise it stays on until the next click.

Scroll mode turns off when:

the middle button is clicked again;
any other mouse button is pressed (that click is swallowed);
buttery-smooth disable or toggle is run, or the feature is disabled in settings;
the grabbed device is unplugged.

(No Esc key: the service deliberately reads only mice, never keyboards.)

The middle button is never forwarded to apps while the feature is enabled, unless "Only with Ctrl held" is on (§5.1). In that case a plain middle click passes through. Note that knowing Ctrl's state would require reading the keyboard, so this option needs a design decision (§10).

4.5 Motion → velocity (per axis)

Inputs per axis: offset (accumulated device counts × sensitivity), dead_zone, range, max_speed, exponent, invert, enabled.

d = clamp(offset, -(dead_zone + range), +(dead_zone + range))   # clamp so you never have to move far to slow down
if |d| <= dead_zone:  v = 0
else:
    n = (|d| - dead_zone) / range        # 0..1
    v = sign(d) * max_speed * n^exponent
exponent	Curve
0	Flat: constant max_speed anywhere beyond the dead zone (no acceleration)
1	Linear
> 1	Curved: slow near the origin, ramps up (default)
Units: max_speed is in wheel notches per second (1 notch = 120 hi-res units). Each app decides how far one notch scrolls.
The offset is collected from raw motion while the cursor is frozen, so no screen position is needed.
Axes are calculated independently. Optional axis snap: while one axis clearly dominates, the other is ignored.
4.6 Direction
Default "same direction": mouse down → page scrolls down; mouse right → page scrolls right.
Vertical: REL_Y positive is down, and REL_WHEEL positive is scroll up, so wheel = -v.
Horizontal: REL_X positive is right, and REL_HWHEEL positive is right, so hwheel = +v.
invert_vertical and invert_horizontal flip each axis independently.
⚠️ GNOME's mouse "Natural scrolling" setting also applies to our virtual device and flips the result. The settings app should detect it (org.gnome.desktop.peripherals.mouse natural-scroll) and warn.
4.7 Emission
Fixed-rate loop while scroll mode is on, default 120 Hz (configurable 60–250).
Each tick: acc += v * 120 / rate hi-res units. Emit the integer part as REL_*_HI_RES and keep the fraction.
Emit a legacy REL_WHEEL/REL_HWHEEL each time the accumulated hi-res total crosses ±120, for apps that only read legacy notches.
Known limit: older apps and some apps running through XWayland jump a full notch at a time. Nothing on our side can fix that.
4.8 Config
File: ~/.config/buttery-smooth/config.toml. Written by the settings app and readable by hand.
The service reloads it when the ReloadConfig() D-Bus method is called (and also on SIGHUP).
toml
enabled = true
activation = "toggle"          # toggle | hold | both
pass_through_with_ctrl = false
rate_hz = 120
sensitivity = 1.0
axis_snap = false
link_axes = true
devices = []                   # empty = all mice; otherwise list of device names/IDs

[vertical]
enabled = true
invert = false
dead_zone = 10
range = 300
max_speed = 40.0
exponent = 2.0

[horizontal]
enabled = true
invert = false
dead_zone = 10
range = 300
max_speed = 40.0
exponent = 2.0

Defaults are starting points to tune during the prototype.

5. Settings app

GTK4 + libadwaita (Python/PyGObject), installed with a .desktop file so "Buttery-Smooth" / "Autoscroll" is searchable from Activities.

5.1 General
Enable autoscroll (master switch)
Activation: Click to toggle / Hold / Both
Only with Ctrl held (off by default; for people who want middle-click paste)
Axis snap
5.2 Axes
Link axes switch. When on, one set of controls applies to both axes. When off, there are separate Vertical and Horizontal sections.
Per axis: Enabled, Invert direction, Dead zone, Range, Max speed, Curve exponent (0 = Flat … 3), with presets Flat / Linear / Gentle / Aggressive.
Live curve graph per axis (Gtk.DrawingArea) that redraws as sliders move.
5.3 Devices
List of detected mice with a checkbox for which ones Buttery-Smooth controls.
Sensitivity slider.
5.4 Advanced
Update rate.
Natural scrolling conflict warning (§4.6).
5.5 Test area
A scrollable panel inside the app for trying settings immediately.
5.6 Gaming
A note explaining how to bind buttery-smooth toggle in Settings → Keyboard → Custom Shortcuts.
6. D-Bus interface

Bus: session. Name: io.github.DavPotts.ButterySmooth. Object: /io/github/DavPotts/ButterySmooth.

Member	Type	Purpose
Enabled	property b, read/write	Master switch
Active	property b, read-only	Scroll mode currently on
Toggle()	method	Flip Enabled
ReloadConfig()	method	Re-read config file
ScrollStarted()	signal	Scroll mode turned on (marker appears)
ScrollStopped()	signal	Scroll mode turned off (marker disappears)
Velocity(dd)	signal, phase 2	Current scroll direction/speed (~30 Hz) for a directional marker
7. Marker extension (separate repo)
UUID: buttery-smooth-marker@davpotts.github.io
On ScrollStarted: read the pointer position (global.get_pointer()) and add a non-reactive St.Icon to the top UI layer at that point. Because the cursor is frozen, that is exactly 0,0.
On ScrollStopped: remove it.
No spawned processes and no binaries, so it stays simple for extensions.gnome.org review.
Maintenance: test and bump shell-version in metadata.json for each GNOME release (March/September). Never claim support for future versions.
Phase 2: listen to Velocity and show arrows for the current direction.
8. Packaging (later)
.deb (and possibly a PPA) containing the service, CLI, settings app, systemd user unit and udev rule.
Extension published on extensions.gnome.org.
9. Phases
Service prototype: CLI + config file, no GUI. Tune the feel and defaults.
Settings app.
Marker extension.
Packaging + README.
Later: directional marker; a proposal to libinput/GNOME for autoscroll as a built-in scroll method.
10. Open items
Permission model for uinput (udev uaccess vs a small privileged helper).
"Only with Ctrl held" needs keyboard state. Options: drop it; read only modifier keys; or have the extension report it.
Test smooth scrolling in Firefox, Chromium, GTK4, Qt 6, LibreOffice, and an XWayland app.
Behavior with several mice connected at once.
Target Ubuntu version (affects libadwaita version and extension shell-version).
