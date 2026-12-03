# Buttery-Smooth — Design Spec

Windows-style middle-click autoscroll for Linux.

Status: draft v0.7 — 2026-12-02

**Reference platform:** Ubuntu 26.04.1 LTS — GNOME 50 (Wayland-only), Linux kernel 7.0, Python 3.14. The kernel's hi-res wheel events (`REL_*_HI_RES`) have been in the kernel since 5.0, so the service has no special kernel requirements.

---

## 1. Goals

- Click the middle mouse button to toggle autoscroll on/off.
- While on, the click point is the origin (0,0). Moving the mouse away from it scrolls in the same direction, faster the farther you move.
- Works in every app, on Wayland and X11, without patching GNOME.
- Every behavior is adjustable in a native-looking settings app.
- **Secure by default:** no user program ever gets access to `/dev/uinput`.
- **Multi-user:** one system service serves whoever is logged in at the screen, each with their own settings.
- **Light:** close to zero CPU when idle, small memory footprint, no extra runtimes beyond what Ubuntu already ships (§4.11).

## 2. Non-goals

- Integrating with GNOME Settings. It has no plugin system, and patching it means maintaining a fork.
- Keeping middle-click paste or open-in-new-tab as the default (available as an option, see §5.1).
- Detecting games automatically (the user toggles the feature off manually, see §5.6).

## 3. Components

| # | Component | Runs as | Repo | Required |
|---|-----------|---------|------|----------|
| 1 | **Service**: reads the mouse, freezes the cursor and sends smooth scroll events | system service, dedicated `buttery-smooth` account | `Buttery-Smooth` | Yes |
| 2 | **Settings app**: GTK4/libadwaita GUI | the user | `Buttery-Smooth` | Yes |
| 3 | **CLI**: `buttery-smooth toggle\|enable\|disable\|status\|restart` | the user | `Buttery-Smooth` | Yes |
| 4 | **Marker extension**: GNOME Shell extension that only draws the origin marker | inside GNOME Shell | `Buttery-Smooth-Scroll-Marker` | Optional |

Both repos live under the GitHub organization **TechnologyServices-Dev** (`github.com/TechnologyServices-Dev`). All IDs use the project's domain, `technologyservices.dev`, in reverse-DNS form (`dev.technologyservices.ButterySmooth`).

The service never depends on the extension. If the extension is missing or broken, only the marker disappears.

```
 real mouse ──► /dev/input/eventX ──(exclusive grab)──► SERVICE ──► /dev/uinput virtual mouse ──► GNOME/libinput ──► apps
                                                          │  (system service, own account, sandboxed)
                    /var/lib/buttery-smooth/ ◄────────────┤
                                                          │ D-Bus (system bus, polkit-checked)
                                    settings app / CLI ◄──┼──► marker extension (optional, listen-only)
```

## 4. Service

### 4.1 Language and runtime
- Python 3 prototype using `python-evdev` (reading devices, uinput) and `pyudev` (hotplug), both from Ubuntu's own packages (`python3-evdev`, `python3-pyudev`), with no pip and no virtualenv. Can be rewritten in Rust later if it misses the resource budget (§4.11); the settings app stays Python either way.
- Runs as a **system service** (`buttery-smooth.service`) under a dedicated system account `buttery-smooth`, **not root**. The account is created by the package via `systemd-sysusers`.
- `Type=notify` with the systemd watchdog (§4.10).

### 4.2 Device handling
- Finds pointer devices (`ID_INPUT_MOUSE=1`) via udev, both at startup and on hotplug. A node is skipped if it also has any of `ID_INPUT_TOUCHPAD`, `ID_INPUT_KEYBOARD`, `ID_INPUT_TABLET`, `ID_INPUT_JOYSTICK` or `ID_INPUT_POINTINGSTICK`, or if it is one of our own virtual devices (name starts with `Buttery-Smooth:`). Consequence: a mouse whose single event node also reports as a keyboard is not supported, because grabbing it would grab keys.
- Takes **exclusive control** of each selected mouse (`EVIOCGRAB`) and creates **one uinput virtual mouse per real mouse** that copies the real mouse's buttons and axes.
  - The virtual device is named `Buttery-Smooth: <real name>` and copies the real mouse's bus type, vendor, product and version IDs, so libinput quirks and hwdb entries still match.
- Each real mouse has its own independent scroll state (see §11, several mice).
- A mouse is grabbed only when none of its buttons is held (checked with `EVIOCGKEY`), so GNOME never sees a press without its release. Until then its events go straight to GNOME and the service retries after each event batch.
- On release (shutdown, deselection, unplug) the real mouse is ungrabbed first, then the virtual mouse is destroyed.
- **Idle:** every event is forwarded untouched, so the mouse feels unchanged.
- **Scroll mode:** relative motion (`REL_X/REL_Y`) is *not* forwarded, which freezes the cursor. Motion goes into the offset instead. The virtual device also advertises and emits `REL_WHEEL`, `REL_WHEEL_HI_RES`, `REL_HWHEEL` and `REL_HWHEEL_HI_RES`.
- Only mouse interfaces are grabbed. Keyboards, including keyboard interfaces on gaming mice, are never opened.

### 4.3 Permissions and sandboxing
- **udev rules** (additive; GNOME's own access to the mouse through logind is unchanged):
  - `/dev/uinput`: owned by group `buttery-smooth`, mode `0660`. User accounts get no access.
  - Mouse event nodes (`ID_INPUT_MOUSE=="1"`): an ACL entry for the `buttery-smooth` account. Keyboards are not included.
- **systemd hardening** in the unit:
  - `User=buttery-smooth`, `NoNewPrivileges=yes`, empty `CapabilityBoundingSet=`
  - `DeviceAllow=` limited to `/dev/uinput` and input event devices; `DevicePolicy=closed`
  - `ProtectSystem=strict`, `ProtectHome=yes`, `StateDirectory=buttery-smooth`, `PrivateTmp=yes`
  - `PrivateNetwork=yes`, `RestrictAddressFamilies=AF_UNIX AF_NETLINK` (netlink for udev hotplug)
  - `SystemCallFilter=@system-service`
- Result: even if the service had a bug, it couldn't reach the network, the user's home directory or keyboards, and no user program can use uinput to inject keystrokes.

### 4.4 Scroll mode state machine

| Activation mode | Behavior |
|---|---|
| **Click to toggle** (default) | Middle **press** turns scroll mode on (the origin is the press point and the cursor freezes at once); the next middle press turns it off. |
| Hold | Scroll mode lasts only while the middle button is held. |
| Both (Windows behavior) | On press, scroll mode turns on. On release: if the offset moved farther than `move_threshold` from the origin at any point while held, it turns off (momentary); otherwise it stays on until the next middle press. |

Middle-button **releases** are always swallowed while the feature is enabled.

Scroll mode turns off when:
- the middle button is clicked again;
- any other mouse button is pressed (that press and its matching release are swallowed);
- the mouse's own wheel (vertical or horizontal) is turned, as on Windows (all wheel events in that event frame are swallowed);
- `buttery-smooth disable` or `toggle` is run, or the feature is disabled in settings;
- the active user changes (§4.9);
- the grabbed device is unplugged.

(No Esc key: the service deliberately reads only mice, never keyboards.)

The middle button is never forwarded to apps while the feature is enabled, unless "Only with Ctrl held" is on (§5.1). In that case a plain middle click passes through. Note that knowing Ctrl's state would require reading the keyboard, so this option needs a design decision (§11).

### 4.5 Motion → velocity (per axis)

Inputs per axis: `offset` (accumulated device counts × `sensitivity`), `dead_zone`, `range`, `max_speed`, `exponent`, `invert`, `enabled`.

```
d = clamp(offset, -(dead_zone + range), +(dead_zone + range))   # clamp so you never have to move far to slow down
if |d| <= dead_zone:  v = 0
else:
    n = (|d| - dead_zone) / range        # 0..1
    v = sign(d) * max_speed * n^exponent
```

| `exponent` | Curve |
|---|---|
| **0** | **Flat**: constant `max_speed` anywhere beyond the dead zone (no acceleration) |
| 1 | Linear |
| > 1 | Curved: slow near the origin, ramps up (default) |

- Units: `max_speed` is in **wheel notches per second** (1 notch = 120 hi-res units). Each app decides how far one notch scrolls.
- The offset is collected from raw motion while the cursor is frozen, so no screen position is needed.
- The stored offset itself **saturates** at ±(`dead_zone` + `range`), not just the value fed to the formula. Moving far past the clamp therefore costs nothing: moving back by `range` always brings you back to the dead zone.
- The offset resets to 0 each time scroll mode starts.
- Axes are calculated independently. Optional **axis snap**: when |dominant offset| ≥ 2 × |other offset|, the other axis's velocity is 0. The ratio is fixed at 2.0.
- `link_axes = true`: the `[vertical]` table applies to both axes and `[horizontal]` is ignored. `link_axes = false`: each table applies to its own axis.

### 4.6 Direction
- Default "same direction": mouse down → page scrolls down; mouse right → page scrolls right.
  - Vertical: `REL_Y` positive is down, and `REL_WHEEL` positive is scroll up, so `wheel = -v`.
  - Horizontal: `REL_X` positive is right, and `REL_HWHEEL` positive is right, so `hwheel = +v`.
- `invert_vertical` and `invert_horizontal` flip each axis independently.
- ⚠️ GNOME's mouse "Natural scrolling" setting also applies to our virtual device and flips the result. The settings app (running as the user) should detect it (`org.gnome.desktop.peripherals.mouse natural-scroll`) and warn.

### 4.7 Emission
- Fixed-rate loop **only while scroll mode is on**, default **120 Hz** (configurable 60–500, for high-refresh monitors). The timer is stopped the moment scroll mode ends.
- Each tick: `acc += v * 120 / rate` hi-res units. Emit the integer part as `REL_*_HI_RES` and keep the fraction, so slow speeds stay accurate even at 500 Hz.
- Emit a legacy `REL_WHEEL`/`REL_HWHEEL` each time the accumulated hi-res total crosses ±120, for apps that only read legacy notches. Each axis keeps its own legacy remainder (hi-res units emitted but not yet counted as a notch). The remainder resets when that axis's direction flips, and all accumulators reset when scroll mode starts.
- Known limit: older apps and some apps running through XWayland jump a full notch at a time. Nothing on our side can fix that.

### 4.8 Config storage
- The service cannot read home directories (`ProtectHome=yes`), so settings are stored by the service itself:
  - **System default:** `/etc/buttery-smooth/config.toml` (shipped by the package; used at the login screen and for users with no saved settings).
  - **Per user:** `/var/lib/buttery-smooth/users/<uid>.toml`, created on the user's first change.
- The settings app and CLI never touch these files directly. They read and write through D-Bus (`GetConfig` / `SetConfig`, §6), and the service validates every value (types, ranges) before saving.
- TOML is read with Python's built-in `tomllib`; writing uses `python3-tomli-w` from Ubuntu's packages.

```toml
enabled = true
activation = "toggle"          # toggle | hold | both
pass_through_with_ctrl = false
rate_hz = 120                  # 60–500
sensitivity = 1.0
move_threshold = 15            # "both" mode: farther than this while held = momentary
axis_snap = false
link_axes = true               # true: [vertical] applies to both axes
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
```

Defaults are starting points to tune during the prototype.

- `dead_zone`, `range` and `move_threshold` are in device counts × `sensitivity`, so they depend on the mouse's DPI.
- A `devices` entry matches a mouse by its exact name, its event node path (`/dev/input/eventN`), or `vvvv:pppp` (USB vendor:product in hex).
- An invalid file is rejected as a whole and the previous config stays in effect.

### 4.9 Multi-user
- The service follows the **active graphical session on `seat0`** using systemd-logind's D-Bus signals (event-driven, no polling).
- When the active user changes (login, logout, fast user switching), the service ends scroll mode and loads that user's config, or the system default if they have none.
- At the login screen (no active user), the system default applies.
- SSH and other remote sessions are ignored; only the person at the screen matters.

### 4.10 Failure safety
- **Crash or kill (including `kill -9`):** the kernel closes the service's devices, which releases the grab and removes the virtual mouse. GNOME gets the real mouse back immediately, without autoscroll. Nothing is left stuck.
- **Hang (alive but stuck while holding the grab):** guarded by the **systemd watchdog**. `WatchdogSec=3`; the service pings from its **main event loop** (not a side thread), so a stuck loop stops the pings. systemd then kills the service, the grab is released, and `Restart=on-failure` (`RestartSec=1`) brings it back.
- **Restart storm protection:** `StartLimitBurst=5` within `StartLimitIntervalSec=60`; after that systemd stops trying and the mouse simply works without autoscroll.
- **Panic shortcut:** a polkit rule lets the active local user restart `buttery-smooth.service` without a password. The README shows how to bind `buttery-smooth restart` in **Settings → Keyboard → Custom Shortcuts**. The keyboard is never grabbed, so this always works.
- **Failure to start:** nothing is grabbed, so the mouse behaves normally.

### 4.11 Resource budget

| State | Target |
|---|---|
| Mouse still | **No wakeups** except the watchdog ping (~every 1.5 s) |
| Mouse moving, not scrolling | One read + one write per event batch; **< 1% of one core** with a 1000 Hz gaming mouse |
| Scroll mode at 500 Hz | **< 2% of one core** |
| Memory | **< 40 MB RSS** for the Python prototype |

- Everything is event-driven (`epoll`); there is no polling loop.
- Measure against these numbers during the prototype. If it misses them, rewrite the service in Rust (expected: a few MB of RAM and a fraction of the CPU).
- `Nice=-5` in the unit keeps the cursor responsive when the system is busy, without needing real-time scheduling.

## 5. Settings app

GTK4 + libadwaita (Python/PyGObject), installed with a `.desktop` file so "Buttery-Smooth" / "Autoscroll" is searchable from Activities. Runs as the normal user and talks to the service over D-Bus. Uses only libraries already on a standard Ubuntu desktop (`python3-gi`, libadwaita).

**No password prompts for changing your own settings.** Only editing the system default (login screen and new users) asks for an admin password.

### 5.1 General
- **Enable autoscroll** (master switch)
- Activation: Click to toggle / Hold / Both
- Only with Ctrl held (off by default; for people who want middle-click paste)
- Axis snap

### 5.2 Axes
- **Link axes** switch. When on, one set of controls applies to both axes. When off, there are separate Vertical and Horizontal sections.
- Per axis: Enabled, **Invert direction**, Dead zone, Range, Max speed, **Curve exponent** (0 = Flat … 3), with presets Flat / Linear / Gentle / Aggressive.
- **Live curve graph** per axis (`Gtk.DrawingArea`) that redraws as sliders move.

### 5.3 Devices
- List of detected mice with a checkbox for which ones Buttery-Smooth controls.
- Sensitivity slider.

### 5.4 Advanced
- Update rate (60–500 Hz).
- Natural scrolling conflict warning (§4.6).
- "Edit system default…" (admin password required).

### 5.5 Test area
- A scrollable panel inside the app for trying settings immediately.

### 5.6 Gaming and recovery
- A note explaining how to bind `buttery-smooth toggle` (and, for recovery, `buttery-smooth restart`) in **Settings → Keyboard → Custom Shortcuts**.

## 6. D-Bus interface

Bus: **system**. Name: `dev.technologyservices.ButterySmooth`. Object: `/dev/technologyservices/ButterySmooth`.

The service identifies each caller by its D-Bus peer credentials (UID) and checks it with polkit.

| Member | Type | Purpose | Who may call |
|---|---|---|---|
| `Enabled` | property `b`, read/write | Master switch for the active user | Active local user |
| `Active` | property `b`, read-only | Scroll mode currently on | Anyone |
| `Toggle()` | method | Flip `Enabled` | Active local user |
| `GetConfig()` → `s` | method | Caller's config (TOML text) | The caller, for their own config |
| `SetConfig(s)` | method | Validate and save the caller's config; applies immediately if they are the active user | The caller, for their own config |
| `GetSystemDefault()` → `s` | method | System default config | Anyone |
| `SetSystemDefault(s)` | method | Save the system default | Admin (polkit `auth_admin`) |
| `ScrollStarted()` | signal | Scroll mode turned on (marker appears) | — |
| `ScrollStopped()` | signal | Scroll mode turned off (marker disappears) | — |
| `Velocity(dd)` | signal, *phase 2* | Current scroll direction/speed (~30 Hz) for a directional marker | — |

polkit actions:

| Action | Default for the active local user |
|---|---|
| `dev.technologyservices.ButterySmooth.configure` | `yes` (no prompt) |
| `dev.technologyservices.ButterySmooth.restart` (restart the unit) | `yes` (no prompt) |
| `dev.technologyservices.ButterySmooth.configure-system` | `auth_admin` |

A D-Bus policy file in `/usr/share/dbus-1/system.d/` lets only the `buttery-smooth` account own the name and lets everyone call it and receive its signals; polkit makes the actual decision.

## 7. Marker extension — repo `Buttery-Smooth-Scroll-Marker`

- UUID: `buttery-smooth-scroll-marker@technologyservices.dev`
- Subscribes to the service's signals on the **system bus** and only listens.
- On `ScrollStarted`: read the pointer position (`global.get_pointer()`) and add a non-reactive `St.Icon` to the top UI layer at that point. Because the cursor is frozen, that is exactly 0,0.
- On `ScrollStopped`: remove it.
- With fast user switching, a background user's GNOME Shell may receive the signals too; anything it draws is never shown, so this is harmless.
- No spawned processes and no binaries, so it stays simple for extensions.gnome.org review.
- Initial `metadata.json`: `"shell-version": ["50"]` (Ubuntu 26.04 LTS).
- Maintenance: Ubuntu 26.04 LTS stays on GNOME 50, so the reference platform needs no changes until the next LTS. To support newer GNOME releases (March/September), test and add each version to `shell-version`. Never claim support for future versions.
- Phase 2: listen to `Velocity` and show arrows for the current direction.

## 8. Packaging (later)

A `.deb` (and possibly a PPA) containing:
- Service, CLI and settings app (Python), with dependencies on `python3-evdev`, `python3-pyudev`, `python3-tomli-w`, `python3-gi` and libadwaita, all from Ubuntu's own repositories.
- `buttery-smooth.service` (system unit with hardening and watchdog)
- `sysusers.d` entry for the `buttery-smooth` account and group
- udev rules (uinput group, mouse ACLs)
- D-Bus system policy file and polkit action/rules files
- `/etc/buttery-smooth/config.toml` (system default)
- `.desktop` file and icon

The extension is published separately on extensions.gnome.org.

### 8.1 Install layout (.deb)

Standard Ubuntu locations; the package owns everything under `/usr`.

| What | Where |
|---|---|
| Python code | `/usr/lib/python3/dist-packages/buttery_smooth/` |
| CLI | `/usr/bin/buttery-smooth` |
| Service executable | `/usr/libexec/buttery-smooth/buttery-smoothd` |
| systemd unit | `/usr/lib/systemd/system/buttery-smooth.service` |
| udev rules | `/usr/lib/udev/rules.d/70-buttery-smooth.rules` |
| System account | `/usr/lib/sysusers.d/buttery-smooth.conf` |
| D-Bus policy | `/usr/share/dbus-1/system.d/dev.technologyservices.ButterySmooth.conf` |
| polkit | `/usr/share/polkit-1/actions/` and `/usr/share/polkit-1/rules.d/` |
| Settings app launcher | `/usr/share/applications/dev.technologyservices.ButterySmooth.desktop` |
| System default config | `/etc/buttery-smooth/config.toml` |
| Per-user settings | `/var/lib/buttery-smooth/users/` (created by systemd's `StateDirectory=`) |

### 8.2 Development layout

| What | Where |
|---|---|
| Repos (working copies) | `~/Projects/Buttery-Smooth/` and `~/Projects/Buttery-Smooth-Scroll-Marker/` |
| Service, phase 1 | Run straight from the repo with `sudo` |
| Hand-installed udev rules, phase 2 | `/etc/udev/rules.d/` (the admin location, so it never collides with the package) |
| Hand-installed systemd unit, phase 2 | `/etc/systemd/system/` |
| Marker extension | Symlink the repo to `~/.local/share/gnome-shell/extensions/buttery-smooth-scroll-marker@technologyservices.dev` (log out and back in to reload) |

Remove the hand-installed files from `/etc` before installing the `.deb`, so the packaged versions take effect.

## 9. Licensing

**GNU General Public License v3.0 or later (`GPL-3.0-or-later`) for both repos.** Free for everyone, forever: anyone may use, study, modify and share it, and anyone who distributes a modified version must release their changes under the same license.

- `LICENSE` file in each repo: the GPL v3.0 text (GitHub's "GNU General Public License v3.0" template).
- Every source file starts with `SPDX-License-Identifier: GPL-3.0-or-later` (using that file type's comment syntax).
- The README states the license.
- Compatibility:
  - GNOME Shell is `GPL-2.0-or-later`, and extensions.gnome.org requires compatible terms; `GPL-3.0-or-later` qualifies.
  - Dependencies are compatible: python-evdev (BSD), pyudev, PyGObject and libadwaita (LGPL).
- Contributions are accepted under the same license (stated in `CONTRIBUTING.md`).

## 10. Phases

1. **Service prototype**: CLI + config, no GUI. Tune the feel and defaults, and measure against the resource budget (§4.11). During development it can run with `sudo` before the account, udev rules and policy files exist.
   - Run from the repo: `sudo python3 -m buttery_smooth [--config FILE] [--device NAME|PATH|vvvv:pppp] [--timeout SECONDS] [--dry-run | --passthrough] [--list-devices] [-v | -vv]`.
   - Logging: state changes by default; `-v` adds offset/velocity lines (~10 per second while scrolling, always on in dry run); `-vv` adds every input event.
   - Config comes from `--config` (default: `config/default.toml` in the repo) and is reloaded on `SIGHUP`. `--device` overrides the config's `devices` list.
   - `--dry-run` reads and logs events, state changes and computed velocities without grabbing or emitting anything.
   - `--passthrough` grabs the mouse and forwards every event untouched (the feature is treated as disabled), to check that the virtual mouse feels identical to the real one.
   - D-Bus, polkit, the system account, udev rules, logind and "Only with Ctrl held" come in later phases.
2. **Service hardening**: system account, udev rules, systemd unit with watchdog, D-Bus/polkit, multi-user switching.
3. **Settings app**.
4. **Marker extension**.
5. **Packaging + README**.
6. **Later**: directional marker; a Rust rewrite of the service if the budget demands it; a proposal to libinput/GNOME for autoscroll as a built-in scroll method.

## 11. Open items

- "Only with Ctrl held" needs keyboard state. Options: drop it; read only modifier keys; or have the extension report it.
- Test smooth scrolling in Firefox, Chromium, GTK4, Qt 6, LibreOffice, and an XWayland app.
- Behavior with several mice connected at once. Phase 1: one virtual device and one independent scroll state per real mouse; revisit when the D-Bus `Active` property (a single value) arrives.
- ~~Permission model for uinput~~ → decided: dedicated system account and a sandboxed system service; no user access to uinput (§4.3).
- ~~Target Ubuntu version~~ → decided: Ubuntu 26.04.1 LTS / GNOME 50.
- ~~Single-user vs multi-user~~ → decided: multi-user, following the active session (§4.9).
- ~~Password prompts~~ → decided: none for a user's own settings; admin only for the system default.
