# Buttery-Smooth — Design Spec

Windows-style middle-click autoscroll for Linux.

Status: draft v0.10 — 2026-12-09 (Phase 2: starts at boot as a sandboxed system service)

**Reference platform:** Ubuntu 26.04.1 LTS — GNOME 50 (Wayland-only), Linux kernel 7.0, Python 3.14. The kernel's hi-res wheel events (`REL_*_HI_RES`) have been in the kernel since 5.0, so the service has no special kernel requirements.

---

## 1. Goals

- Click the middle mouse button to toggle autoscroll on/off.
- While on, the click point is the origin (0,0). Moving the mouse away from it scrolls in the same direction, faster the farther you move.
- **Buttery smooth:** the page glides continuously, pixel by pixel, in step with the display. It never moves in steps or notches, from a crawl of about 1 px/s up to fast enough to fly through a long page.
- Works in every app, on Wayland and X11, without patching GNOME.
- Every behavior is adjustable in a native-looking settings app.
- **Secure by default:** no user program ever gets access to `/dev/uinput`.
- **Multi-user:** one system service serves whoever is logged in at the screen, each with their own settings.
- **Set up once by an admin:** one install, and every user benefits, including users created later, with no setup of their own (§8).
- **Light:** close to zero CPU when idle, small memory footprint, no extra runtimes beyond what Ubuntu already ships (§4.11).

## 2. Non-goals

- Integrating with GNOME Settings. It has no plugin system, and patching it means maintaining a fork.
- Keeping middle-click paste or open-in-new-tab as the default (available as an option, see §5.1).
- Detecting games automatically (the user toggles the feature off manually, see §5.6).

## 3. Components

| # | Component | Runs as | Repo | Required |
|---|-----------|---------|------|----------|
| 1 | **Service**: reads the mouse, freezes the cursor, runs the scroll state machine and computes the scroll velocity | system service, dedicated `buttery-smooth` account | `Buttery-Smooth` | Yes |
| 2 | **Settings app**: GTK4/libadwaita GUI | the user | `Buttery-Smooth` | Yes |
| 3 | **CLI**: `buttery-smooth toggle\|enable\|disable\|status\|restart` | the user | `Buttery-Smooth` | Yes |
| 4 | **GNOME Shell extension**: turns the service's velocity into frame-synced, pixel-exact scrolling and draws the origin marker | inside GNOME Shell | `Buttery-Smooth-Scroll-Marker` | Installed by default and turned on for every user automatically (§8); the service still works without it |

Both repos live under the GitHub organization **TechnologyServices-Dev** (`github.com/TechnologyServices-Dev`). All IDs use the project's domain, `technologyservices.dev`, in reverse-DNS form (`dev.technologyservices.ButterySmooth`).

The service never depends on the extension. Without it (not installed, disabled, crashed, or another desktop), the service falls back to scrolling with its virtual mouse's hi-res wheel (§4.7.2). That still works everywhere, but many apps treat wheel events as notches and the page moves in small steps. The marker also disappears.

Why the extension is needed for true smoothness: apps handle **wheel** scrolling in notch-sized steps (their own step size per notch, smoothing animations, rounding), however finely the wheel events are divided. Apps apply **finger** (touchpad) scrolling pixel for pixel. On GNOME Wayland only the compositor can create finger scrolling without pretending to be a touchpad, so the scroll events have to be made inside GNOME Shell.

```
 real mouse ──► /dev/input/eventX ──(exclusive grab)──► SERVICE ──► /dev/uinput virtual mouse ──► GNOME ──► apps
                                                          │  (system service,    (clicks, cursor motion,
                                                          │   own account,        wheel fallback §4.7.2)
                    /var/lib/buttery-smooth/ ◄────────────┤   sandboxed)
                                                          ├── output socket (§4.7.1) ──► GNOME Shell extension
                                                          │                              (finger scroll every frame,
                                                          │                               origin marker) ──► apps
                                                          │ D-Bus (system bus, polkit-checked)
                                    settings app / CLI ◄──┘
```

## 4. Service

### 4.1 Language and runtime
- Python 3 prototype using `python-evdev` (reading devices, uinput) and `pyudev` (hotplug), both from Ubuntu's own packages (`python3-evdev`, `python3-pyudev`), with no pip and no virtualenv. Can be rewritten in Rust later if it misses the resource budget (§4.11); the settings app stays Python either way.
- Runs as a **system service** (`buttery-smooth.service`) under a dedicated system account `buttery-smooth`, **not root**. The account is created by the package via `systemd-sysusers`.
- `Type=notify` with the systemd watchdog (§4.10). It starts at boot (`WantedBy=multi-user.target`), before anyone logs in.
- Logs go to the journal (`journalctl -u buttery-smooth`); under systemd the service leaves timestamps to the journal.

### 4.2 Device handling
- Finds pointer devices (`ID_INPUT_MOUSE=1`) via udev, both at startup and on hotplug. A node is skipped if it also has any of `ID_INPUT_TOUCHPAD`, `ID_INPUT_KEYBOARD`, `ID_INPUT_TABLET`, `ID_INPUT_JOYSTICK` or `ID_INPUT_POINTINGSTICK`, or if it is one of our own virtual devices (name starts with `Buttery-Smooth:`). Consequence: a mouse whose single event node also reports as a keyboard is not supported, because grabbing it would grab keys.
- Takes **exclusive control** of each selected mouse (`EVIOCGRAB`) and creates **one uinput virtual mouse per real mouse** that copies the real mouse's buttons and axes.
  - The virtual device is named `Buttery-Smooth: <real name>` and copies the real mouse's bus type, vendor, product and version IDs, so libinput quirks and hwdb entries still match.
- There is **one scroll mode for the whole system**, shared by every selected mouse (§4.4). Each mouse still has its own virtual device and its own record of which buttons it has forwarded.
- **Idle:** every event is forwarded untouched, so the mouse feels unchanged.
- **Scroll mode:** relative motion (`REL_X/REL_Y`) is *not* forwarded, which freezes the cursor. Motion goes into the offset instead. The virtual device always advertises `REL_WHEEL`, `REL_WHEEL_HI_RES`, `REL_HWHEEL` and `REL_HWHEEL_HI_RES`, so it can forward the real wheel and emit the wheel fallback (§4.7.2).
- Only mouse interfaces are grabbed. Keyboards, including keyboard interfaces on gaming mice, are never opened.
- **No mouse:** the service keeps running and waits for one to be plugged in; it never exits for that.
  - Under systemd, a mouse it may not open yet (udev hasn't applied the rule from §4.3 yet, e.g. early at boot) is skipped with a warning, and picked up from its udev event once the rule has run. Run by hand without `sudo`, the same error stops the service with "run with sudo".

### 4.3 Permissions and sandboxing
- **udev rules** (additive; GNOME's own access to the mouse through logind is unchanged):
  - `/dev/uinput`: owned by group `buttery-smooth`, mode `0660` (with `static_node=uinput`, so this holds before the module is loaded), plus an ACL entry for that group. The ACL entry matters when the node already has an ACL (logind's `uaccess`, which e.g. Steam's udev rules ask for): then the mode only sets the ACL mask, and the owning group may still have no access. User accounts get no access from us.
  - The service never opens its own virtual mice's event nodes (python-evdev's reader on a new uinput device is skipped), so they need no ACL.
  - Mouse event nodes (`ID_INPUT_MOUSE=="1"`): an ACL entry for the `buttery-smooth` account, added with `setfacl`. The same nodes §4.2 skips get none: keyboards, touchpads, tablets, joysticks, pointing sticks and our own virtual mice.
- **systemd hardening** in the unit:
  - `User=buttery-smooth`, `NoNewPrivileges=yes`, empty `CapabilityBoundingSet=`
  - `DeviceAllow=` limited to `/dev/uinput` and input event devices; `DevicePolicy=closed`
  - `ProtectSystem=strict`, `ProtectHome=yes`, `StateDirectory=buttery-smooth`, `RuntimeDirectory=buttery-smooth` (output socket, §4.7.1), `PrivateTmp=yes`
  - `RestrictAddressFamilies=AF_UNIX AF_NETLINK` (netlink for udev hotplug) and `IPAddressDeny=any`
    - **Not** `PrivateNetwork=yes`: udev announces hotplug over netlink in the host's network namespace, so a private namespace would never see a mouse being plugged in. With only `AF_UNIX` and `AF_NETLINK` sockets allowed, the service still can't open a network connection.
  - `SystemCallFilter=@system-service`, `SystemCallArchitectures=native`, `ProtectKernelTunables/Modules/Logs=yes`, `ProtectControlGroups=yes`, `ProtectClock=yes`, `ProtectHostname=yes`, `RestrictNamespaces=yes`, `RestrictRealtime=yes`, `RestrictSUIDSGID=yes`, `LockPersonality=yes`
    - `MemoryDenyWriteExecute=yes` is left off for now: the active-user code (§4.9) loads libsystemd through Python's `ctypes`, which can need writable-and-executable memory in some cases. To try once the service has run under the sandbox for a while (§11).
- Result: even if the service had a bug, it couldn't reach the network, the user's home directory or keyboards, and no user program can use uinput to inject keystrokes.

### 4.4 Scroll mode state machine

| Activation mode | Behavior |
|---|---|
| **Click to toggle** (default) | Middle **press** turns scroll mode on (the origin is the press point and the cursor freezes at once); the next middle press turns it off. |
| Hold | Scroll mode lasts only while the middle button is held. |
| Both (Windows behavior) | On press, scroll mode turns on. On release: if the offset moved farther than `move_threshold` from the origin at any point while held, it turns off (momentary); otherwise it stays on until the next middle press. |

Middle-button **releases** are always swallowed while the feature is enabled.

**One toggle for all mice.** Scroll mode is a single system-wide on/off state, and every selected mouse controls it:
- A middle press on **any** mouse turns it on or off. In toggle mode, starting on one mouse and stopping with another works.
- While it is on, motion from **every** mouse adds to the one offset, and no mouse moves the cursor.
- Hold and Both modes: the release that matters is the middle release on the mouse whose press started scroll mode. Middle releases on other mice are swallowed and ignored.
- The wheel-fallback output (§4.7.2) goes out through the virtual device of the mouse that started scroll mode.

Scroll mode turns off when:
- the middle button is clicked again;
- any other button is pressed on any mouse (that press and its matching release are swallowed);
- the wheel (vertical or horizontal) of any mouse is turned, as on Windows (all wheel events in that event frame are swallowed);
- `buttery-smooth disable` or `toggle` is run, or the feature is disabled in settings;
- the active user changes (§4.9);
- GNOME Shell opens its own UI that takes the pointer (Alt+Tab switcher, Activities overview, a top-bar menu, the lock screen). The extension reports this (`end`, §4.7.1), as Windows ends autoscroll on Alt+Tab. Otherwise that UI would receive the scroll events: the Alt+Tab switcher, for one, moves a step for every ~10 px and spins wildly;
- the mouse that started scroll mode is unplugged or released. Unplugging any other mouse doesn't end it.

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

- Units: `max_speed`, and so `v`, is in **pixels per second**: Wayland scroll-axis units, which is what the extension sends (§4.7.1). Each app scales finger scrolling the way it scales a touchpad (GTK4 scrolled windows, for example, move 2.5 px per unit), so this is close to screen pixels but not exact in every app. The wheel fallback converts with a fixed `PX_PER_NOTCH` (§4.7.2).
- With `exponent > 1` the speed just outside the dead zone is a small fraction of 1 px/s and rises smoothly, so scrolling starts at a crawl with no jump.
- The offset is collected from raw motion while the cursor is frozen, so no screen position is needed.
- The stored offset itself **saturates** at ±(`dead_zone` + `range`), not just the value fed to the formula. Moving far past the clamp therefore costs nothing: moving back by `range` always brings you back to the dead zone.
- The offset resets to 0 each time scroll mode starts.
- Axes are calculated independently. Optional **axis snap**: when |dominant offset| ≥ 2 × |other offset|, the other axis's velocity is 0. The ratio is fixed at 2.0.
- `link_axes = true`: the `[vertical]` table applies to both axes and `[horizontal]` is ignored. `link_axes = false`: each table applies to its own axis.

### 4.6 Direction
- Default "same direction": mouse down → page scrolls down; mouse right → page scrolls right.
- The service computes the velocity **in page terms**: +y = toward the end of the document (down), +x = toward the right. `REL_Y` and `REL_X` are positive down and right, so `vy = v(offset_y)` and `vx = v(offset_x)`.
  - Extension output (§4.7.1): sent as is. Clutter's finger scroll uses the same convention (+dy scrolls down).
  - Wheel fallback (§4.7.2): `REL_WHEEL` positive is scroll up, so `wheel = -vy`; `REL_HWHEEL` positive is right, so `hwheel = +vx`.
- `invert` (per axis) flips that axis's velocity in the service, before output.
- ⚠️ GNOME's mouse "Natural scrolling" setting applies to the wheel fallback only, because our uinput mouse goes through libinput. It does **not** apply to the extension's output: the compositor creates that output itself, outside libinput. In the GNOME 50 test, +dy scrolled down with the default settings (touchpad natural scrolling on); it still has to be confirmed on a desktop with mouse natural scrolling on (§11). So the settings app (running as the user) warns only when `org.gnome.desktop.peripherals.mouse natural-scroll` is on **and** the extension is not active, because then directions differ between the two outputs.

### 4.7 Output

The service has two ways to turn the velocity into scrolling. It uses the extension whenever one is connected for the active user, and the wheel fallback otherwise. The choice is made when scroll mode starts. If the extension disconnects during scroll mode, the service switches to the wheel fallback immediately. A newly connected extension is used from the next start.

#### 4.7.1 Extension output (preferred)

The service only sends **velocity changes**. The extension does the emitting, in step with the display (§7).

- **Output socket:** a Unix stream socket at `/run/buttery-smooth/output.sock` (mode `0666`).
  - It is bound and put into listening state under a temporary name, then renamed into place. The extension finds it with inotify, so it must accept connections the moment it appears. The rename also replaces a stale socket left by a crash.
  - If another service is already answering on the socket, the service refuses to start its output.
  - On every connection the service checks the peer's UID with `SO_PEERCRED`. It sends output only to connections of the **active user** (§4.9), and only to the most recent one if there are several.
  - Other connections stay open but receive nothing, so a background user's extension simply waits and needs no reconnect logic. The service re-checks every connection when the active user changes.
- **Protocol:** UTF-8 lines ending in `\n`.
  - Service → extension: `hello 1` on connect (protocol version 1). Unknown lines are ignored, so the protocol can grow.
  - Extension → service: `output 1` (ready to scroll). Until then the connection doesn't count.
  - Extension → service, afterwards: `end <reason>`. GNOME Shell UI took the pointer, so please end scroll mode (§4.4, §7). The service honours it only from the connection receiving the current scroll mode's output, logs the reason, and replies `stop` as usual. Unknown lines are ignored.
  - Then service → extension:

    | Line | Meaning |
    |---|---|
    | `start` | Scroll mode turned on. The marker appears at the pointer, which is the frozen origin |
    | `v <vx> <vy>` | New velocity in px/s, in page terms (§4.6), after invert, axis snap and disabled axes. Plain decimal numbers |
    | `stop` | Scroll mode turned off. Scrolling stops and the marker disappears |

- **When velocity is sent:** only when it changes, at most `rate_hz` times per second.
  - A change right after the previous message waits on a one-shot timer for the rest of that `1/rate_hz` interval, so the latest value always arrives.
  - Nothing is sent while the mouse is still, so the service has no wakeups in scroll mode while the velocity is constant.
- **Write failure or a full socket buffer:** the connection is dropped, which counts as a disconnect (switch to the wheel fallback). A stuck extension can never block the service.
- **Who may connect:** only the active user on `seat0` (§4.9), checked with `SO_PEERCRED`. When the active user changes, the allowed UID changes with it. At the login screen only GDM's own user is accepted, which has no extension, so the wheel fallback is used.
- Under systemd, `RuntimeDirectory=buttery-smooth` (mode `0755`) creates `/run/buttery-smooth/` and removes it when the service stops.
- **Run by hand** with `sudo` (development): the service creates `/run/buttery-smooth/` itself and removes the socket on exit. It still follows the active user; only if libsystemd can't be loaded does it fall back to the UID in `SUDO_UID`.

#### 4.7.2 Wheel fallback

- Fixed-rate loop **only while scroll mode is on**, default **120 Hz** (configurable 60–500). The timer is stopped the moment scroll mode ends.
- Velocity in px/s is converted to notches/s with a fixed `PX_PER_NOTCH = 50`. That is roughly what common apps scroll per notch; it is a constant tuned during the prototype, not a setting.
  - `PX_PER_NOTCH` only matches the fallback's **speed** to the extension's. It does not change the **step size**.
  - Every event is already as small as the protocol allows: 1 hi-res unit = 1/120 notch at slow speeds. At fast speeds a step is `speed / rate_hz`, so a higher `rate_hz` means more, smaller steps.
  - A smaller `PX_PER_NOTCH` (e.g. 1) only multiplies every speed by 50. Sending many whole notches quickly would be the most notched output possible, because apps scroll a full step for each one.
- Each tick: `acc += notches_per_s * 120 / rate` hi-res units. Emit the integer part as `REL_*_HI_RES` and keep the fraction, so slow speeds stay accurate even at 500 Hz.
- Emit a legacy `REL_WHEEL`/`REL_HWHEEL` each time the accumulated hi-res total crosses ±120, for apps that only read legacy notches. Each axis keeps its own legacy remainder (hi-res units emitted but not yet counted as a notch). The remainder resets when that axis's direction flips, and all accumulators reset when scroll mode starts.
- libinput treats our uinput mouse as a virtual device, so it skips its hi-res wheel debouncing and doesn't accelerate the wheel. Our hi-res events reach GNOME unchanged.
- Known limit, and the reason the extension exists: apps handle wheel events in notch-sized steps, however finely they are divided. Many apps visibly step, and older apps and some apps running through XWayland jump a full notch at a time.

### 4.8 Config storage
- The service cannot read home directories (`ProtectHome=yes`), so settings are stored by the service itself:
  - **System default:** `/etc/buttery-smooth/config.toml` (shipped by the package; used at the login screen and for users with no saved settings).
  - **Per user:** `/var/lib/buttery-smooth/users/<uid>.toml`, created on the user's first change. The service finds the folder through `$STATE_DIRECTORY`, set by `StateDirectory=`.
  - `SIGHUP` re-reads the active user's file, or the system default if they have none, so a file saved since is picked up.
- The settings app and CLI never touch these files directly. They read and write through D-Bus (`GetConfig` / `SetConfig`, §6), and the service validates every value (types, ranges) before saving.
- TOML is read with Python's built-in `tomllib`; writing uses `python3-tomli-w` from Ubuntu's packages.

```toml
enabled = true
activation = "toggle"          # toggle | hold | both
pass_through_with_ctrl = false
rate_hz = 120                  # 60–500: wheel-fallback rate, and max velocity updates/s to the extension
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
max_speed = 15000.0             # px/s
exponent = 3.0

[horizontal]
enabled = true
invert = false
dead_zone = 10
range = 300
max_speed = 15000.0             # px/s
exponent = 3.0
```

Defaults are starting points to tune during the prototype. `max_speed = 15000` px/s equals the Phase 1 wheel default of 300 notches/s (300 × `PX_PER_NOTCH`).

- `dead_zone`, `range` and `move_threshold` are in device counts × `sensitivity`, so they depend on the mouse's DPI.
- A `devices` entry matches a mouse by its exact name, its event node path (`/dev/input/eventN`), or `vvvv:pppp` (USB vendor:product in hex).
- An invalid file is rejected as a whole and the previous config stays in effect.

### 4.9 Multi-user
- The service follows the **active session on `seat0`** using libsystemd's public sd-login API (`sd_seat_get_active`, and `sd_login_monitor` for change notifications), loaded through Python's `ctypes`. It is event-driven: one file descriptor in the main loop that becomes readable only when seats or sessions change.
  - Not logind's D-Bus signals: that would need a D-Bus library, and the only Python dependencies allowed are `python3-evdev` and `python3-pyudev` (§4.1). libsystemd is part of every Ubuntu system.
  - Not by reading `/run/systemd/seats/`: systemd documents those files as private.
- When the active user changes (login, logout, fast user switching), the service ends scroll mode and loads that user's config, or the system default if they have none. It also switches the extension output to that user's connection, if any (§4.7.1).
- At the login screen, GDM's own user is the active one. It has no saved settings, so the system default applies. With nobody active at all (rare), the system default also applies and no extension may connect.
- SSH and other remote sessions are ignored; only the person at the screen matters.

### 4.10 Failure safety
- **Crash or kill (including `kill -9`):** the kernel closes the service's devices, which releases the grab and removes the virtual mouse. GNOME gets the real mouse back immediately, without autoscroll. Nothing is left stuck.
- **Hang (alive but stuck while holding the grab):** guarded by the **systemd watchdog**. `WatchdogSec=3`; the service pings from its **main event loop** (not a side thread), so a stuck loop stops the pings. systemd then kills the service, the grab is released, and `Restart=on-failure` (`RestartSec=1`) brings it back.
- **Restart storm protection:** `StartLimitBurst=5` within `StartLimitIntervalSec=60`; after that systemd stops trying and the mouse simply works without autoscroll.
- **Panic shortcut:** a polkit rule lets the active local user restart `buttery-smooth.service` without a password. The README shows how to bind `buttery-smooth restart` in **Settings → Keyboard → Custom Shortcuts**. The keyboard is never grabbed, so this always works.
- **Failure to start:** nothing is grabbed, so the mouse behaves normally.
- **Extension fails or disconnects:** the service switches to the wheel fallback (§4.7.2) and scrolling continues.
- **Service fails while the extension is scrolling:** the socket closes, and the extension treats that as `stop`: scrolling stops and the marker disappears at once. The extension then waits for the socket to come back. It never keeps scrolling without a live service.

### 4.11 Resource budget

| State | Target |
|---|---|
| Mouse still | **No wakeups** except the watchdog ping (~every 1.5 s) |
| Mouse moving, not scrolling | One read + one write per event batch; **< 1% of one core** with a 1000 Hz gaming mouse |
| Scroll mode, wheel fallback at 500 Hz | **< 2% of one core** |
| Scroll mode, extension output | Service: wakes only when the velocity changes (at most `rate_hz`/s). GNOME Shell: one short callback per display frame while the velocity is non-zero, and none while it is zero |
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
- Output in use: "Smooth (GNOME Shell extension)" or "Wheel fallback". If the extension is installed but off, an "Enable" button turns it on for this user. If it isn't installed, a note says so (the admin installs it, §8).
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
| `ScrollStarted()` | signal | Scroll mode turned on | — |
| `ScrollStopped()` | signal | Scroll mode turned off | — |
| `Output` | property `s`, read-only | `extension` or `wheel`: which output the next scroll mode will use (§4.7) | Anyone |

The velocity stream does not go over D-Bus. It goes over the output socket (§4.7.1), which is lower latency, carries no broadcast, and needs no D-Bus library in the service's hot path.

polkit actions:

| Action | Default for the active local user |
|---|---|
| `dev.technologyservices.ButterySmooth.configure` | `yes` (no prompt) |
| `dev.technologyservices.ButterySmooth.restart` (restart the unit) | `yes` (no prompt) |
| `dev.technologyservices.ButterySmooth.configure-system` | `auth_admin` |

A D-Bus policy file in `/usr/share/dbus-1/system.d/` lets only the `buttery-smooth` account own the name and lets everyone call it and receive its signals; polkit makes the actual decision.

## 7. GNOME Shell extension — repo `Buttery-Smooth-Scroll-Marker`

The repo keeps its name. The extension now also does the smooth scrolling, not just the marker.

- UUID: `buttery-smooth-scroll-marker@technologyservices.dev`

**Connection**
- Connects to the output socket (§4.7.1) with `Gio.SocketClient` and replies `output 1` to `hello 1`.
- While the socket is missing, it watches `/run/buttery-smooth/` (or `/run`, until that exists) with `Gio.FileMonitor` (inotify) and connects when the socket appears. No polling, no timers.
- If the connection drops, it acts as if it had received `stop` (§4.10), then watches again. It also retries once after 1 s: if only the connection was dropped and the service is still running, the socket stays in place and makes no inotify event.

**Smooth scrolling**
- In `enable()` it creates one virtual pointer with `Clutter.get_default_backend().get_default_seat().create_virtual_device(Clutter.InputDeviceType.POINTER_DEVICE)`. In `disable()` it releases it.
- While the velocity is non-zero, a `Clutter.Timeline` attached to `global.stage` runs on the display's frame clock. Its `new-frame` handler:
  - takes `dt` from `GLib.get_monotonic_time()` since the previous frame, capped at 50 ms after a stall;
  - adds `v × dt` to a per-axis remainder;
  - sends the remainder rounded toward zero to a multiple of 1/256 px (the Wayland `wl_fixed` resolution), keeping the rest, with `notify_scroll_continuous(time_us, dx, dy, Clutter.ScrollSource.FINGER, Clutter.ScrollFinishFlags.NONE)`;
  - sends nothing on a frame where both rounded values are 0. That is how very slow speeds (≈1 px/s) still move, in 1/256 px steps, instead of being lost to rounding.
- When the velocity becomes 0, the timeline stops, so there are no wakeups. After **250 ms** with no movement, the extension sends one `notify_scroll_continuous(time, 0, 0, FINGER, HORIZONTAL | VERTICAL)` to end the scroll gesture.
  - Apps start a kinetic "fling" at the end of a finger scroll, based on the speed just before it. After 250 ms without movement that speed is 0, so the page stops dead, as on Windows.
  - If the velocity becomes non-zero again within the 250 ms, the same gesture simply continues.
- `stop` and a disconnect do the same as velocity 0 and also remove the marker.
- Finger scrolling goes to the surface under the pointer. The cursor is frozen at the origin, so that is the window where scroll mode started.
- Verified with a spike on GNOME 50 (headless shell plus a GTK4 probe): GTK received it as touchpad scrolling in pixel units; the amounts matched the requested px/s; steps were even every frame; there was no fling after stop.

**GNOME Shell's own UI**
- Mutter turns finger scrolling into discrete scroll steps (one per ~10 px) for Shell UI. The Alt+Tab switcher moves one item per step, the overview switches workspaces, and so on. So the extension must never scroll Shell UI.
- Every Shell UI that takes the pointer goes through `Clutter.Stage.grab()` (`Main.pushModal` and friends), and there is no signal for it. The extension wraps `Clutter.Stage.prototype.grab` with the supported `InjectionManager` (removed in `disable()`).
  - When a grab starts during scroll mode, the extension stops scrolling at once and sends `end GNOME Shell UI took the pointer (<actor type>)`. If `start` arrives while a grab is already active, it does the same.
  - Until the next `start`, it ignores `v` lines that were already on their way.
- Safety net: the frame handler sends nothing while `global.stage.get_grab_actor()` is set.
- Verified headless: a stage grab mid-scroll produced `end` within a millisecond and 0 px of further scrolling, and so did a scroll mode started during a grab.

**Marker**
- The marker is the Buttery-Smooth icon, from `icons/buttery-smooth-<N>.png` in the extension (N = 16, 32, 64, 128, 256).
  - The same artwork is the app icon in the service repo, `data/icons/hicolor/<N>x<N>/apps/dev.technologyservices.ButterySmooth.png` (§8.4).
- On `start`: read the pointer position (`global.get_pointer()`) and add an `St.Icon` centred on that point. Because the cursor is frozen, that is exactly 0,0.
  - **Size:** 32 device pixels on a 1080-line screen, growing with the monitor's real pixel height, so it looks about the same size on every screen whatever its resolution and scale setting. For example, 64 px on 3840 × 2160 at 100% or at 200%. Formula: `32 × max(1, device height / 1080)`, where device height is the monitor's logical height × its scale, divided by St's theme scale (1 in GNOME's logical layout, the integer scale otherwise). The St icon size is that divided by the monitor scale.
  - It goes in `Main.layoutManager.uiGroup` as the last child, above windows and the top bar. Only GNOME's dialog-dimming layers sit above it, so a dialog dims it too.
  - File: the smallest one with at least that many pixels (32 px file at 1080p, 64 px at 2160p, the 64 px file scaled down at 1440p), so it is sharp on every screen. Verified headless: 32 px at 1920 × 1080 and 64 px at 3840 × 2160, both at 100%.
  - Not reactive, so it is never picked: scroll events and clicks still reach the window underneath. Verified headless: with the marker directly under the pointer, the app received the full scroll amount.
  - While it is shown, `global.compositor.disable_unredirect()` keeps it visible over fullscreen apps (video, games) that would otherwise bypass compositing.
- **The pointer is hidden while the marker shows**, with Mutter's counted `inhibit_cursor_visibility()` / `uninhibit_cursor_visibility()` (from `global.backend.get_cursor_tracker()`). GNOME Shell's magnifier and lock screen hide it the same way, so they never fight over visibility.
  - **Unfocus is inhibited at the same time** (`seat.inhibit_unfocus()` / `uninhibit_unfocus()` on the Clutter seat). Without it, Mutter takes the pointer focus away from the window under a hidden pointer, and our scroll events would reach no app at all. Verified headless: with hiding alone a test app received no scroll events; with both, it received them all.
- On `stop`, a disconnect, Shell UI taking the pointer (`end`), or `disable()`: remove the marker, show the pointer again, and re-enable unredirection. That covers every way scroll mode ends, because each of them reaches the extension as one of these four.
  - Verified headless: the pointer was hidden during scroll mode and visible again after a service `stop`, a Shell grab, a service crash, and the extension being disabled mid-scroll.
- Shown only with extension output. With the wheel fallback (`--wheel`, or the extension connecting after scroll mode started), the service sends the extension nothing, so there is no marker.
- Later: arrows for the current direction, from the `v` lines it already receives.

**General**
- Installed system-wide by the `gnome-shell-extension-buttery-smooth` package, and turned on for each user by the login item (§8.3). It can also be installed from extensions.gnome.org.
- With fast user switching, a background user's extension stays connected but receives nothing (§4.7.1).
- No spawned processes and no binaries, so it stays simple for extensions.gnome.org review.
- Initial `metadata.json`: `"shell-version": ["50"]` (Ubuntu 26.04 LTS).
- Maintenance: Ubuntu 26.04 LTS stays on GNOME 50, so the reference platform needs no changes until the next LTS. To support newer GNOME releases (March/September), test and add each version to `shell-version`. Never claim support for future versions. The Clutter virtual-device and frame-clock APIs used here are internal to GNOME Shell and may change between releases.

## 8. Packaging and installation

**Goal: an admin sets it up once, and every user benefits without any setup of their own.** On a machine, the whole installation is:

```
sudo apt install buttery-smooth
```

No third repo: each repo packages itself, and both packages come from one PPA.

### 8.1 Packages

| Package | Built from | Contains |
|---|---|---|
| `buttery-smooth` | `Buttery-Smooth/debian/` | Service, CLI and settings app (Python); `buttery-smooth.service` (system unit with hardening and watchdog); `sysusers.d` entry for the `buttery-smooth` account and group; udev rules (uinput group, mouse ACLs); D-Bus system policy and polkit files; `/etc/buttery-smooth/config.toml` (system default); `.desktop` file and icon. **`Recommends: gnome-shell-extension-buttery-smooth`**, so apt installs the extension by default |
| `gnome-shell-extension-buttery-smooth` | `Buttery-Smooth-Scroll-Marker/debian/` | The extension, installed **system-wide**; the login item and its helper (§8.3); the Firefox default (§8.6). `Depends:` on `gnome-shell` for the versions listed in `metadata.json`'s `shell-version` |

- Dependencies come only from Ubuntu's own repositories: `python3-evdev`, `python3-pyudev`, `python3-tomli-w`, `python3-gi` and libadwaita.
- The extension can also be published on extensions.gnome.org for people who install it themselves. A copy installed that way, in a user's home folder, takes precedence over the system-wide one; the UUID is the same.
- An admin who wants no extension installs with `--no-install-recommends`, or removes the extension package. Everyone then gets the wheel fallback (§4.7.2).

### 8.2 What happens on install

1. `buttery-smooth`: systemd-sysusers creates the account, udev reloads its rules and re-triggers the mice so the ACLs apply, and the unit is enabled and started. **Autoscroll works at once** for whoever is at the screen, using the wheel fallback until the extension is running.
2. `gnome-shell-extension-buttery-smooth`: the extension and the login item are put in place.
3. **Each user's next login:** the login item turns the extension on for that user (§8.3). From then on scrolling is smooth. This applies to every existing user and to every user created later.
4. Nobody configures anything. Everyone starts with the admin's system default (§4.8) until they change a setting themselves.

- Only catch: users who are logged in during installation must log out and back in once. GNOME Shell on Wayland only discovers a newly installed extension at login.
- **Setup always ends with a message saying so.** Both the extension package's install script (`postinst`) and `install.sh` (§8.5) print it to the terminal as their **final output**, after everything else (including the apt or install progress lines), so it is the last thing the admin sees:

  ```
  Buttery-Smooth is installed. Middle-click autoscroll works now.
  To turn on smooth scrolling, log out and log back in.
  Anyone else who is logged in right now needs to do the same; everyone else gets it automatically at their next login.
  ```

  Package installs and upgrades print it only when the extension is newly installed or its files changed. Removals and reinstalls with no changes print nothing.

  How the package makes it the final line:
  - Under apt, `postinst` runs in the middle of package processing, and apt can print more afterwards (for example "Processing triggers for man-db…"). So when `postinst` sees it is running under apt (apt sets `DPKG_FRONTEND_LOCKED`), it only leaves a flag file, `/run/gnome-shell-extension-buttery-smooth.relogin-notice`. That path is separate from the service's `/run/buttery-smooth/`, which systemd removes when the service stops.
  - The extension package ships an apt hook, `/etc/apt/apt.conf.d/99buttery-smooth`, with `DPkg::Post-Invoke`. It runs after all package processing, prints the message if the flag exists, and removes the flag.
  - Without apt (`dpkg -i`), `postinst` prints the message itself, at the end of its own output.
  - `install.sh` simply prints it as its last step.
- The login screen has no user extensions, so autoscroll there uses the wheel fallback.
- On removal, the service and extension files go away. Each user's enabled-extension list keeps our UUID, which GNOME ignores once the extension is gone, along with the small marker file from §8.3. Both are harmless and are left alone: a package can't safely edit every user's home.

### 8.3 Enabling the extension for every user: the login item

GNOME keeps the enabled-extensions list per user. A package can't write it at install time (no user session), and the system-wide alternatives don't work (§11). So the extension package ships a login item that runs in each user's session:

- `/etc/xdg/autostart/dev.technologyservices.ButterySmooth.EnableExtension.desktop`: `OnlyShowIn=GNOME;` (matches Ubuntu's `ubuntu:GNOME`), `NoDisplay=true`, and runs the helper below. It must **not** set `X-GNOME-Autostart-Phase`: GNOME 50's gnome-session skips items that do. GNOME Shell is already running by then, so it has found the system-wide extension.
- Helper `/usr/libexec/gnome-shell-extension-buttery-smooth/enable-once` (POSIX shell):
  - If `${XDG_STATE_HOME:-~/.local/state}/buttery-smooth/extension-enabled` exists, it exits. It acts **once per user**, so a user who deliberately turns the extension off keeps it off, and still gets the wheel fallback.
  - Otherwise it runs `gnome-extensions enable buttery-smooth-scroll-marker@technologyservices.dev`. On success it writes the marker file. On failure it writes no marker and tries again at the next login. The failure is logged to the journal: for example, the shell didn't know the extension yet, or an admin locked the setting.
  - It changes nothing else in the user's extension settings.
- Managed machines: an admin who locks `org.gnome.shell enabled-extensions` with dconf must include our UUID in the locked list; the login item can't change a locked key. The README says so.
- If a user has switched off all extensions (`disable-user-extensions`), ours stays off too. The settings app shows the output in use (§5.4), and the wheel fallback still works.

### 8.4 Install layout (.deb)

Standard Ubuntu locations; the packages own everything under `/usr`.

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
| App icon | `/usr/share/icons/hicolor/<N>x<N>/apps/dev.technologyservices.ButterySmooth.png` (from `data/icons/` in the repo) |
| System default config | `/etc/buttery-smooth/config.toml` |
| Per-user settings | `/var/lib/buttery-smooth/users/` (created by systemd's `StateDirectory=`) |
| Output socket | `/run/buttery-smooth/output.sock` (created by systemd's `RuntimeDirectory=`) |
| GNOME Shell extension (including its `icons/`) | `/usr/share/gnome-shell/extensions/buttery-smooth-scroll-marker@technologyservices.dev/` |
| Login item | `/etc/xdg/autostart/dev.technologyservices.ButterySmooth.EnableExtension.desktop` |
| Login-item helper | `/usr/libexec/gnome-shell-extension-buttery-smooth/enable-once` |
| apt hook for the final log-out-and-in message | `/etc/apt/apt.conf.d/99buttery-smooth` |
| Firefox default (§8.6) | `/etc/firefox/defaults/pref/buttery-smooth.js` (from `data/firefox/buttery-smooth.js` in the extension repo) |
| Per-user marker (written by the helper) | `~/.local/state/buttery-smooth/extension-enabled` |

### 8.5 Development layout

| What | Where |
|---|---|
| Repos (working copies) | `~/Projects/Buttery-Smooth/` and `~/Projects/Buttery-Smooth-Scroll-Marker/` |
| Service, phase 1 | Run straight from the repo with `sudo` |
| GNOME Shell extension, phase 1 | Symlink the repo to `~/.local/share/gnome-shell/extensions/buttery-smooth-scroll-marker@technologyservices.dev` (log out and back in to reload) |
| Machine setup, phase 2 onward | `sudo ./install.sh` in `Buttery-Smooth` (with `--uninstall` to undo) sets a machine up **the same way the packages will**, from the working copies, so the admin-installs-once flow can be tested before the `.deb` exists. It ends with the log-out-and-in message from §8.2 |

What `install.sh` puts where. It uses the admin locations (`/etc`, `/usr/local`), so it never collides with the packages:

| What | Where |
|---|---|
| Service code and executable | `/usr/local/lib/buttery-smooth/` (a copy) |
| udev rules | `/etc/udev/rules.d/70-buttery-smooth.rules` |
| systemd unit | `/etc/systemd/system/buttery-smooth.service` |
| System account | `/etc/sysusers.d/buttery-smooth.conf` |
| System default config | `/etc/buttery-smooth/config.toml` (kept if it already exists) |
| GNOME Shell extension | `/usr/local/share/gnome-shell/extensions/<uuid>/`: a **copy**, not a symlink, because other users can't read your home folder |
| Login item and helper | `/etc/xdg/autostart/` and `/usr/local/libexec/buttery-smooth/` |
| Firefox default (§8.6) | `/etc/firefox/defaults/pref/buttery-smooth.js`: there is no `/usr/local` equivalent, so `--uninstall` removes it again |
| App icons | `/usr/local/share/icons/hicolor/<size>/apps/` |

- The service executable is `/usr/local/lib/buttery-smooth/buttery-smoothd`, a small launcher for the copied `buttery_smooth` package. The unit comes from `data/systemd/buttery-smooth.service.in` with that path filled in.
- `install.sh` checks for `python3-evdev`, `python3-pyudev` and `setfacl` first, and refuses to run while a copy started by hand (`sudo python3 -m buttery_smooth`) is still running, because that copy holds the mouse and the output socket.
- Running it again after a `git pull` updates everything and restarts the service.
- `--uninstall` keeps the `buttery-smooth` account, `/var/lib/buttery-smooth/` and `/etc/buttery-smooth/config.toml`.

- Remove a phase-1 `~/.local/share/gnome-shell/extensions/` symlink before testing `install.sh`, or your home copy shadows the system-wide one.
- Run `sudo ./install.sh --uninstall` before installing the `.deb`, so the packaged versions take effect.

### 8.6 Firefox: no stretching past page edges

Firefox stretches a page past its top and bottom edges ("elastic overscroll") for touchpad scrolling, and the extension's smooth output is touchpad (finger) scrolling (§4.7.1). Only Firefox knows where a page ends, so neither the service nor the extension can prevent it. Chrome on Linux doesn't stretch.

- The extension package installs a system-wide Firefox default, `/etc/firefox/defaults/pref/buttery-smooth.js`, containing `pref("apz.overscroll.enabled", false);`. Firefox on Linux loads `defaults/pref/*.js` from `/etc/firefox`, and Ubuntu's Firefox snap has read access to `/etc/firefox`.
  - Verified on the reference machine with the Firefox snap 161: after a restart, `about:config` showed the default `false`, and autoscroll stopped dead at the top of a page.
- It is a **default, not a lock**. A user who sets the preference in `about:config` keeps their own value, and anyone can turn the stretch back on there.
- Trade-off: it also turns off the stretch for real touchpad scrolling in Firefox, for every user.
- It ships with the extension package, because the problem only occurs with the extension's output. An admin who skips the extension leaves Firefox unchanged.
- Firefox's enterprise policy file (`/etc/firefox/policies/policies.json`) can't be used for this: its `Preferences` policy doesn't allow `apz.` preferences.
- A Flatpak Firefox can't see the host's `/etc/firefox`, so it is not covered. The README tells those users how to set it in `about:config`.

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
   - Run from the repo: `sudo python3 -m buttery_smooth [--config FILE] [--device NAME|PATH|vvvv:pppp] [--timeout SECONDS] [--dry-run] [--wheel] [--list-devices] [-v]`.
   - Config comes from `--config` (default: `config/default.toml` in the repo) and is reloaded on `SIGHUP`. `--device` overrides the config's `devices` list.
   - `--dry-run` reads and logs events, state changes and computed velocities without grabbing or emitting anything.
   - **Smooth output** is part of Phase 1, because the feel can't be tuned without it: the output socket (§4.7.1) in the service, and the extension's connection, smooth-scrolling and Shell-UI parts (§7) in `Buttery-Smooth-Scroll-Marker`. The wheel fallback stays, and `--wheel` forces it for comparison.
   - The **origin marker** (§7) is also part of Phase 1.
   - D-Bus, polkit, the system account, udev rules, logind and "Only with Ctrl held" come in later phases.
2. **Service hardening**: system account, udev rules, systemd unit with watchdog, D-Bus/polkit, multi-user switching, and `install.sh` (§8.5).
   - Done first, so the service starts on its own: the account, udev rules, the sandboxed unit with watchdog, following the active user with per-user config files, and `install.sh`. D-Bus and polkit follow. `install.sh` sets a machine up the way the packages will, including the system-wide extension and the login item, so the admin-installs-once flow is tested from Phase 2 on.
3. **Settings app**.
4. **Extension completion**: the settings-app status (§5.4), and submission to extensions.gnome.org.
5. **Packaging + README**: the two packages and the PPA (§8.1), the login item and helper (§8.3), and the README, including the locked-dconf note for managed machines.
6. **Later**: directional arrows on the marker; a Rust rewrite of the service if the budget demands it; a proposal to libinput/GNOME for autoscroll as a built-in scroll method.

## 11. Open items

- "Only with Ctrl held" needs keyboard state. Options: drop it; read only modifier keys; or have the extension report it.
- Test smooth scrolling in Firefox, Chromium, GTK4, Qt 6, LibreOffice, and an XWayland app.
- ~~Behavior with several mice connected at once~~ → decided: one system-wide scroll mode that every mouse controls (§4.4); one virtual device per mouse.
- Smooth output, to check on the desktop:
  - the 250 ms end-of-gesture delay (does any app still fling?);
  - sideways scrolling at a page's left or right edge in browsers, which may count as a Back/Forward swipe (Firefox: `widget.disable-swipe-tracker`);
  - the default `max_speed` in px/s;
  - `PX_PER_NOTCH` for the wheel fallback;
  - with mouse natural scrolling on, confirm that the extension's output is not flipped (§4.6);
  - wheel fallback without the extension: Shell UI that takes the pointer (Alt+Tab, overview) also receives the wheel fallback's events, and nothing reports it. A known limit of the fallback.
- Several GNOME sessions of the same user at once (rare): only the most recent connection gets output.
- Try `MemoryDenyWriteExecute=yes` in the unit (§4.3).
- ~~Enabling the extension for every user~~ → decided: the package installs it system-wide and a login item turns it on once per user (§8.3). Rejected:
  - adding it to Ubuntu's session-mode list (`/usr/share/gnome-shell/modes/ubuntu.json`), which belongs to Ubuntu and would be overwritten or replace Ubuntu's list;
  - a dconf default for `enabled-extensions`, ignored for every user whose list was ever changed (on Ubuntu, effectively everyone);
  - locking that key, which would stop users managing their other extensions.
- ~~Firefox stretches past the top and bottom of pages~~ → decided: the extension package installs a system-wide Firefox default that turns elastic overscroll off (§8.6).
- ~~A third repo for the installer~~ → decided: no; each repo builds its own package, served from one PPA (§8.1).
- ~~Notched feel with hi-res wheel output~~ → decided: smooth output as finger scrolling through the GNOME Shell extension, with the wheel as fallback (§3, §4.7).
- ~~Permission model for uinput~~ → decided: dedicated system account and a sandboxed system service; no user access to uinput (§4.3).
- ~~Target Ubuntu version~~ → decided: Ubuntu 26.04.1 LTS / GNOME 50.
- ~~Single-user vs multi-user~~ → decided: multi-user, following the active session (§4.9).
- ~~Password prompts~~ → decided: none for a user's own settings; admin only for the system default.
