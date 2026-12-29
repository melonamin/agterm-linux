#!/usr/bin/env python3
"""AT-SPI smoke coverage for the real GTK frontend, always under isolated state and HOME."""

import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import socket as socket_module
import subprocess
import sys
import tempfile
import time
import traceback

import gi

gi.require_version("Atspi", "2.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Atspi, Gtk  # noqa: E402


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(ROOT)
BIN = os.environ.get("AGTERM_TEST_BIN", os.path.join(ROOT, ".build/debug/AgtermLinux"))
CTL = os.environ.get("AGTERM_TEST_CTL", os.path.join(ROOT, ".build/debug/agtermctl-linux"))
RESOURCE_ROOT = os.environ.get("AGTERM_RESOURCE_ROOT", os.path.join(REPO, "agterm/Resources"))
# Stamped into the app-stderr log on every attach; `scripts/test-linux-ui.sh` owns the value and greps
# for it verbatim. The literal below is only the standalone-dev-run fallback — see `app_stderr_sink`.
APP_STDERR_ATTACHED = os.environ.get(
    "AGTERM_UI_APP_STDERR_MARKER", "agterm-ui-smoke: app stderr sink attached"
)

# How long a NEGATIVE assertion ("this did not happen") settles before it is believed. `wait_for` can only
# wait for truth, so these are bare sleeps — sized for a loaded runner, because a negative assertion fails
# OPEN and a short window turns a real regression into a pass.
NEGATIVE_SETTLE_SECONDS = 6


def collect(node, role=None, name=None, out=None):
    """Depth-first collection that tolerates transiently disappearing GTK nodes."""
    if out is None:
        out = []
    try:
        node_name = node.get_name() or ""
        node_role = node.get_role_name()
        role_matches = role is None or node_role == role or (
            role in ("button", "push button") and node_role in ("button", "push button")
        )
        if role_matches and (name is None or node_name == name):
            out.append(node)
        for index in range(node.get_child_count()):
            collect(node.get_child_at_index(index), role, name, out)
    except Exception:
        pass
    return out


def find_app(process_id):
    desktop = Atspi.get_desktop(0)
    matches = []
    for index in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(index)
        if (
            app.get_process_id() == process_id
            and "agterm" in (app.get_name() or "").lower()
            and app.get_child_count() > 0
        ):
            matches.append(app)
    return matches[-1] if matches else None


def file_holds(path, expected):
    """`printf > file` creates the file before it writes, so existing proves nothing about its contents."""
    try:
        with open(path, encoding="utf-8") as source:
            return source.read() == expected
    except FileNotFoundError:
        return False


def wait_for(predicate, message, timeout=12, required=True):
    """Poll `predicate` until it returns something truthy.

    `required=False` returns None on timeout instead of asserting, for a leg whose PRECONDITION the host
    may decline to provide (a compositor ignoring a window resize) — the caller then reports a SKIP.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.1)
    if not required:
        return None
    raise AssertionError(message)


def poll(predicate, timeout, interval=0.2):
    """Bool-returning sibling of `wait_for`: True as soon as `predicate()` is truthy, False on
    timeout. Retry sweeps (the dy-offset legs below) need to OBSERVE a timeout and move on to
    the next probe instead of failing the scenario, which `wait_for`'s raise cannot express."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


# Observed on GTK 4.22/X11 (Manjaro host): the AT-SPI WINDOW extents of the sidebar rows can sit
# a few pixels above the real pixels, so a pointer aimed at the reported center can land on the
# row above. Pointer scenarios therefore sweep small vertical offsets — one absolute sweep that
# probes from scratch (dy=0 first, so exact-extents hosts succeed immediately) and one nudge
# sweep that adjusts a dy `calibrate_row_click` already proved out for the same sidebar rows.
ABSOLUTE_DYS = (0, 8, -8, 16, 24)
NUDGE_DYS = (0, 4, -4, 8)


def named(root, name, role=None):
    matches = collect(root, role=role, name=name)
    return matches[0] if matches else None


def named_prefix(root, prefix):
    """The first accessible under `root` whose name STARTS WITH `prefix`, or None (None `root` included).

    Toast and banner names carry their payload (`command failed: …`, `keymap.conf: 1 error — …`), so they
    can only be found by prefix; tolerating a missing `root` lets a caller compose this with a frame
    lookup inside a `wait_for` predicate.
    """
    if root is None:
        return None
    return next((item for item in collect(root) if (item.get_name() or "").startswith(prefix)), None)


def preferences_windows(root):
    return collect(root, role="dialog", name="Preferences") + collect(
        root, role="panel", name="Preferences"
    )


def preferences_window(root):
    matches = preferences_windows(root)
    return matches[0] if matches else None


def actionable(root, name):
    for item in reversed(collect(root, name=name)):
        try:
            actions = item.get_action_iface()
            if actions and actions.get_n_actions() > 0:
                return item
        except Exception:
            pass
    return None


def activate(node):
    assert node is not None, "cannot activate a missing accessible"
    actions = node.get_action_iface()
    assert actions and actions.get_n_actions() > 0, f"{node.get_name()!r} has no accessible action"
    assert actions.do_action(0), f"accessible action failed for {node.get_name()!r}"


def descendants(node, role=None, name=None):
    result = collect(node, role=role, name=name)
    return [item for item in result if item != node]


def editable_descendant(node):
    for item in descendants(node):
        try:
            if item.get_editable_text_iface():
                return item
        except Exception:
            pass
    return None


def describe_tree(node, depth=0):
    """Print a compact tree on failure so toolkit accessibility changes are diagnosable."""
    try:
        name = node.get_name() or ""
        if name or depth < 2:
            print(f"A11Y {'  ' * depth}{node.get_role_name()}: {name!r}")
        for index in range(node.get_child_count()):
            describe_tree(node.get_child_at_index(index), depth + 1)
    except Exception:
        pass


def press_x11_key(key, process_id, window_title=None):
    if window_title:
        app = wait_for(lambda: find_app(process_id), "agterm app disappeared before key input")
        window = wait_for(
            lambda: named(app, window_title, role="frame"),
            f"agterm window {window_title!r} disappeared before key input",
        )
        focus_accessible_window(window, process_id)
    else:
        focus_window(process_id)
    time.sleep(0.5)
    subprocess.run(
        ["xdotool", "key", "--clearmodifiers", key],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def type_x11_text(value, process_id, window_title=None):
    """Type through the real X11 keyboard path used by the isolated UI suite."""
    if window_title:
        app = wait_for(lambda: find_app(process_id), "agterm app disappeared before text input")
        window = wait_for(
            lambda: named(app, window_title, role="frame"),
            f"agterm window {window_title!r} disappeared before text input",
        )
        focus_accessible_window(window, process_id)
    else:
        focus_window(process_id)
    time.sleep(0.5)
    subprocess.run(
        ["xdotool", "type", "--clearmodifiers", "--delay", "1", "--", value],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


@contextlib.contextmanager
def ctrl_held(process_id, hold="ctrl"):
    """Hold `hold` (Ctrl by default) across several taps, yielding a `tap(key)` that keeps modifiers.

    `press_x11_key` cannot express this at all: `--clearmodifiers` lifts every held modifier around the
    tap, and the Ctrl-Tab switcher commits on the Ctrl RELEASE, so a cleared hold would commit on every
    tap and never cycle. The `keyup` is in `finally` because a failed assertion inside the block would
    otherwise leave Ctrl down for the rest of the run, turning every later keystroke into a chord — and it
    does not `check`, so it cannot mask that assertion; a release that itself failed raises once the body
    completes, since every later scenario would otherwise misfire with no attributable cause.
    Nesting a second hold is how the two-Ctrl commit case is driven.
    """
    focus_window(process_id)
    time.sleep(0.5)

    def xdotool(*args, check=True):
        return subprocess.run(
            ["xdotool", *args],
            check=check,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def tap(key):
        xdotool("key", key)
        time.sleep(0.4)

    xdotool("keydown", hold)
    try:
        yield tap
    finally:
        released = xdotool("keyup", hold, check=False)
        time.sleep(0.4)
    assert released.returncode == 0, f"xdotool could not release {hold}; it is still held"


def press_ctrl_comma(process_id, window_title=None):
    # AT-SPI's device-event controller cannot inject keys on non-Mutter Wayland.
    # Hyprland's compositor dispatcher sends the real shortcut to this test PID;
    # The isolated X11 path uses xdotool against its private Xvfb display.
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        target = f"title:^({window_title})$" if window_title else f"pid:{process_id}"
        subprocess.run(
            [
                "hyprctl", "dispatch", "sendshortcut",
                f"CTRL,comma,{target}",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    press_x11_key("ctrl+comma", process_id, window_title)


def press_ctrl_shift_p(process_id, window_title=None):
    """Open the command palette in the focused isolated window."""
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        target = f"title:^({window_title})$" if window_title else f"pid:{process_id}"
        subprocess.run(
            [
                "hyprctl", "dispatch", "sendshortcut",
                f"CTRL SHIFT,P,{target}",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    press_x11_key("ctrl+shift+p", process_id, window_title)


def press_escape(process_id, window_title=None):
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        target = f"title:^({window_title})$" if window_title else f"pid:{process_id}"
        subprocess.run(
            ["hyprctl", "dispatch", "sendshortcut", f",escape,{target}"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    press_x11_key("Escape", process_id, window_title)


def press_return(process_id, window_title=None):
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        target = f"title:^({window_title})$" if window_title else f"pid:{process_id}"
        subprocess.run(
            ["hyprctl", "dispatch", "sendshortcut", f",return,{target}"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    press_x11_key("Return", process_id, window_title)


def press_right(process_id, window_title=None):
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        target = f"title:^({window_title})$" if window_title else f"pid:{process_id}"
        subprocess.run(
            ["hyprctl", "dispatch", "focuswindow", target],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if shutil.which("dotool"):
            keyboard = subprocess.Popen(
                ["dotool"], stdin=subprocess.PIPE, text=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                time.sleep(0.5)
                keyboard.stdin.write("key right\n")
                keyboard.stdin.flush()
                time.sleep(0.2)
            finally:
                keyboard.stdin.close()
                keyboard.wait(timeout=3)
            return
        subprocess.run(
            ["hyprctl", "dispatch", "sendshortcut", f",right,{target}"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    press_x11_key("Right", process_id, window_title)


def focus_window(process_id):
    """Give the isolated app real keyboard focus before testing its shortcut."""
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        subprocess.run(
            ["hyprctl", "dispatch", "focuswindow", f"pid:{process_id}"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    # A popover already owns X11 focus on behalf of this process. Re-resolving its parent through the
    # accessible frame title is both unnecessary and racy: a shell OSC title can change between AT-SPI's
    # `get_name()` and xdotool's search. Prove ownership from `_NET_WM_PID` instead; a different app or a
    # different agterm process still falls through to the exact accessible-window activation below.
    active_pid = subprocess.run(
        ["xdotool", "getactivewindow", "getwindowpid"],
        check=False,
        capture_output=True,
        text=True,
    )
    if active_pid.returncode == 0 and active_pid.stdout.strip() == str(process_id):
        return
    app = wait_for(lambda: find_app(process_id), "agterm app disappeared before focus")
    windows = collect(app, role="frame")
    assert windows, "agterm has no accessible window to focus"
    focus_accessible_window(windows[-1], process_id)


def reactivate_active_x11_window():
    """Exercise the application's real focus-out/focus-in callback under the private Xvfb WM."""
    active_window = subprocess.run(
        ["xdotool", "getactivewindow"], check=True, capture_output=True, text=True
    ).stdout.strip()
    subprocess.run(["xdotool", "windowminimize", active_window], check=True)
    subprocess.run(["xdotool", "windowmap", active_window], check=True)
    subprocess.run(["xdotool", "windowactivate", "--sync", active_window], check=True)


def focus_accessible_window(window, process_id):
    """Focus one exact window when the isolated process owns more than one."""
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        title = window.get_name() or ""
        subprocess.run(
            ["hyprctl", "dispatch", "focuswindow", f"title:^({title})$"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    title = window.get_name() or ""
    # AT-SPI can expose a newly presented GTK window before X11 marks it visible.
    # Keep targeting this exact title while the window manager finishes mapping it.
    command = [
        "xdotool", "search", "--onlyvisible", "--all", "--pid", str(process_id), "--name", f"^{re.escape(title)}$",
        "windowactivate", "--sync", "%@",
    ]
    assert poll(lambda: subprocess.run(command, check=False, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL).returncode == 0, timeout=3,
                interval=0.1), f"X11 window {title!r} did not become visible for focus"


def mouse_click(node_provider, process_id, window_title=None, button="right", count=1, dy=0,
                modifier=None, x_fraction=0.5):
    """Send a real pointer click to an accessible in one exact GTK window.

    `count=2` sends the clicks inside GTK's double-click interval so a name label's
    double-click (rename) gesture sees a genuine double click. `dy` nudges the click point
    vertically: on some hosts the AT-SPI WINDOW extents and the real pixels disagree by a few
    pixels (observed ~8px on GTK 4.22/X11), which a small-target caller can calibrate away by
    probing offsets until the click's observable effect lands. `modifier` (e.g. "shift") holds
    a modifier key around the click so GTK sees a modified press. `x_fraction` places the click
    horizontally within the target's width (default: center).
    """
    if window_title and not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        app = wait_for(lambda: find_app(process_id), "agterm app disappeared before pointer input")
        window = wait_for(
            lambda: named(app, window_title, role="frame"),
            f"agterm window {window_title!r} disappeared before pointer input",
        )
        focus_accessible_window(window, process_id)
    else:
        focus_window(process_id)
    deadline = time.monotonic() + 8
    bounds = None
    while time.monotonic() < deadline:
        try:
            node = node_provider()
            component = node.get_component_iface() if node else None
            if component:
                bounds = component.get_extents(Atspi.CoordType.SCREEN)
                break
        except Exception:
            pass
        time.sleep(0.1)
    assert bounds, "session row did not expose stable screen bounds"
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        # Wayland intentionally hides global coordinates from AT-SPI (SCREEN reports 0,0), while
        # WINDOW coordinates remain valid. Combine those with Hyprland's own client origin.
        local = component.get_extents(Atspi.CoordType.WINDOW)
        clients = json.loads(subprocess.check_output(["hyprctl", "-j", "clients"], text=True))
        client = next(
            (
                item for item in clients
                if item.get("pid") == process_id
                and (window_title is None or item.get("title") == window_title)
            ),
            None,
        )
        assert client, "Hyprland did not expose the isolated agterm client"
        subprocess.run(
            ["hyprctl", "dispatch", "focuswindow", f"address:{client['address']}"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        x = client["at"][0] + local.x + max(1, int(local.width * x_fraction))
        y = client["at"][1] + local.y + max(1, local.height // 2) + dy
        if shutil.which("dotool"):
            pointer = subprocess.Popen(
                ["dotool"], stdin=subprocess.PIPE, text=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                time.sleep(0.5)  # Let Hyprland register the temporary uinput pointer.
                subprocess.run(
                    ["hyprctl", "dispatch", "movecursor", str(x), str(y)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                time.sleep(0.2)
                if modifier:
                    pointer.stdin.write(f"keydown {modifier}\n")
                    pointer.stdin.flush()
                    time.sleep(0.1)
                for _ in range(count):
                    pointer.stdin.write(f"click {button}\n")
                    pointer.stdin.flush()
                    time.sleep(0.1)
            finally:
                if modifier:
                    # Lift from `finally`, mirroring the X11 path: a write/flush/click failure
                    # after `keydown` must not leave the modifier held and poison later legs.
                    try:
                        pointer.stdin.write(f"keyup {modifier}\n")
                        pointer.stdin.flush()
                    except OSError:
                        pass  # dotool already gone; device teardown drops the key anyway.
                pointer.stdin.close()
                pointer.wait(timeout=3)
            return
        assert modifier is None, "modified clicks need dotool on Wayland"
        number = 3 if button == "right" else 1
        for _ in range(count):
            assert Atspi.generate_mouse_event(x, y, f"b{number}c"), "AT-SPI click failed"
        return
    local = component.get_extents(Atspi.CoordType.WINDOW)
    geometry = subprocess.check_output(
        ["xdotool", "getactivewindow", "getwindowgeometry", "--shell"], text=True
    )
    origin = dict(line.split("=", 1) for line in geometry.splitlines() if "=" in line)
    # GTK BUTTON accessibles use the content-frame origin while
    # `xdotool getwindowgeometry` starts at the outer X11 client-side shadow. The
    # frame's own negative local origin exposes that inset (observed as -16,-16 under
    # Adwaita/Openbox). Rows and labels already report outer-window coordinates, so
    # compensating those would over-shift drag slots and inline-rename targets.
    frame_x = 0
    frame_y = 0
    if node.get_role() == Atspi.Role.PUSH_BUTTON:
        ancestor = node
        try:
            while ancestor and ancestor.get_role_name() != "frame":
                ancestor = ancestor.get_parent()
            if ancestor:
                frame_bounds = ancestor.get_component_iface().get_extents(Atspi.CoordType.WINDOW)
                frame_x, frame_y = frame_bounds.x, frame_bounds.y
        except Exception:
            pass
    x = int(origin["X"]) + local.x - frame_x + max(1, int(local.width * x_fraction))
    y = int(origin["Y"]) + local.y - frame_y + max(1, local.height // 2) + dy
    number = 3 if button == "right" else 1
    time.sleep(0.2)
    click = ["click"]
    if count > 1:
        click += ["--repeat", str(count), "--delay", "50"]
    hold = ["keydown", modifier] if modifier else []
    try:
        subprocess.run(
            # XTest preserves event order. --sync waits for a movement event forever when the
            # pointer is already on the target, which is common when reopening a row menu.
            ["xdotool", *hold, "mousemove", str(x), str(y), *click, str(number)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    finally:
        if modifier:
            # Lift OUTSIDE the chain: a chain that dies between `keydown` and the click (a
            # mousemove stall) would leave the modifier held for the rest of the scenario,
            # distorting every later leg's diagnostics.
            subprocess.run(
                ["xdotool", "keyup", modifier],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )


def right_click(node_provider, process_id, window_title=None, dy=0):
    mouse_click(node_provider, process_id, window_title=window_title, button="right", dy=dy)


def window_bounds(provider, what, timeout=8):
    """WINDOW-coordinate extents of `provider()`'s accessible, waiting out the post-map lag.

    A freshly-(re)built row can be missing or extents-less for a few frames, so poll until the
    component interface answers — shared by `mouse_drag` and `mouse_press_probe_release`."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            node = provider()
            component = node.get_component_iface() if node else None
            if component:
                return component.get_extents(Atspi.CoordType.WINDOW)
        except Exception:
            pass
        time.sleep(0.1)
    raise AssertionError(f"the {what} did not expose stable window bounds")


def mouse_drag(source_provider, target_provider, process_id, window_title=None,
               target_fraction=0.75, dy=0):
    """Drag from one accessible's center to a vertical fraction of another with a real
    press-move-release, in one exact GTK window.

    `target_fraction` picks the drop point inside the target's height: < 0.5 lands in the
    TOP half ("insert before"), > 0.5 in the BOTTOM half ("insert after") under the sidebar's
    y-midpoint drop-slot convention. `dy` carries the same AT-SPI extents-offset calibration
    as `mouse_click` (probe it with a click first). The pointer presses on the source, crosses
    GTK's drag threshold in small synchronized steps so the GtkDragSource sees genuine motion,
    hovers the drop point long enough for the GtkDropTarget to register, then releases.
    """
    if window_title and not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        app = wait_for(lambda: find_app(process_id), "agterm app disappeared before pointer input")
        window = wait_for(
            lambda: named(app, window_title, role="frame"),
            f"agterm window {window_title!r} disappeared before pointer input",
        )
        focus_accessible_window(window, process_id)
    else:
        focus_window(process_id)

    source = window_bounds(source_provider, "drag source")
    target = window_bounds(target_provider, "drag target")
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        clients = json.loads(subprocess.check_output(["hyprctl", "-j", "clients"], text=True))
        client = next(
            (
                item for item in clients
                if item.get("pid") == process_id
                and (window_title is None or item.get("title") == window_title)
            ),
            None,
        )
        assert client, "Hyprland did not expose the isolated agterm client"
        origin_x, origin_y = client["at"]
    else:
        geometry = subprocess.check_output(
            ["xdotool", "getactivewindow", "getwindowgeometry", "--shell"], text=True
        )
        origin = dict(line.split("=", 1) for line in geometry.splitlines() if "=" in line)
        origin_x, origin_y = int(origin["X"]), int(origin["Y"])
    start_x = origin_x + source.x + max(1, source.width // 2)
    start_y = origin_y + source.y + max(1, source.height // 2) + dy
    end_x = origin_x + target.x + max(1, target.width // 2)
    end_y = origin_y + target.y + max(1, round(target.height * target_fraction)) + dy
    steps = 12
    path = [
        (round(start_x + (end_x - start_x) * step / steps),
         round(start_y + (end_y - start_y) * step / steps))
        for step in range(1, steps + 1)
    ]
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        # Best effort only: the automated drag coverage runs under X11/Xvfb; real Wayland
        # compositor pointer injection remains a manual Linux acceptance check.
        assert shutil.which("dotool"), "a Wayland drag needs dotool for the button hold"
        subprocess.run(
            ["hyprctl", "dispatch", "focuswindow", f"address:{client['address']}"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        pointer = subprocess.Popen(
            ["dotool"], stdin=subprocess.PIPE, text=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            time.sleep(0.5)  # Let the compositor register the temporary uinput pointer.

            def move_cursor(point_x, point_y):
                subprocess.run(
                    ["hyprctl", "dispatch", "movecursor", str(point_x), str(point_y)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )

            move_cursor(start_x, start_y)
            time.sleep(0.2)
            pointer.stdin.write("buttondown left\n")
            pointer.stdin.flush()
            try:
                time.sleep(0.2)
                for point_x, point_y in path:
                    move_cursor(point_x, point_y)
                    time.sleep(0.03)
                time.sleep(0.3)
            finally:
                # Always lift the button, even when a move_cursor dispatch fails mid-path — a held
                # virtual button would poison every later scenario on the shared desktop.
                pointer.stdin.write("buttonup left\n")
                pointer.stdin.flush()
                time.sleep(0.2)
        finally:
            pointer.stdin.close()
            pointer.wait(timeout=3)
        return

    def xdo(*arguments):
        subprocess.run(
            ["xdotool", *arguments],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    time.sleep(0.2)
    xdo("mousemove", "--sync", str(start_x), str(start_y))
    time.sleep(0.15)
    xdo("mousedown", "1")
    try:
        time.sleep(0.15)
        for point_x, point_y in path:
            xdo("mousemove", "--sync", str(point_x), str(point_y))
            time.sleep(0.03)
        time.sleep(0.3)  # Let the drop target register the hover before the release.
    finally:
        # Always lift the button, even when a mousemove fails mid-path — a held button 1 would
        # poison every later click on the display (same shape as mouse_press_probe_release).
        xdo("mouseup", "1")
    time.sleep(0.2)


def mouse_press_probe_release(node_provider, process_id, probe, dy=0):
    """Press-and-HOLD button 1 on an accessible's center, run `probe()` mid-hold, then release.

    Returns the probe's value. Exists for the deferred-collapse contract: what the model looks
    like WHILE the button is down is the observable difference between "applied on press" and
    "deferred to release". The hold is motionless, so no drag threshold is crossed.
    """
    focus_window(process_id)
    local = window_bounds(node_provider, "press-hold target")
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        # Best effort only, like mouse_drag: the automated press-hold coverage runs under
        # X11/Xvfb; the Wayland leg of the matrix is verified manually.
        assert shutil.which("dotool"), "a Wayland press-hold needs dotool for the button hold"
        clients = json.loads(subprocess.check_output(["hyprctl", "-j", "clients"], text=True))
        client = next((item for item in clients if item.get("pid") == process_id), None)
        assert client, "Hyprland did not expose the isolated agterm client"
        x = client["at"][0] + local.x + max(1, local.width // 2)
        y = client["at"][1] + local.y + max(1, local.height // 2) + dy
        pointer = subprocess.Popen(
            ["dotool"], stdin=subprocess.PIPE, text=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            time.sleep(0.5)  # Let the compositor register the temporary uinput pointer.
            subprocess.run(
                ["hyprctl", "dispatch", "movecursor", str(x), str(y)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(0.2)
            pointer.stdin.write("buttondown left\n")
            pointer.stdin.flush()
            try:
                return probe()
            finally:
                pointer.stdin.write("buttonup left\n")
                pointer.stdin.flush()
                time.sleep(0.2)
        finally:
            pointer.stdin.close()
            pointer.wait(timeout=3)
    geometry = subprocess.check_output(
        ["xdotool", "getactivewindow", "getwindowgeometry", "--shell"], text=True
    )
    origin = dict(line.split("=", 1) for line in geometry.splitlines() if "=" in line)
    x = int(origin["X"]) + local.x + max(1, local.width // 2)
    y = int(origin["Y"]) + local.y + max(1, local.height // 2) + dy
    time.sleep(0.2)
    subprocess.run(
        ["xdotool", "mousemove", "--sync", str(x), str(y), "mousedown", "1"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        return probe()
    finally:
        subprocess.run(
            ["xdotool", "mouseup", "1"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(0.2)


def sidebar_session_row_label(app, name):
    """The sidebar row label carrying a session name.

    Scoped to the sidebar rows: the header bar shows the ACTIVE session's name in a plain
    label too, so an app-wide label search could hit the title instead.
    """
    row = sidebar_session_row(app, name)
    return named(row, name, role="label") if row else None


def sidebar_session_row(app, name):
    """The sidebar `list item` ROW carrying the named session label.

    The accessible SELECTED state and rounded CSS class are published on the ROW only, so
    selection assertions need the row while pointer aims keep targeting the label.
    """
    for row in collect(app, role="list item"):
        if named(row, name, role="label"):
            return row
    return None


def row_selected(app, name):
    """True when the named session row's accessible state set carries STATE_SELECTED.

    This is the read leg of the sidebar's a11y contract: the list boxes run GTK_SELECTION_NONE
    with passive rows, so GTK's native selection state is off, and `setSidebarSelectionStyle`
    publishes GTK_ACCESSIBLE_STATE_SELECTED alongside the `agterm-selected` CSS class from the
    single selection choke point. A missing row reads as not-selected, so absence assertions
    must pin the row's existence separately.
    """
    row = sidebar_session_row(app, name)
    if row is None:
        return False
    try:
        return row.get_state_set().contains(Atspi.StateType.SELECTED)
    except Exception:
        return False


def row_deselected(app, name):
    """True when the named session row EXISTS and its state set lacks SELECTED.

    The absence leg of the a11y contract: `row_selected` reads a vanished row as not-selected,
    so a negative assertion built on it could vacuously pass after a rebuild dropped the row —
    this pins the row's existence inside the same read.
    """
    row = sidebar_session_row(app, name)
    if row is None:
        return False
    try:
        return not row.get_state_set().contains(Atspi.StateType.SELECTED)
    except Exception:
        return False


def calibrate_row_click(app, process_id, name):
    """Click the named sidebar row and return the dy offset that made it selected.

    Sweeps `ABSOLUTE_DYS` (see the offset-tuple rationale at the constants):
    probing small vertical offsets keeps a scenario meaningful on hosts where the extents
    are exact (dy=0 wins immediately). The success predicate is the row's own accessible
    STATE_SELECTED — the state the selection choke point publishes — so a probe needs no
    control-channel round-trip.
    """
    def selected():
        return row_selected(app, name)

    assert not selected(), (
        f"calibration target {name} is already selected; the sweep could false-pass at dy=0"
    )
    previous = None
    for dy in ABSOLUTE_DYS:
        if previous is not None and selected():
            # The PREVIOUS probe's click landed after its own poll window — credit that offset
            # instead of attributing the late effect to this one.
            return previous
        try:
            mouse_click(lambda: sidebar_session_row_label(app, name), process_id,
                        button="left", dy=dy)
        except AssertionError as error:
            # The sweep's probe clicks are blind: when the published state never appears, every
            # offset keeps "missing" and a stray probe can hit destructive chrome (the workspace
            # header's click-to-collapse sits just above the FIRST row), after which the target
            # row stops resolving and the pointer helper's bounds assert would blame the tree.
            # Surface the calibration verdict instead: the row never became selected.
            raise AssertionError(
                f"clicking the {name} sidebar row did not select it at any probed offset "
                f"before dy={dy}, and the row then stopped resolving ({error})"
            ) from error
        if poll(selected, timeout=3):
            return dy
        previous = dy
    raise AssertionError(f"clicking the {name} sidebar row did not select it at any offset")


def pointer_leg_step(operation, verdict):
    """Run one RETRIED pointer step, converting a pointer-helper AssertionError (a target that
    stopped resolving after a destructive aim miss) into the leg's own verdict — the same
    honesty rule as `calibrate_row_click`'s sweep: the leg must fail as itself, not with the
    helper's tree-blaming "did not expose stable window bounds"."""
    try:
        return operation()
    except AssertionError as error:
        raise AssertionError(f"{verdict} ({error})") from error


def app_stderr_sink():
    """Open the exact log the runner scans for GTK CSS parse errors, or DEVNULL when it named none.

    GTK drops an unparseable CSS declaration SILENTLY — a `Theme parser error` line on the app's stderr
    is the only signal anywhere that a rule in `installAppCSS` was rejected, and a rejected rule presents
    as missing chrome, not as a test failure. A plain file (never the runner's pipe) keeps a leaked child
    from holding the pipeline open.

    The runner hands over BOTH the path (`AGTERM_UI_APP_STDERR`) and the marker
    (`AGTERM_UI_APP_STDERR_MARKER`, stamped on every attach as `APP_STDERR_ATTACHED`) rather than either
    side re-deriving them. That is what keeps the guard from failing OPEN: a filename or marker spelled
    independently on the two sides would drift, turning the runner's `grep` into a permanent pass over an
    empty log with nothing to notice.
    """
    path = os.environ.get("AGTERM_UI_APP_STDERR")
    if not path:
        return subprocess.DEVNULL
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    sink = open(path, "ab", buffering=0)
    sink.write((APP_STDERR_ATTACHED + "\n").encode())
    return sink


def launch(env, arguments=None):
    sink = app_stderr_sink()
    try:
        process = subprocess.Popen(
            [BIN, *(arguments or [])], env=env, stdout=subprocess.DEVNULL, stderr=sink)
    finally:
        if sink is not subprocess.DEVNULL:
            sink.close()
    app = wait_for(lambda: find_app(process.pid), "agterm app not present in the AT-SPI tree")
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        subprocess.run(
            ["hyprctl", "dispatch", "movetoworkspacesilent", f"3,pid:{process.pid}"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return process, app


def stop(process):
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
    wait_for(lambda: find_app(process.pid) is None, "agterm remained in the accessibility tree after exit")


def control_json(env, *arguments, timeout=10):
    output = subprocess.check_output(
        [CTL, *arguments, "--socket", env["AGTERM_CONTROL_SOCKET"]],
        env=env,
        text=True,
        timeout=timeout,
    )
    return json.loads(output)


def raw_control_json(env, request, timeout=10):
    """Send one wire request so protocol-only commands can be exercised without a CLI polling loop."""
    client = socket_module.socket(socket_module.AF_UNIX, socket_module.SOCK_STREAM)
    client.settimeout(timeout)
    try:
        client.connect(env["AGTERM_CONTROL_SOCKET"])
        client.sendall(json.dumps(request).encode("utf-8") + b"\n")
        response = b""
        while b"\n" not in response:
            chunk = client.recv(64 * 1024)
            assert chunk, "control socket closed before returning a response"
            response += chunk
        return json.loads(response.split(b"\n", 1)[0])
    finally:
        client.close()


def window_list(env):
    return control_json(env, "window", "list", "--json")["result"]["windows"]


def select_window(env, window_id):
    control_json(env, "window", "select", window_id, "--json")
    wait_for(
        lambda: next(
            (item for item in window_list(env) if item["id"] == window_id), {}
        ).get("active"),
        f"window {window_id} did not become active",
    )


def window_tree(env, window_id):
    return control_json(env, "tree", "--window", window_id, "--json")["result"]["tree"]


def window_sessions(env, window_id):
    return [session for workspace in window_tree(env, window_id)["workspaces"]
            for session in workspace["sessions"]]


def active_session_name(env, window_id):
    return next((session["name"] for session in window_sessions(env, window_id) if session["active"]), None)


def seed_mru_sessions(env, window_id, prefix):
    """Name the first session `<prefix>-a`, add `-b` and `-c`, and select all three in that order.

    That leaves the MRU `[c, b, a]`, so `a` is two cycle steps away from the selected `c`.
    """
    first_id = window_tree(env, window_id)["workspaces"][0]["sessions"][0]["id"]
    control_json(env, "session", "rename", f"{prefix}-a", "--target", first_id, "--window", window_id, "--json")
    ids = [first_id] + [
        control_json(
            env, "session", "new", "--name", f"{prefix}-{suffix}", "--window", window_id, "--json"
        )["result"]["id"]
        for suffix in "bc"
    ]
    for target in ids:
        control_json(env, "session", "select", "--target", target, "--window", window_id, "--json")
    selected = active_session_name(env, window_id)
    assert selected == f"{prefix}-c", f"the setup left {selected!r} selected"
    return ids


def session_count(tree):
    return sum(len(workspace["sessions"]) for workspace in tree["workspaces"])


def activate_reveal_action(env, identity):
    subprocess.run(
        ["gapplication", "action", env["AGTERM_APP_ID"], "reveal", f"'{identity}'"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )


def switcher_card(app):
    """The Ctrl-Tab overlay card's scroll pane, or None when no card is up.

    The card carries no accessible name of its own (GTK 4.22 does not expose an accessible LABEL as the
    AT-SPI name of a scroll pane — measured, it stays empty), so it is identified by shape: a scrolled
    window of bare labels and nothing else. The sidebar is the only other scroller listing session names,
    and it always holds the rows' list items and its workspace "+" buttons alongside them. A second match
    is a fault, not a candidate to pick from: the abort and teardown legs assert the EMPTY answer, which a
    helper that quietly stopped matching would satisfy for the wrong reason.
    """
    cards = [
        scroller for scroller in collect(app, role="scroll pane")
        if descendants(scroller, role="label")
        and not descendants(scroller, role="list item")
        and not descendants(scroller, role="button")
    ]
    assert len(cards) <= 1, f"{len(cards)} widgets match the switcher card"
    return cards[0] if cards else None


def switcher_dim(app):
    """The window-wide backdrop the Ctrl-Tab card sits in, or None when no cycle is up."""
    dims = collect(app, name="Session switcher")
    assert len(dims) <= 1, f"{len(dims)} widgets match the switcher dim"
    return dims[0] if dims else None


def reports_content_box_origin(app):
    """True on GTK before 4.16, whose AT-SPI origin is a widget's content box while its size is the border box.

    4.14's `gtk_widget_accessible_get_bounds` takes the origin from `gtk_widget_compute_point(widget, parent,
    (0, 0))`; 4.16 moved it to `gtk_widget_compute_bounds`, the same box the size already came from.
    `app` must be the application node: libatspi answers a child only once the application has cached it.
    """
    try:
        major, minor = (int(part) for part in app.get_toolkit_version().split(".")[:2])
    except (AttributeError, TypeError, ValueError):
        return False
    return (major, minor) < (4, 16)


# `SessionSwitcherPlacement.cardPadding` plus `cardBorder`.
SWITCHER_CARD_CHROME = 11


def switcher_placement_error(app, sidebar):
    """Why the card is not where macOS puts it, or None: fitted width, centered over the terminal area, 12% down.

    The width is `InterfaceMetrics.fittedPanelWidth` at the default font, and the horizontal target carries
    `panelOffset`'s clamp, which keeps the card inside the window.
    """
    dim_node, card_node = switcher_dim(app), switcher_card(app)
    dim = window_extents(dim_node) if dim_node else None
    card = window_extents(card_node) if card_node else None
    if not dim or not card:
        return f"the switcher dim ({dim}) or card ({card}) has no extents"
    chrome = SWITCHER_CARD_CHROME if reports_content_box_origin(app) else 0
    card_x, card_y = card.x - chrome, card.y - chrome
    inset = sidebar.x + sidebar.width - dim.x
    width = min(460, max(280, dim.width - inset - 32), dim.width - 32)
    if abs(card.width - width) > 2:
        return f"the card is {card.width}px wide, not the fitted {width}px"
    offset = max(0, min(inset / 2, (dim.width - card.width) / 2))
    center = card_x + card.width / 2
    expected = dim.x + dim.width / 2 + offset
    if abs(center - expected) > 8:
        return f"the card centers at x={center}, not over the terminal area at x={expected}"
    top = card_y - dim.y
    if abs(top - dim.height * 0.12) > 4:
        return f"the card starts {top}px down a {dim.height}px window, not at 12%"
    return None


def switcher_overlay_rows(app):
    """(name, subtitle) per Ctrl-Tab card row, top to bottom, or [] when no card is up."""
    card = switcher_card(app)
    if card is None:
        return []
    # Each row has a title and subtitle. The cloud glyph is an image, so it does not shift this pair.
    labels = [label.get_name() or "" for label in collect(card, role="label")]
    assert len(labels) % 2 == 0, f"a switcher row lacks its subtitle: {labels}"
    return list(zip(labels[0::2], labels[1::2]))


def switcher_overlay_names(app):
    """Session names the Ctrl-Tab overlay card lists, top to bottom, or [] when no card is up."""
    return [name for name, _ in switcher_overlay_rows(app)]


def palette_row_labels(palette):
    """Every palette row's label names, in widget order."""
    # A row is a horizontal box of separate labels: title, then the optional `custom` badge, then the
    # optional right-aligned chord. named() searches the whole subtree and so cannot see order or which
    # row a label belongs to; comparing this list is what pins the arrangement.
    return [
        [label.get_name() or "" for label in collect(row, role="label")]
        for row in collect(palette, role="list item")
    ]


def open_palette(app, process_id, window_title=None):
    """Focus one window, open its command palette, and return (palette frame, search entry).

    `window_title=None` skips the by-title focus step for a single-window scenario, where the title is not
    known up front (it tracks the active session's name) and `focus_window` already picks the right one.
    """
    if window_title:
        window = wait_for(
            lambda: named(app, window_title, role="frame"),
            f"window {window_title!r} is missing",
        )
        focus_accessible_window(window, process_id)
    press_ctrl_shift_p(process_id, window_title=window_title)
    palette = wait_for(
        lambda: named(app, "Command Palette", role="frame"),
        f"command palette did not open in {window_title!r}",
    )
    search = wait_for(
        lambda: editable_descendant(palette),
        "command palette search is missing",
    )
    return palette, search


def run_palette_action(app, process_id, window_title, action_name, badge=None):
    """Filter the palette to one action and run it."""
    palette, search = open_palette(app, process_id, window_title)
    assert search.get_editable_text_iface().set_text_contents(action_name)
    # `badge` is the pill the matching row must also render (None = the row carries none). It is never
    # typed into the search entry, and it is checked ROW-SCOPED — a subtree-wide named() would be
    # satisfied by any other row's badge.
    wait_for(
        lambda: any(
            labels[:1] == [action_name] and (badge is None or badge in labels[1:])
            for labels in palette_row_labels(palette)
        )
        and not named(palette, "About agterm"),
        f"palette action {action_name!r}"
        + (f" with its {badge!r} badge" if badge else "")
        + " did not become the selected result",
    )
    press_return(process_id, window_title="Command Palette")
    wait_for(
        lambda: not named(app, "Command Palette", role="frame"),
        f"command palette did not close after {action_name!r}",
    )


def check_palette_row_layout(app, process_id, window_title):
    """Pin the full three-label row and the de-duplicated catalog row, without running anything."""
    # run_palette_action only ever drives chordless custom commands, so title + badge + chord together —
    # the arrangement this rendering actually introduces — has no other coverage.
    palette, search = open_palette(app, process_id, window_title)
    editable = search.get_editable_text_iface()

    assert editable.set_text_contents("Chorded Demo")
    wait_for(
        lambda: ["Chorded Demo", "custom", "ctrl+shift+e"] in palette_row_labels(palette),
        "a chorded custom row did not render title, custom badge, and chord in that order",
    )

    # "Open Directory…" comes from the shared PaletteCommand catalog only — the Linux-only duplicate
    # append is gone, so exactly one row may carry that title, and it must show its own chord.
    assert editable.set_text_contents("Open Directory")
    rows = wait_for(
        lambda: [labels for labels in palette_row_labels(palette)
                 if labels and labels[0] == "Open Directory…"],
        "the catalog Open Directory… row did not render",
    )
    assert rows == [["Open Directory…", "ctrl+shift+o"]], f"unexpected Open Directory… rows: {rows}"

    press_escape(process_id, window_title="Command Palette")
    wait_for(
        lambda: not named(app, "Command Palette", role="frame"),
        "command palette did not close after the row-layout check",
    )


def check_keymap_reload_fanout(app, process_id, env, first_title, second_title):
    """Pin that an explicit keymap reload reaches EVERY window, and an unreloaded edit reaches none.

    `first_title`/`second_title` are FRAME titles — the SESSION names (`command-origin-a` /
    `command-origin-b`), never the window NAME (`command-window-b`) — because `open_palette` looks its
    window up with `named(app, title, role="frame")`.

    Two separate bugs are covered, both of which used to rebuild a SINGLE controller's caches while every
    other window kept dispatching the previous bindings: the `keymap.reload` control command and the
    palette's own `Reload Keymap` row. Each is asserted in BOTH windows — asserting both is what makes
    the check independent of which controller the reload resolved, so it cannot pass without the fan-out.
    The palette rows themselves come from the cached keymap, so the pre-reload leg doubles as the
    "an edited-but-not-yet-reloaded chord must not be advertised" assertion.

    `keymap.conf` is APPENDED to along the way and RESTORED to the caller's seeded content before
    returning, so nothing downstream runs against keymap state this function wrote.
    """
    # Derived the same way the scenario itself derives its config dir, so `env` alone locates the fixture.
    keymap = os.path.join(env["AGTERM_STATE_DIR"], "config", "keymap.conf")
    with open(keymap, encoding="utf-8") as source:
        seeded = source.read()

    def filtered_rows(title, needle, sentinel, message):
        """Open one window's palette, filter it to `needle`, wait for `sentinel`, and return every row.

        Waiting for a row that MUST be present is what keeps the caller's ABSENCE assertions honest: a
        palette that has not finished filtering renders no rows at all, so a bare "row is missing" check
        would pass vacuously against an empty list.
        """
        palette, search = open_palette(app, process_id, title)
        assert search.get_editable_text_iface().set_text_contents(needle)

        def settled():
            rows = palette_row_labels(palette)
            return rows if sentinel in rows else None

        rows = wait_for(settled, message)
        press_escape(process_id, window_title="Command Palette")
        wait_for(
            lambda: not named(app, "Command Palette", role="frame"),
            f"command palette did not close in {title!r}",
        )
        return rows

    chorded_row = ["Chorded Demo", "custom", "ctrl+shift+e"]
    # Keep the reload probe distinct from the Alternative Demo chord and all built-in shortcuts.
    with open(keymap, "a", encoding="utf-8") as target:
        target.write('command "Late Demo" ctrl+shift+f12 true\n')

    for title in (first_title, second_title):
        rows = filtered_rows(title, "Demo", chorded_row,
                             f"the seeded custom rows did not render in {title}'s palette")
        assert not any(row[:1] == ["Late Demo"] for row in rows), (
            f"an edited-but-unreloaded keymap.conf already shows in {title}'s palette"
        )

    # Bug one: `agtermctl keymap reload` used to rebuild only the controller it resolved.
    control_json(env, "keymap", "reload", "--json")
    for title in (first_title, second_title):
        filtered_rows(title, "Demo", ["Late Demo", "custom", "ctrl+shift+f12"],
                      f"agtermctl keymap reload did not reach {title}'s palette")

    # Bug two: the palette's own `Reload Keymap` row — driven in the FIRST window, asserted in the SECOND.
    # The second command is deliberately chord-less; the chord column is already pinned above, and a
    # second chord would need its own cross-section-validation argument to stay meaningful.
    with open(keymap, "a", encoding="utf-8") as target:
        target.write('command "Palette Demo" true\n')
    run_palette_action(app, process_id, first_title, "Reload Keymap")
    filtered_rows(second_title, "Demo", ["Palette Demo", "custom"],
                  f"the palette's Reload Keymap row did not reach {second_title}'s palette")

    # Restore the fixture the CALLER seeded, so everything after this returns to the keymap state it wrote
    # rather than to whatever this check appended. Every reload above was clean, hence silent, so there is
    # no banner left queued for the next check to trip over.
    with open(keymap, "w", encoding="utf-8") as target:
        target.write(seeded)
    control_json(env, "keymap", "reload", "--json")


def check_keymap_error_banner(app, env, first_title, second_title):
    """Pin that a malformed `keymap.conf` still banners its parse errors on reload.

    A clean reload is SILENT, so no other leg posts a banner. Surfacing parse errors also moved from
    inside `reloadKeymapDiagnostics` (where it was guaranteed) out to each caller, so assert one actually
    reaches the user. `map ctrl+, new_session` is a reserved Linux chord and yields exactly one
    diagnostic; `LinuxKeymapTests` pins that count host-free, so the expected text below is derived rather
    than guessed.

    Like `check_keymap_reload_fanout`, this RESTORES `keymap.conf` before returning — and additionally
    waits its own banner out, so nothing downstream runs against the malformed file or the toast queue.
    """
    keymap = os.path.join(env["AGTERM_STATE_DIR"], "config", "keymap.conf")
    with open(keymap, encoding="utf-8") as source:
        seeded = source.read()

    def banner_in(title):
        return named_prefix(named(app, title, role="frame"), "keymap.conf")

    with open(keymap, "a", encoding="utf-8") as target:
        target.write("map ctrl+, new_session\n")
    control_json(env, "keymap", "reload", "--json")
    # Asserted in EITHER window rather than a specific one: the seam reports once, in whichever controller
    # the command resolved, and pinning that resolution here would test `gController`, not the banner.
    banner = wait_for(
        lambda: banner_in(first_title) or banner_in(second_title),
        "a malformed keymap.conf reloaded without reporting the parse error",
    )
    assert banner.get_name() == "keymap.conf: 1 error — bad line ignored", (
        f"unexpected keymap banner: {banner.get_name()!r}"
    )

    # Restore, then wait the banner out. showToast posts to an AdwToastOverlay that shows one toast at a
    # time and queues the rest at AdwToast's ~5 s default, so a live banner would sit in FRONT of the
    # launch/exit-failure toasts the caller asserts next.
    with open(keymap, "w", encoding="utf-8") as target:
        target.write(seeded)
    control_json(env, "keymap", "reload", "--json")
    wait_for(
        lambda: not banner_in(first_title) and not banner_in(second_title),
        "the keymap.conf error banner never cleared",
    )


def verify_normal_toolbar(env, state, home):
    process, app = launch(env)
    try:
        rows = wait_for(lambda: collect(app, role="list item"), "expected at least one session row")
        wait_for(lambda: named(app, "workspace 1", role="label"), "workspace label is missing")

        subprocess.run(
            [CTL, "session", "new", "--socket", env["AGTERM_CONTROL_SOCKET"]],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        wait_for(
            lambda: len(collect(app, role="list item")) == len(rows) + 1,
            "session.new did not update the accessibility tree",
        )

        # Closing a native window removes its AppController before GTK finishes unmapping it. Exercise
        # the late notify::is-active callback and prove it cannot dereference the retired controller.
        created = control_json(env, "window", "new", "teardown-check", "--json")["result"]["id"]
        control_json(env, "window", "close", created, "--json")
        assert process.poll() is None, "closing a secondary window terminated the application"
        control_json(env, "tree", "--json")

        assert not named(app, "Main Menu"), "toolbar still exposes the removed Main Menu button"

        # An icon-only GtkButton publishes its tooltip as its accessible NAME, and those names are
        # rendered from `BuiltinAction.linuxDefaultChord`. The unit test pins the FORMATTER; only a live
        # lookup pins the WIRING, so swapping two arguments at a construction site cannot pass. The other
        # four names are already looked up by `dashboard-modal`, `session-pickers` and `chrome-focus-*`.
        for tooltip in ("Quick Terminal (Ctrl+`)", "Toggle Split (Ctrl+Shift+D)",
                        "Scratch Terminal (Ctrl+Shift+J)"):
            assert actionable(app, tooltip), f"title-bar button {tooltip!r} is missing or renamed"

        assert not preferences_window(app), "Preferences was open before shortcut verification"
        focus_window(process.pid)
        press_ctrl_comma(process.pid)
        wait_for(
            lambda: preferences_window(app),
            "Ctrl+, did not open Preferences",
        )
        press_ctrl_comma(process.pid)
        wait_for(
            lambda: len(preferences_windows(app)) == 1,
            "Ctrl+, did not preserve the single Preferences dialog",
        )
        print("OK: menu-free toolbar and Ctrl+, Preferences shortcut")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_window_key_dispatch(env):
    """Mapped window actions drive the current GTK window's existing dialogs."""
    config = os.path.join(env["AGTERM_STATE_DIR"], "config")
    os.makedirs(config)
    with open(os.path.join(config, "keymap.conf"), "w", encoding="utf-8") as target:
        target.write(
            "map ctrl+alt+r rename_window\n"
            "map ctrl+alt+x delete_window\n"
        )

    process, app = launch(env)
    try:
        initial_id = next(item["id"] for item in window_list(env) if item["open"])
        control_json(env, "session", "rename", "key-window-session",
                     "--window", initial_id, "--json")
        survivor_id = control_json(
            env, "window", "new", "key-window-survivor", "--json"
        )["result"]["id"]
        select_window(env, initial_id)

        press_x11_key("ctrl+alt+r", process.pid, window_title="key-window-session")
        window = wait_for(
            lambda: named(app, "key-window-session", role="frame"),
            "key dispatch window disappeared",
        )
        wait_for(
            lambda: named(window, "Rename Window"),
            "mapped rename_window did not open the rename dialog",
        )
        rename_entry = wait_for(
            lambda: editable_descendant(window),
            "window rename dialog has no editable entry",
        )
        assert rename_entry.get_editable_text_iface().set_text_contents("key-window-renamed")
        rename_action = wait_for(
            lambda: named(window, "Rename", role="button"),
            "window rename dialog has no Rename action",
        )
        # This scenario pins mapped key dispatch and its existing-dialog callbacks. Activate
        # the modal action directly: alert-local pointer coordinates are compositor-specific
        # and are covered by the dedicated pointer/focus scenarios instead.
        activate(rename_action)
        wait_for(
            lambda: next(
                (item for item in window_list(env) if item["id"] == initial_id), {}
            ).get("name") == "key-window-renamed",
            "mapped rename_window did not rename its window",
        )

        press_x11_key("ctrl+alt+x", process.pid, window_title="key-window-session")
        wait_for(
            lambda: named(window, "Delete Window?"),
            "mapped delete_window did not open the delete confirmation",
        )
        delete_action = wait_for(
            lambda: named(window, "Delete", role="button"),
            "window delete dialog has no Delete action",
        )
        activate(delete_action)
        wait_for(
            lambda: all(item["id"] != initial_id for item in window_list(env)),
            "mapped delete_window did not delete its window",
        )
        assert any(item["id"] == survivor_id for item in window_list(env))
        assert process.poll() is None, "mapped delete_window terminated the application"
        print("OK: mapped rename_window and delete_window drive current-window dialogs")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_upstream_control_parity(env):
    """Round-trip the upstream v0.16 control additions through the real Linux socket and GTK host."""
    process, app = launch(env)
    try:
        window_id = next(item["id"] for item in window_list(env) if item["open"])
        initial_tree = window_tree(env, window_id)
        initial_workspace = initial_tree["workspaces"][0]["id"]
        initial_session = initial_tree["workspaces"][0]["sessions"][0]["id"]

        # v0.22 Linux control adapters: prove the shared pane/HUD model reaches a realized GTK host and
        # returns through the real socket. The HUD's short settle also proves its helper received the body
        # file environment; without it the helper exits immediately and the tree drops `hud`.
        control_json(
            env, "session", "split", "on", "--target", initial_session,
            "--window", window_id, "--json",
        )

        def parity_session():
            return next(
                session for workspace in window_tree(env, window_id)["workspaces"]
                for session in workspace["sessions"] if session["id"] == initial_session
            )

        assert parity_session().get("hasSplit"), "tree did not report the realized split"
        horizontal = raw_control_json(env, {
            "cmd": "session.split", "target": initial_session,
            "args": {"mode": "on", "axis": "horizontal", "window": window_id},
        })
        assert horizontal["ok"], f"horizontal split transpose failed: {horizontal}"
        wait_for(lambda: parity_session().get("splitAxis") == "horizontal",
                 "tree did not report the horizontal split axis")
        vertical = raw_control_json(env, {
            "cmd": "session.split", "target": initial_session,
            "args": {"mode": "on", "axis": "vertical", "window": window_id},
        })
        assert vertical["ok"], f"vertical split transpose failed: {vertical}"
        wait_for(lambda: parity_session().get("splitAxis") == "vertical",
                 "tree did not report the vertical split axis")

        split_surface = f"surface:{initial_session}:right"
        cursor = raw_control_json(env, {
            "cmd": "surface.cursor", "target": split_surface,
            "args": {"window": window_id},
        })
        assert cursor["ok"] and cursor["result"].get("id") == split_surface, (
            f"surface.cursor did not resolve the split surface: {cursor}"
        )
        assert isinstance(cursor["result"].get("cursor", {}).get("column"), int), (
            f"surface.cursor did not return an integer column: {cursor}"
        )
        pane_open = raw_control_json(env, {
            "cmd": "session.overlay.open", "target": initial_session,
            "args": {"command": "printf v024-overlay; sleep 5", "pane": "right", "window": window_id},
        })
        assert pane_open["ok"], f"right-pane overlay open failed: {pane_open}"
        wait_for(
            lambda: parity_session().get("paneOverlays") == ["right"],
            "tree did not report the right-pane overlay",
        )
        overlay_text = raw_control_json(env, {
            "cmd": "session.overlay.text", "target": initial_session,
            "args": {"pane": "bottom", "all": True, "window": window_id},
        })
        assert overlay_text["ok"] and "v024-overlay" in overlay_text["result"].get("text", ""), (
            f"session.overlay.text did not read the overlay surface: {overlay_text}"
        )
        overlay_copy = raw_control_json(env, {
            "cmd": "session.overlay.copy", "target": initial_session,
            "args": {"pane": "split", "window": window_id},
        })
        assert not overlay_copy["ok"] and overlay_copy.get("error") == "no selection", (
            f"session.overlay.copy did not reach the realized overlay: {overlay_copy}"
        )
        pane_close = raw_control_json(env, {
            "cmd": "session.overlay.close", "target": initial_session,
            "args": {"pane": "right", "window": window_id},
        })
        assert pane_close["ok"], f"right-pane overlay close failed: {pane_close}"
        wait_for(
            lambda: not parity_session().get("paneOverlays"),
            "right-pane overlay stayed open after close",
        )
        pane_exit = raw_control_json(env, {
            "cmd": "session.overlay.open", "target": initial_session,
            "args": {"command": "exit 7", "pane": "right", "window": window_id},
        })
        assert pane_exit["ok"], f"right-pane exit overlay failed: {pane_exit}"
        wait_for(
            lambda: not parity_session().get("paneOverlays"),
            "exited right-pane overlay stayed in the tree",
        )
        pane_result = raw_control_json(env, {
            "cmd": "session.overlay.result", "target": initial_session,
            "args": {"pane": "right", "window": window_id},
        })
        assert pane_result["ok"] and pane_result["result"].get("exitCode") == 7, (
            f"right-pane overlay result did not return exit 7: {pane_result}"
        )

        hud_open = raw_control_json(env, {
            "cmd": "session.hud.open", "target": initial_session,
            "args": {
                "message": "Preparing", "detail": "Linux parity", "spinner": "bar",
                "position": "top-right", "window": window_id,
            },
        })
        assert hud_open["ok"], f"HUD open failed: {hud_open}"
        wait_for(lambda: parity_session().get("hud", {}).get("message") == "Preparing",
                 "tree did not report the live HUD")
        time.sleep(0.3)
        assert parity_session().get("hud", {}).get("message") == "Preparing", (
            "HUD helper exited instead of remaining attached to its body file"
        )
        hud_update = raw_control_json(env, {
            "cmd": "session.hud.update", "target": initial_session,
            "args": {"message": "Ready", "textColor": "#00ff88", "window": window_id},
        })
        assert hud_update["ok"], f"HUD update failed: {hud_update}"
        wait_for(lambda: parity_session().get("hud", {}).get("message") == "Ready",
                 "tree did not report the HUD update")
        hud_close = raw_control_json(env, {
            "cmd": "session.hud.close", "target": initial_session,
            "args": {"window": window_id},
        })
        assert hud_close["ok"], f"HUD close failed: {hud_close}"
        wait_for(lambda: not parity_session().get("hud"), "HUD stayed open after close")

        pane_hud = raw_control_json(env, {
            "cmd": "session.hud.open", "target": initial_session,
            "args": {"message": "Right pane", "pane": "right", "window": window_id},
        })
        assert pane_hud["ok"], f"right-pane HUD open failed: {pane_hud}"
        wait_for(lambda: parity_session().get("hud", {}).get("pane") == "right",
                 "tree did not report the HUD's right-pane anchor")
        moved_hud = raw_control_json(env, {
            "cmd": "session.hud.update", "target": initial_session,
            "args": {"message": "Left pane", "pane": "left", "window": window_id},
        })
        assert moved_hud["ok"], f"HUD pane update failed: {moved_hud}"
        wait_for(lambda: parity_session().get("hud", {}).get("pane") == "left",
                 "tree did not report the HUD's updated pane anchor")
        invalid_hud = raw_control_json(env, {
            "cmd": "session.hud.update", "target": initial_session,
            "args": {"message": "Invalid", "pane": "scratch", "window": window_id},
        })
        assert not invalid_hud["ok"] and invalid_hud.get("error") == "--pane must be left or right", (
            f"invalid HUD pane was accepted: {invalid_hud}"
        )
        assert parity_session().get("hud", {}).get("pane") == "left"
        assert raw_control_json(env, {
            "cmd": "session.hud.close", "target": initial_session,
            "args": {"window": window_id},
        })["ok"]

        shaped = raw_control_json(env, {
            "cmd": "session.status", "target": initial_session,
            "args": {"status": "blocked", "shape": "star", "pane": "right", "window": window_id},
        })
        assert shaped["ok"] and parity_session().get("statusShape") == "star", shaped
        competing = raw_control_json(env, {
            "cmd": "session.status", "target": initial_session,
            "args": {"status": "active", "pane": "left", "window": window_id},
        })
        assert competing["ok"], competing
        assert parity_session().get("status") == "blocked"
        assert "left" in parity_session().get("activePanes", []), parity_session()
        assert raw_control_json(env, {
            "cmd": "session.status", "target": initial_session,
            "args": {"status": "idle", "pane": "right", "window": window_id},
        })["ok"]

        bootstrap = raw_control_json(env, {"cmd": "events.read"})
        assert bootstrap["ok"], f"events.read bootstrap failed: {bootstrap}"
        anchor = bootstrap["result"]["events"]
        assert anchor["items"] == [], "events.read bootstrap replayed prior history"

        workspace_id = control_json(
            env, "workspace", "new", "parity-work", "--collapsed",
            "--window", window_id, "--json",
        )["result"]["id"]
        wait_for(
            lambda: named(app, "parity-work", role="label"),
            "collapsed workspace was not rendered",
        )

        def workspace_node():
            return next(
                workspace for workspace in window_tree(env, window_id)["workspaces"]
                if workspace["id"] == workspace_id
            )

        assert workspace_node().get("collapsed"), "workspace.new --collapsed did not persist model state"
        previous = raw_control_json(env, {
            "cmd": "workspace.go", "args": {"to": "prev", "window": window_id},
        })
        assert previous["ok"] and previous["result"].get("id") == initial_workspace, (
            f"workspace.go prev did not select the previous workspace: {previous}"
        )
        following = raw_control_json(env, {
            "cmd": "workspace.go", "args": {"to": "next", "window": window_id},
        })
        assert following["ok"] and following["result"].get("id") == workspace_id, (
            f"workspace.go next did not restore the new workspace: {following}"
        )
        control_json(
            env, "workspace", "expand", "--target", workspace_id,
            "--window", window_id, "--json",
        )
        assert not workspace_node().get("collapsed"), "workspace.expand did not update tree read-back"
        control_json(
            env, "workspace", "collapse", "--target", workspace_id,
            "--window", window_id, "--json",
        )
        assert workspace_node().get("collapsed"), "workspace.collapse did not update tree read-back"

        # Selecting a session inside the COLLAPSED workspace reveals its row without persisting.
        reveal_id = control_json(
            env, "session", "new", "--workspace", workspace_id, "--name", "reveal-target",
            "--no-select", "--window", window_id, "--json",
        )["result"]["id"]

        def reveal_session():
            return next(
                session for workspace in window_tree(env, window_id)["workspaces"]
                for session in workspace["sessions"] if session["id"] == reveal_id
            )

        # Waiting for the model first is what keeps the absence check below from passing vacuously
        # against a create the host has not applied yet.
        wait_for(reveal_session, "the background create never reached the collapsed workspace")
        assert not poll(lambda: sidebar_session_row(app, "reveal-target") is not None, timeout=0.8), (
            "a --no-select create into a collapsed workspace rendered its row without a selection"
        )
        control_json(env, "session", "select", "--target", reveal_id,
                     "--window", window_id, "--json")
        wait_for(
            lambda: row_selected(app, "reveal-target"),
            "selecting a session inside the collapsed workspace did not reveal its row",
        )
        assert workspace_node().get("collapsed"), "the reveal persisted the workspace expansion"

        # The palette TITLE is the only user-visible read-back of the expansion mirror: it can say
        # "Collapse Workspace" at all only once the revealed workspace reaches `noteSidebarExpansion`,
        # and running the row proves the toggle inverts the EFFECTIVE state rather than the persisted
        # one, which is already false and would make the write a no-op.
        run_palette_action(app, process.pid, None, "Collapse Workspace")
        wait_for(
            lambda: sidebar_session_row(app, "reveal-target") is None,
            "Collapse Workspace did not fold the revealed workspace back",
        )
        assert workspace_node().get("collapsed"), (
            "Collapse Workspace on a revealed workspace lost the persisted collapsed flag"
        )
        # `Collapse Workspace` and `Collapse Workspaces` score alike and produce the same outcome here;
        # only the bulk row would fold the FIRST workspace too, so this is what pins the singular toggle.
        assert not next(
            workspace for workspace in window_tree(env, window_id)["workspaces"]
            if workspace["id"] == initial_workspace
        ).get("collapsed"), "the palette ran Collapse Workspaces, not the singular toggle"

        # The reveal is gated on the SELECTION changing, so a later sync pass for the same selected
        # session must not reopen what the user just collapsed under it.
        control_json(env, "session", "status", "blocked", "--target", reveal_id,
                     "--window", window_id, "--json")
        wait_for(
            lambda: reveal_session().get("status") == "blocked",
            "the status post never reached the hidden revealed session",
        )
        assert not poll(lambda: sidebar_session_row(app, "reveal-target") is not None, timeout=0.8), (
            "a status sync re-revealed the workspace collapsed under its still-selected session"
        )
        control_json(
            env, "workspace", "expand", "--target", workspace_id,
            "--window", window_id, "--json",
        )
        wait_for(
            lambda: row_selected(app, "reveal-target"),
            "workspace.expand did not bring the revealed session's row back",
        )
        # Restore the collapsed flag the relaunch assertion below reads.
        control_json(
            env, "workspace", "collapse", "--target", workspace_id,
            "--window", window_id, "--json",
        )
        wait_for(lambda: workspace_node().get("collapsed"),
                 "the reveal leg left the parity workspace expanded")

        # A workspace collapsed MID-SESSION is the case a row's own height cannot catch: GTK zeroes the
        # hidden LIST BOX's size on hide but leaves its rows' pre-collapse geometry alone, so a scroll
        # that runs before the re-shown list box lays out lands where the row USED to be. Rows inserted
        # before the target while it is folded are the displacement. SELECTED or SHOWING cannot tell a
        # row scrolled to its stale position from one scrolled into view; vertical containment in the
        # sidebar column can. Measured limit: with the list-box term disabled this leg still passed under
        # Xvfb, and every attempt-0 probe on a mapped row read a positive list box, so it is geometry
        # smoke coverage, not a discriminating regression for the pre-layout scroll.
        def box_text(box):
            return "unallocated" if box is None else f"y={box.y} h={box.height}"

        def row_box(name):
            row = sidebar_session_row(app, name)
            return window_extents(row) if row else None

        def row_contained(name):
            box, column = row_box(name), sidebar_column(app)
            return bool(box and column
                        and box.y >= column.y - SIDEBAR_EDGE_SLACK
                        and box.y + box.height <= column.y + column.height + SIDEBAR_EDGE_SLACK)

        def row_outside(name):
            box, column = row_box(name), sidebar_column(app)
            return bool(box and column) and not row_contained(name)

        def assert_buried_row_contained(message):
            assert poll(lambda: row_contained("buried-target"), timeout=6), (
                f"{message}: row [{box_text(row_box('buried-target'))}] against column "
                f"[{box_text(sidebar_column(app))}]"
            )

        def add_sessions(count, label, *placement):
            for index in range(count):
                control_json(
                    env, "session", "new", *placement, "--name", f"{label}-{index:02d}",
                    "--no-select", "--window", window_id, "--json",
                )

        def buried_workspace_count():
            return len(workspace_node()["sessions"])

        buried_id = control_json(
            env, "session", "new", "--workspace", workspace_id, "--name", "buried-target",
            "--no-select", "--window", window_id, "--json",
        )["result"]["id"]
        add_sessions(30, "filler", "--workspace", initial_workspace)
        control_json(
            env, "workspace", "expand", "--target", workspace_id,
            "--window", window_id, "--json",
        )
        wait_for(lambda: row_box("buried-target"),
                 "the buried row never allocated inside the expanded workspace")
        # Measured, not assumed: the leg is only a test while the buried row starts OUT of the column,
        # which takes a sidebar that overflows the runner's screen.
        for round_ in range(3):
            if poll(lambda: row_outside("buried-target"), timeout=1):
                break
            add_sessions(10, f"filler-{round_}", "--workspace", initial_workspace)
        assert row_outside("buried-target"), (
            f"the sidebar never overflowed: row [{box_text(row_box('buried-target'))}] against column "
            f"[{box_text(sidebar_column(app))}]"
        )
        control_json(
            env, "workspace", "collapse", "--target", workspace_id,
            "--window", window_id, "--json",
        )
        wait_for(lambda: sidebar_session_row(app, "buried-target") is None,
                 "workspace.collapse left the buried row in the accessibility tree")
        # `--before` takes its workspace from the anchor, so it cannot be paired with `--workspace`.
        expected = buried_workspace_count() + 6
        add_sessions(6, "shifted", "--before", buried_id)
        wait_for(lambda: buried_workspace_count() == expected,
                 "the displacement inserts never reached the folded workspace")
        control_json(env, "session", "select", "--target", buried_id, "--no-reveal",
                     "--window", window_id, "--json")
        assert any(item["id"] == buried_id and item["active"] for item in workspace_node()["sessions"])
        assert sidebar_session_row(app, "buried-target") is None, "--no-reveal expanded the workspace"
        control_json(env, "session", "select", "--target", buried_id,
                     "--window", window_id, "--json")
        wait_for(lambda: row_selected(app, "buried-target"),
                 "selecting the buried session did not reveal its row")
        assert_buried_row_contained(
            "revealing a session buried in a workspace collapsed mid-session left its row scrolled to "
            "its pre-collapse position"
        )

        # The bulk arm takes the same show-then-scroll pass: `sidebar.collapse` reopens the ACTIVE
        # workspace and then re-syncs the selection. Enough displacement that the workspace overflows
        # on its own, since folding every other one leaves nothing else to scroll past.
        control_json(
            env, "workspace", "collapse", "--target", workspace_id,
            "--window", window_id, "--json",
        )
        wait_for(lambda: sidebar_session_row(app, "buried-target") is None,
                 "workspace.collapse under the selected buried session did not fold its row away")
        expected = buried_workspace_count() + 30
        add_sessions(30, "shifted-again", "--before", buried_id)
        wait_for(lambda: buried_workspace_count() == expected,
                 "the second displacement never reached the folded workspace")
        assert not poll(lambda: sidebar_session_row(app, "buried-target") is not None, timeout=0.8), (
            "inserting rows under the still-selected buried session re-revealed the workspace collapsed "
            "over it"
        )
        assert workspace_node().get("active"), (
            "the buried session's workspace is not the active one, so sidebar.collapse would fold it too"
        )
        control_json(env, "sidebar", "collapse", "--window", window_id, "--json")

        def initial_workspace_node():
            return next(
                workspace for workspace in window_tree(env, window_id)["workspaces"]
                if workspace["id"] == initial_workspace
            )

        wait_for(
            lambda: initial_workspace_node().get("collapsed") and not workspace_node().get("collapsed"),
            "sidebar.collapse did not fold the first workspace and reopen the active one",
        )
        assert_buried_row_contained(
            "sidebar.collapse reopening the active workspace left the selected buried row scrolled to "
            "its pre-collapse position"
        )
        assert row_outside("reveal-target"), (
            f"the reopened workspace fits the column, so containment proved nothing: first row "
            f"[{box_text(row_box('reveal-target'))}] against column [{box_text(sidebar_column(app))}]"
        )
        # Put back what the legs below read: the first workspace open, the parity one folded.
        control_json(
            env, "workspace", "expand", "--target", initial_workspace,
            "--window", window_id, "--json",
        )
        control_json(
            env, "workspace", "collapse", "--target", workspace_id,
            "--window", window_id, "--json",
        )
        wait_for(
            lambda: workspace_node().get("collapsed") and not initial_workspace_node().get("collapsed"),
            "the mid-session collapse leg left the workspaces in the wrong expansion state",
        )

        restore_line = "printf restored-by-parity-hook"
        control_json(
            env, "session", "restore", restore_line, "--target", initial_session,
            "--window", window_id, "--json",
        )
        restored = window_tree(env, window_id)["workspaces"][0]["sessions"][0]
        assert restored.get("restoreCommand") == restore_line, "session.restore was not persisted"

        held_id = control_json(
            env, "session", "new", "--name", "held-command", "--command", "true", "--wait",
            "--no-select", "--window", window_id, "--json",
        )["result"]["id"]
        time.sleep(1.0)
        held = next((
            session for workspace in window_tree(env, window_id)["workspaces"]
            for session in workspace["sessions"] if session["id"] == held_id
        ), None)
        assert held and held.get("commandWait"), "session.new --wait did not keep the exited command session"

        page = raw_control_json(env, {
            "cmd": "events.read",
            "args": {
                "run": anchor["run"],
                "after": str(anchor["next"]),
                "kinds": ["session.created"],
                "limit": 100,
            },
        })
        assert page["ok"], f"events.read cursor failed: {page}"
        assert any(
            item.get("kind") == "session.created" and item.get("session") == held_id
            for item in page["result"]["events"]["items"]
        ), "events.read did not return the Linux-created session event"
        split_close = raw_control_json(env, {
            "cmd": "session.split.close", "target": initial_session,
            "args": {"window": window_id},
        })
        assert split_close["ok"], f"session.split.close failed: {split_close}"
        wait_for(lambda: not parity_session().get("hasSplit"),
                 "session.split.close left the split shell alive")
        stop(process)
        process = None

        process, app = launch(env)
        persisted_tree = window_tree(env, window_id)
        persisted_workspace = next(
            workspace for workspace in persisted_tree["workspaces"] if workspace["id"] == workspace_id
        )
        persisted_initial = next(
            session for workspace in persisted_tree["workspaces"]
            for session in workspace["sessions"] if session["id"] == initial_session
        )
        persisted_held = next(
            session for workspace in persisted_tree["workspaces"]
            for session in workspace["sessions"] if session["id"] == held_id
        )
        assert persisted_workspace.get("collapsed"), "workspace collapse state did not survive relaunch"
        assert persisted_initial.get("restoreCommand") == restore_line, (
            "restore override did not survive relaunch"
        )
        assert persisted_held.get("commandWait"), "command wait state did not survive relaunch"
        print("OK: v0.24 split axes, overlay I/O, cursor, workspace navigation, collapsed-workspace "
              "reveal, and persistence round-trip")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        if process is not None:
            stop(process)


def verify_dashboard_modal(env):
    process, app = launch(env)
    try:
        window_id = wait_for(
            lambda: next((item["id"] for item in window_list(env) if item["open"]), None),
            "initial window was not registered",
        )
        tree = window_tree(env, window_id)
        session_id = tree["workspaces"][0]["sessions"][0]["id"]
        control_json(env, "session", "rename", "modal-session", "--window", window_id, "--json")
        control_json(env, "window", "rename", window_id, "release", "--json")
        control_json(
            env, "session", "split", "on", "--target", session_id,
            "--window", window_id, "--json",
        )
        wait_for(lambda: named(app, "modal-session", role="frame"), "renamed modal window is missing")

        dashboard_button = wait_for(
            lambda: actionable(app, "Dashboard (Ctrl+Shift+M)"),
            "Dashboard header button is not actionable",
        )
        activate(dashboard_button)
        wait_for(
            lambda: named(app, "Dashboard — release", role="label"),
            "dashboard did not expose its custom-window title",
        )
        exit_dashboard = wait_for(
            lambda: named(app, "Exit Dashboard", role="button"),
            "dashboard close button is not actionable",
        )
        dashboard_tree = window_tree(env, window_id)
        assert dashboard_tree.get("dashboardMembers") == [
            f"{session_id}:left", f"{session_id}:right",
        ], "Dashboard header button did not open the pane-exact MRU grid"
        activate(exit_dashboard)
        wait_for(
            lambda: not window_tree(env, window_id).get("dashboardMembers"),
            "Exit Dashboard did not close the dashboard",
        )

        # Keyboard navigation changes the already-visible highlight and Enter selects immediately.
        activate(wait_for(
            lambda: actionable(app, "Dashboard (Ctrl+Shift+M)"),
            "Dashboard header button did not return after close",
        ))
        press_right(process.pid, window_title="modal-session")
        wait_for(
            lambda: window_tree(env, window_id).get("dashboardHighlighted") == f"{session_id}:right",
            "Right Arrow did not move the dashboard highlight to the split pane",
        )
        press_return(process.pid, window_title="modal-session")
        wait_for(
            lambda: not window_tree(env, window_id).get("dashboardMembers"),
            "Enter did not close the dashboard immediately",
        )
        assert window_tree(env, window_id)["workspaces"][0]["sessions"][0].get("splitFocused"), (
            "keyboard dashboard entry did not focus the exact split pane"
        )
        input_marker = os.path.join(env["AGTERM_STATE_DIR"], "dashboard-input-restored")
        type_x11_text(
            f"printf dashboard-restored > {shlex.quote(input_marker)}",
            process.pid,
            window_title="modal-session",
        )
        press_return(process.pid, window_title="modal-session")
        wait_for(
            lambda: os.path.exists(input_marker),
            "terminal did not accept keyboard input after Dashboard closed",
        )
        with open(input_marker, encoding="utf-8") as marker:
            assert marker.read() == "dashboard-restored", (
                "post-Dashboard terminal command produced unexpected output"
            )

        # A real single pointer click flashes the split cell, then enters it after the 180 ms delay.
        control_json(
            env, "session", "focus", "left", "--target", session_id,
            "--window", window_id, "--json",
        )
        activate(wait_for(
            lambda: actionable(app, "Dashboard (Ctrl+Shift+M)"),
            "Dashboard header button did not reopen for pointer coverage",
        ))
        wait_for(
            lambda: named(app, "modal-session · Right", role="label"),
            "dashboard split cell caption is missing",
        )
        mouse_click(
            lambda: named(app, "modal-session · Right", role="label"),
            process.pid,
            window_title="modal-session",
            button="left",
        )
        wait_for(
            lambda: not window_tree(env, window_id).get("dashboardMembers"),
            "single-click dashboard entry did not close after its highlight flash",
        )
        assert window_tree(env, window_id)["workspaces"][0]["sessions"][0].get("splitFocused"), (
            "single-click dashboard entry did not focus the exact split pane"
        )

        # The zoom chrome carries the normal composite title. Opening either modal closes the other.
        control_json(
            env, "surface", "zoom", "show", "--target", "active",
            "--window", window_id, "--json",
        )
        wait_for(
            lambda: named(app, "modal-session — release", role="label"),
            "terminal zoom did not expose its session/window title",
        )
        wait_for(
            lambda: actionable(app, "Exit Terminal Zoom"),
            "terminal zoom close button is not actionable",
        )
        control_json(env, "dashboard", "--mru", "--window", window_id, "--json")
        wait_for(
            lambda: window_tree(env, window_id).get("dashboardMembers")
            and not window_tree(env, window_id).get("zoomedSurface"),
            "opening Dashboard did not close Terminal Zoom",
        )
        control_json(
            env, "surface", "zoom", "show", "--target", "active",
            "--window", window_id, "--json",
        )
        wait_for(
            lambda: window_tree(env, window_id).get("zoomedSurface")
            and not window_tree(env, window_id).get("dashboardMembers"),
            "opening Terminal Zoom did not close Dashboard",
        )
        wait_for(
            lambda: named(app, "Exit Terminal Zoom", role="button"),
            "Terminal Zoom exit button disappeared",
        )
        activate(named(app, "Exit Terminal Zoom", role="button"))
        wait_for(
            lambda: not window_tree(env, window_id).get("zoomedSurface"),
            "Exit Terminal Zoom did not restore the normal window",
        )
        print("OK: dashboard single-click, modal titles, exact panes, and zoom exclusion")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_control_ask(env):
    process, app = launch(env)
    try:
        window_id = next(item["id"] for item in window_list(env) if item["open"])
        session_id = window_tree(env, window_id)["workspaces"][0]["sessions"][0]["id"]
        control_json(env, "session", "split", "on", "--target", session_id,
                     "--window", window_id, "--json")
        control_json(env, "session", "focus", "left", "--target", session_id,
                     "--window", window_id, "--json")

        terminal = raw_control_json(env, {
            "cmd": "ask.open", "target": session_id,
            "args": {"title": "Terminal choice", "message": "Choose a path",
                     "buttons": [{"id": "go", "label": "Proceed"}, {"id": "stop", "label": "Stop"}],
                     "defaultButton": "go", "pane": "right", "window": window_id},
        })
        assert terminal["ok"], f"terminal ask did not open: {terminal}"
        ask_id = terminal["result"]["id"]
        assert terminal["result"].get("pane") == "right"
        wait_for(lambda: window_tree(env, window_id)["workspaces"][0]["sessions"][0]
                 .get("ask", {}).get("id") == ask_id, "tree did not report the terminal ask")
        pending = raw_control_json(env, {"cmd": "ask.result", "target": ask_id})
        assert pending["ok"] and pending["result"]["ask"]["result"] == "pending", pending
        answer = wait_for(lambda: named(app, "Proceed", role="button"),
                          "terminal ask button was not visible")
        assert not answer.get_state_set().contains(Atspi.StateType.FOCUSED), (
            "opening a right-pane ask moved keyboard focus off the left pane"
        )
        if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            reactivate_active_x11_window()
            assert not answer.get_state_set().contains(Atspi.StateType.FOCUSED), (
                "window reactivation moved focus from the left pane to its right-pane ask"
            )
            owner = keyboard_owner(os.path.join(env["AGTERM_STATE_DIR"], "ask-reactivated-owner"),
                                   process.pid)
            assert owner == f"owner={session_id}/{window_id}/left", owner
        hud = raw_control_json(env, {
            "cmd": "session.hud.open", "target": session_id,
            "args": {"message": "Focus probe", "window": window_id},
        })
        assert hud["ok"], hud
        owner = keyboard_owner(os.path.join(env["AGTERM_STATE_DIR"], "ask-focus-owner"), process.pid)
        assert owner == f"owner={session_id}/{window_id}/left", (
            f"reconciling a pending right-pane ask moved focus off the left pane: {owner!r}"
        )
        assert raw_control_json(env, {
            "cmd": "session.hud.close", "target": session_id, "args": {"window": window_id},
        })["ok"]
        activate(answer)
        wait_for(lambda: raw_control_json(env, {"cmd": "ask.result", "target": ask_id})
                 .get("result", {}).get("ask", {}).get("result") == "answered",
                 "terminal ask answer was not retained")
        terminal_result = raw_control_json(env, {"cmd": "ask.result", "target": ask_id})["result"]["ask"]
        assert terminal_result.get("id") == "go" and terminal_result.get("index") == 0, terminal_result

        control_json(env, "session", "scratch", "on", "--target", session_id,
                     "--window", window_id, "--json")
        scratch_ask = raw_control_json(env, {
            "cmd": "ask.open", "target": session_id,
            "args": {"title": "Scratch-wide choice", "buttons": [{"id": "ok", "label": "Scratch OK"}],
                     "window": window_id},
        })
        assert scratch_ask["ok"], scratch_ask
        wait_for(lambda: (button := named(app, "Scratch OK", role="button"))
                 and button.get_state_set().contains(Atspi.StateType.SHOWING),
                 "a session-wide ask hid under the active scratch")
        assert raw_control_json(env, {"cmd": "ask.cancel", "target": scratch_ask["result"]["id"]})["ok"]
        control_json(env, "session", "scratch", "off", "--target", session_id,
                     "--window", window_id, "--json")

        control_json(env, "session", "focus", "left", "--target", session_id,
                     "--window", window_id, "--json")
        held = raw_control_json(env, {
            "cmd": "ask.open", "target": session_id,
            "args": {"title": "Held choice", "buttons": [{"id": "hold", "label": "Keep focus"}],
                     "window": window_id},
        })
        assert held["ok"], held
        held_button = wait_for(lambda: named(app, "Keep focus", role="button"),
                               "a session-wide ask was not visible")
        wait_for(lambda: held_button.get_state_set().contains(Atspi.StateType.FOCUSED),
                 "a session-wide ask did not receive focus")
        if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            reactivate_active_x11_window()
            wait_for(lambda: named(app, "Keep focus", role="button")
                     and named(app, "Keep focus", role="button").get_state_set()
                     .contains(Atspi.StateType.FOCUSED),
                     "window reactivation moved focus from the visible ask into its terminal")
        assert raw_control_json(env, {
            "cmd": "session.hud.open", "target": session_id,
            "args": {"message": "Preserve ask focus", "window": window_id},
        })["ok"]
        assert held_button.get_state_set().contains(Atspi.StateType.FOCUSED), (
            "reconcile moved focus from the visible ask into its terminal"
        )
        assert raw_control_json(env, {
            "cmd": "session.hud.close", "target": session_id, "args": {"window": window_id},
        })["ok"]
        control_json(env, "session", "new", "--name", "ask-other",
                     "--window", window_id, "--json")
        wait_for(lambda: not named(app, "Keep focus", role="button"),
                 "a deselected session's ask stayed visible over the deck")
        control_json(env, "session", "select", "--target", session_id,
                     "--window", window_id, "--json")
        wait_for(lambda: named(app, "Keep focus", role="button")
                 and named(app, "Keep focus", role="button").get_state_set()
                 .contains(Atspi.StateType.SHOWING),
                 "a pending ask did not reappear when its session was selected")
        assert raw_control_json(env, {"cmd": "ask.cancel", "target": held["result"]["id"]})["ok"]

        gui = raw_control_json(env, {
            "cmd": "ask.open", "args": {"title": "GUI choice", "style": "gui",
                                          "buttons": [{"id": "yes", "label": "Accept"},
                                                      {"id": "no", "label": "Decline"}],
                                          "window": window_id},
        })
        assert gui["ok"], f"GUI ask did not open: {gui}"
        gui_id = gui["result"]["id"]
        wait_for(lambda: window_tree(env, window_id).get("askPending") == gui_id,
                 "tree did not report the window-owned GUI ask")
        gui_window = wait_for(lambda: named(app, "GUI choice", role="frame"),
                              "GUI ask window was not visible")
        activate(wait_for(lambda: named(gui_window, "Decline", role="button"),
                          "GUI ask button was missing"))
        wait_for(lambda: raw_control_json(env, {"cmd": "ask.result", "target": gui_id})
                 .get("result", {}).get("ask", {}).get("result") == "answered",
                 "GUI ask answer was not retained")
        gui_result = raw_control_json(env, {"cmd": "ask.result", "target": gui_id})["result"]["ask"]
        assert gui_result.get("id") == "no" and gui_result.get("index") == 1, gui_result

        escaped = raw_control_json(env, {
            "cmd": "ask.open", "args": {"title": "Dismiss me", "style": "gui",
                                          "buttons": [{"id": "stay", "label": "Stay"}],
                                          "window": window_id},
        })
        assert escaped["ok"], escaped
        wait_for(lambda: named(app, "Dismiss me", role="frame"), "second GUI ask was not visible")
        press_escape(process.pid, window_title="Dismiss me")
        wait_for(lambda: raw_control_json(env, {"cmd": "ask.result", "target": escaped["result"]["id"]})
                 .get("result", {}).get("ask", {}).get("result") == "escaped",
                 "Escape did not dismiss the GUI ask")

        cancelled = raw_control_json(env, {
            "cmd": "ask.open", "target": session_id,
            "args": {"title": "Cancel me", "buttons": [{"id": "ok", "label": "Okay"}],
                     "window": window_id},
        })
        assert cancelled["ok"], cancelled
        cancelled_id = cancelled["result"]["id"]
        assert raw_control_json(env, {"cmd": "ask.cancel", "target": cancelled_id})["ok"]
        assert (raw_control_json(env, {"cmd": "ask.result", "target": cancelled_id})
                ["result"]["ask"]["result"] == "cancelled")
        print("OK: terminal and GUI asks answer, escape, cancel, and report their owning tree slots")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_context_menu(env):
    process, app = launch(env)
    try:
        rows = wait_for(lambda: collect(app, role="list item"), "expected at least one session row")
        flag = None
        # Retry across small vertical offsets: on hosts where the AT-SPI extents sit a few pixels
        # off the real row (the offset-tuple note at the constants), the exact-center right-click
        # misses the row.
        for dy in ABSOLUTE_DYS:
            right_click(lambda: next(iter(collect(app, role="list item")), None), process.pid, dy=dy)
            if poll(lambda: actionable(app, "Flag"), timeout=1):
                flag = actionable(app, "Flag")
                break
        assert flag, "session context menu did not open"
        assert process.poll() is None, "session context menu terminated the app"
        created = control_json(env, "window", "new", "context-background", "--json")["result"]["id"]
        assert process.poll() is None, "backgrounding a window with a context menu terminated the app"
        control_json(env, "window", "close", created, "--json")
        activate(wait_for(lambda: actionable(app, "New Session"), "New Session button is not actionable"))
        wait_for(
            lambda: len(collect(app, role="list item")) == len(rows) + 1,
            "creating a session with a context menu open blocked the app",
        )

        # #26 resolves a split row from the row controller itself and parents its popover to that row.
        # Exercise that current-base shape through #13's closed/detach seam: Escape must unparent the
        # popover and restore keyboard input to the deliberately focused right pane.
        primary_window = wait_for(lambda: next(iter(window_list(env)), None), "primary window did not register")
        primary_id = primary_window["id"]
        primary_session = window_tree(env, primary_id)["workspaces"][0]["sessions"][0]["id"]
        control_json(env, "session", "select", "--target", primary_session, "--json")
        control_json(env, "session", "split", "on", "--target", primary_session, "--json")
        wait_for(
            lambda: window_tree(env, primary_id)["workspaces"][0]["sessions"][0].get("hasSplit"),
            "session split did not become active",
        )
        # The split leg re-aims across the same offsets as the first leg: a single exact-center
        # right-click misses on hosts with offset extents.
        for dy in ABSOLUTE_DYS:
            right_click(lambda: next(iter(collect(app, role="list item")), None), process.pid, dy=dy)
            if poll(lambda: actionable(app, "Close Session"), timeout=1):
                break
        wait_for(lambda: actionable(app, "Close Session"), "split session context menu did not open")
        assert process.poll() is None, "split session context menu terminated the app"
        press_escape(process.pid)
        wait_for(lambda: actionable(app, "Close Session") is None,
                 "Escape did not dismiss the split session context menu")
        focus_marker = os.path.join(env["AGTERM_STATE_DIR"], "split-context-focus")
        type_x11_text(
            f'printf %s "$AGTERM_PANE" > {shlex.quote(focus_marker)}',
            process.pid,
        )
        press_return(process.pid)
        wait_for(lambda: os.path.exists(focus_marker),
                 "typing after split context-menu dismissal did not reach a terminal pane")
        with open(focus_marker, encoding="utf-8") as marker:
            assert marker.read() == "right", (
                "split context-menu dismissal did not restore the deliberately focused right pane"
            )
        control_json(env, "tree", "--json")
        print("OK: session context menu survives rebuilds and restores split-pane focus")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_split_exit_sidebar(env):
    process, app = launch(env)
    try:
        primary_window = wait_for(
            lambda: next(iter(window_list(env)), None),
            "primary window did not register",
        )
        window_id = primary_window["id"]
        session_id = window_tree(env, window_id)["workspaces"][0]["sessions"][0]["id"]
        control_json(
            env, "session", "split", "on", "--target", session_id,
            "--window", window_id, "--json",
        )
        wait_for(
            lambda: window_tree(env, window_id)["workspaces"][0]["sessions"][0].get("hasSplit"),
            "session split did not become active",
        )
        time.sleep(0.5)
        control_json(
            env, "session", "type", "printf '\\033]2;split-exit-left\\007'; sleep 30\n",
            "--target", session_id, "--pane", "left", "--window", window_id, "--json",
        )
        control_json(
            env, "session", "type", "printf '\\033]2;split-exit-right\\007'; sleep 5; exit\n",
            "--target", session_id, "--pane", "right", "--window", window_id, "--json",
        )
        control_json(
            env, "session", "status", "blocked", "--target", session_id,
            "--pane", "right", "--window", window_id, "--json",
        )

        def session_state():
            return window_tree(env, window_id)["workspaces"][0]["sessions"][0]

        wait_for(
            lambda: session_state().get("name") == "split-exit-right"
            and session_state().get("status") == "blocked",
            "right-pane title/status did not reach the model",
        )
        wait_for(
            lambda: sidebar_row_settled(app, "split-exit-right", images=1, labels=2),
            "right-pane title/status did not reach the sidebar row",
        )
        wait_for(
            lambda: not session_state().get("hasSplit")
            and session_state().get("name") == "split-exit-left"
            and session_state().get("status", "idle") == "idle",
            "split exit did not restore the primary-pane model presentation",
        )
        row = wait_for(
            lambda: sidebar_row_settled(app, "split-exit-left", images=1, labels=1),
            "split exit left a stale sidebar name/status presentation",
        )
        # A row keeps its status-glyph and unseen-badge labels for life now, but GTK drops an invisible
        # child from the accessible tree, so an exact list still names exactly the VISIBLE parts.
        labels = [item.get_name() or "" for item in descendants(row, role="label")]
        assert labels == ["split-exit-left"], f"split exit left stale sidebar labels: {labels}"
        assert process.poll() is None, "split exit terminated the app"
        print("OK: split exit refreshes the sidebar name and status")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_split_primary_exit(env):
    """Exiting the PRIMARY pane's shell must promote the split survivor without freeing its widgets.

    A GTK4 container holds the sole reference to a sunk child, so clearing both paned slots before
    re-adding the survivor finalizes it and relinks freed memory into the live tree; the next layout
    pass then calls through a NULLed class pointer. Readiness and pane identity are marker writes, not
    OSC titles: the pane shell is `$SHELL`, whose prompt rewrites the title on every line.
    """
    process, app = launch(env)
    try:
        primary_window = wait_for(
            lambda: next(iter(window_list(env)), None),
            "primary window did not register",
        )
        window_id = primary_window["id"]
        session_id = window_tree(env, window_id)["workspaces"][0]["sessions"][0]["id"]

        def session_state():
            return window_tree(env, window_id)["workspaces"][0]["sessions"][0]

        def pane_reports(pane, marker_path, expression, expected=None):
            # Typing before a login shell reaches its prompt loses the line for good and `wait_for`
            # cannot resend, so retype the idempotent marker write; the leading newline discards whatever
            # half-line a lost attempt left behind. `AGTERM_PANE`/`AGTERM_PANE_ID` are baked at spawn,
            # which is what makes the value identify the PROCESS rather than the slot it now occupies.
            command = f'\nprintf %s "{expression}" > {shlex.quote(marker_path)}\n'

            def reported():
                try:
                    with open(marker_path, encoding="utf-8") as marker:
                        value = marker.read()
                except OSError:
                    return None
                return value if expected is None or value == expected else None

            # The budget matches `wait_for`'s own 12 s default, spent as 12 attempts one second apart.
            retype_attempts, retype_interval = 12, 1.0
            for _ in range(retype_attempts):
                control_json(
                    env, "session", "type", command, "--target", session_id,
                    "--pane", pane, "--window", window_id, "--json",
                )
                value = wait_for(reported, "", timeout=retype_interval, required=False)
                if value:
                    return value
                # A death here would otherwise surface as a CalledProcessError naming agtermctl.
                assert process.poll() is None, (
                    f"the app died while writing the {pane}-pane marker (rc={process.returncode})"
                )
            return None

        def exit_primary_pane():
            # Focus the pane about to exit, as a user typing `exit` there does. GTK holds a SECOND
            # reference on a container's focus child, so a survivor that still owns the keyboard survives
            # the unparent by accident and the promotion reads as healthy. Use the MODEL role: after the
            # first promotion, physical left is the newly split pane in the freed start slot.
            control_json(
                env, "session", "focus", "primary", "--target", session_id,
                "--window", window_id, "--json",
            )
            wait_for(
                lambda: session_state().get("splitFocused") is False,
                "the primary pane never took keyboard focus",
            )
            # Sent ONCE: after promotion `--pane left` resolves to the survivor, so a retry kills it.
            control_json(
                env, "session", "type", "exit\n", "--target", session_id,
                "--pane", "left", "--window", window_id, "--json",
            )
            # Before any further control call: a dead app would otherwise surface as a CalledProcessError
            # naming agtermctl instead of the crash this scenario exists to attribute.
            poll(lambda: process.poll() is not None, NEGATIVE_SETTLE_SECONDS)
            assert process.poll() is None, f"primary-pane exit killed the app (rc={process.returncode})"
            wait_for(
                lambda: not session_state().get("hasSplit"),
                "primary-pane exit did not collapse the split",
            )

        state = env["AGTERM_STATE_DIR"]
        assert pane_reports("left", os.path.join(state, "primary-exit-left"), "$AGTERM_PANE", "left"), (
            "the primary pane shell never answered input"
        )
        control_json(
            env, "session", "split", "on", "--target", session_id,
            "--window", window_id, "--json",
        )
        wait_for(lambda: session_state().get("hasSplit"), "session split did not become active")
        split_id = pane_reports("right", os.path.join(state, "primary-exit-right"), "$AGTERM_PANE_ID")
        assert split_id, "the split pane shell never answered input"

        offset = os.path.getsize(env["AGTERM_UI_APP_STDERR"])
        exit_primary_pane()
        assert pane_reports(
            "left", os.path.join(state, "primary-exit-promoted"), "$AGTERM_PANE", "right"
        ), "the promoted pane is not the original split shell answering input"

        # The survivor now holds the paned's END slot, which only a promotion produces. Re-splitting into
        # the freed slot, driving both panes there, and promoting a SECOND time is the only coverage of
        # that inverted state.
        control_json(
            env, "session", "split", "on", "--target", session_id,
            "--window", window_id, "--json",
        )
        wait_for(lambda: session_state().get("hasSplit"), "the promoted pane did not re-split")
        assert pane_reports("left", os.path.join(state, "resplit-left"), "$AGTERM_PANE_ID", split_id), (
            "the promoted pane stopped answering input after the re-split"
        )
        resplit_id = pane_reports("right", os.path.join(state, "resplit-right"), "$AGTERM_PANE_ID")
        assert resplit_id, "the re-split pane shell never answered input"

        def assert_focus(pane, split_focused, message):
            control_json(
                env, "session", "focus", pane, "--target", session_id,
                "--window", window_id, "--json",
            )
            wait_for(
                lambda: session_state().get("splitFocused") is split_focused,
                message,
            )

        def resize(option, amount, expected, message):
            control_json(
                env, "session", "resize", option, str(amount), "--target", session_id,
                "--window", window_id, "--json",
            )
            wait_for(
                lambda: abs((session_state().get("splitRatio") or 0) - expected) < 0.001,
                message,
            )

        # The promoted primary is fixed in the END slot and the new split is in the START slot. Physical
        # selectors must therefore resolve opposite the model roles rather than retaining their historical
        # aliases. Exercise both focus and relative resizing before and after transposing the GtkPaned.
        assert_focus("left", True, "physical left did not focus the start-slot split pane")
        assert_focus("right", False, "physical right did not focus the end-slot primary pane")
        assert_focus("split", True, "the split role did not focus its start-slot pane")
        assert_focus("primary", False, "the primary role did not focus its end-slot pane")
        resize("--split-ratio", 0.5, 0.5, "the inverted split did not reset to an even primary share")
        resize("--grow-left", 0.1, 0.4, "growing physical left did not grow the start-slot split")
        resize("--grow-right", 0.1, 0.5, "growing physical right did not grow the end-slot primary")
        resize("--grow-primary", 0.1, 0.6, "growing primary did not follow its end-slot role")
        resize("--grow-split", 0.1, 0.5, "growing split did not follow its start-slot role")

        control_json(
            env, "session", "split", "on", "--axis", "horizontal", "--target", session_id,
            "--window", window_id, "--json",
        )
        wait_for(
            lambda: session_state().get("splitAxis") == "horizontal",
            "the inverted split did not transpose to top/bottom",
        )
        resize(
            "--split-ratio", 0.5, 0.5,
            "the transposed inverted split did not settle at an even primary share",
        )
        assert_focus("top", True, "physical top did not focus the start-slot split pane")
        assert_focus("bottom", False, "physical bottom did not focus the end-slot primary pane")
        resize("--grow-top", 0.1, 0.4, "growing physical top did not grow the start-slot split")
        resize("--grow-bottom", 0.1, 0.5, "growing physical bottom did not grow the end-slot primary")

        # `splitRatio` is the PRIMARY's share on both sides of the conversion the inverted slots need, so
        # a half-applied conversion mirrors the value on the way back.
        resize(
            "--split-ratio", 0.25, 0.25,
            "the primary's split ratio did not read back in the inverted slot state",
        )
        exit_primary_pane()
        assert pane_reports(
            "left", os.path.join(state, "second-promoted"), "$AGTERM_PANE_ID", resplit_id
        ), "the second promotion did not leave the re-split shell answering as the primary"

        with open(env["AGTERM_UI_APP_STDERR"], encoding="utf-8", errors="replace") as source:
            source.seek(offset)
            faults = [
                line.strip() for line in source
                if "assertion 'GTK_IS_" in line or "GLArea re-realized" in line
            ]
        assert not faults, f"primary-pane promotion damaged the pane tree: {faults[0]}"
        print("OK: primary-pane exit promotes the live split survivor")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_window_callback_ownership(env):
    with open(os.path.join(env["AGTERM_STATE_DIR"], "settings.json"), "w", encoding="utf-8") as destination:
        json.dump({"attentionButtonEnabled": True}, destination)
    process, app = launch(env)
    try:
        primary_id = wait_for(
            lambda: next((item["id"] for item in window_list(env) if item["open"]), None),
            "primary window was not registered",
        )
        control_json(env, "session", "rename", "primary-session", "--window", primary_id, "--json")
        secondary_id = control_json(env, "window", "new", "secondary", "--json")["result"]["id"]
        control_json(env, "session", "rename", "secondary-session", "--window", secondary_id, "--json")

        primary = wait_for(
            lambda: named(app, "primary-session", role="frame"),
            "primary window did not expose its unique session title",
        )
        wait_for(
            lambda: named(app, "secondary-session", role="frame"),
            "secondary window did not expose its unique session title",
        )
        secondary_session = window_tree(env, secondary_id)["workspaces"][0]["sessions"][0]["id"]
        control_json(env, "session", "status", "blocked", "--target", secondary_session,
                     "--window", secondary_id, "--json")
        attention = wait_for(
            lambda: actionable(primary, "Show sessions that need attention (Ctrl+Shift+I)"),
            "primary window did not show attention from the secondary window",
        )
        activate(attention)
        cross_window_row = wait_for(
            lambda: next((button for button in collect(primary, role="button")
                          if "secondary-session" in (button.get_name() or "")
                          and "secondary ·" in (button.get_name() or "")
                          and not descendants(button, role="button")), None),
            "primary attention picker did not list the secondary window's session",
        )
        activate(cross_window_row)
        wait_for(
            lambda: next(item for item in window_list(env) if item["id"] == secondary_id)["active"],
            "cross-window attention selection did not raise its owning window",
        )
        before_primary = session_count(window_tree(env, primary_id))
        before_secondary = session_count(window_tree(env, secondary_id))
        activate(wait_for(
            lambda: actionable(primary, "New Session"),
            "background primary window's New Session button is not actionable",
        ))
        wait_for(
            lambda: session_count(window_tree(env, primary_id)) == before_primary + 1,
            "background-window action did not mutate its owning window",
        )
        assert session_count(window_tree(env, secondary_id)) == before_secondary, (
            "background-window action mutated the frontmost window"
        )
        control_json(env, "session", "rename", "primary-session", "--window", primary_id, "--json")
        primary = wait_for(
            lambda: named(app, "primary-session", role="frame"),
            "primary frame title did not follow its new active session",
        )

        # Open an auxiliary palette from the primary window, then make the secondary window frontmost
        # before editing its search. The callback must filter the originating palette, not look for a
        # nonexistent palette on the newly frontmost controller.
        select_window(env, primary_id)
        focus_accessible_window(primary, process.pid)
        wait_for(
            lambda: next(
                (item for item in window_list(env) if item["id"] == primary_id), {}
            ).get("active"),
            "primary window did not receive keyboard focus",
        )
        press_ctrl_shift_p(process.pid, window_title="primary-session")
        palette = wait_for(
            lambda: named(app, "Command Palette", role="frame"),
            "primary command palette did not open",
        )
        select_window(env, secondary_id)
        palette_search = wait_for(
            lambda: editable_descendant(palette),
            "background command palette did not expose an editable search",
        )
        assert palette_search.get_editable_text_iface().set_text_contents("New Session")
        # A palette row is a horizontal box of SEPARATE labels: title (left) and, when the command is
        # bound, its chord (right-aligned, dimmed). Comparing ONE row's labels in order is what pins
        # that split end-to-end — "ctrl+shift+t" is never typed into the search entry, so only a
        # rendered shortcut label on that same row can satisfy it.
        wait_for(
            lambda: ["New Session", "ctrl+shift+t"] in palette_row_labels(palette)
            and not named(palette, "About agterm"),
            "background command palette search routed to the frontmost window",
        )
        press_escape(process.pid, window_title="Command Palette")
        wait_for(
            lambda: not named(app, "Command Palette", role="frame"),
            "background command palette did not close through its owner-bound key callback",
        )

        # Exercise a pending split restore while another window becomes active, then prove the original
        # session still accepts and persists a divider resize through its explicit window address.
        primary_session = window_tree(env, primary_id)["workspaces"][0]["sessions"][0]["id"]
        select_window(env, primary_id)
        control_json(
            env, "session", "split", "on", "--target", primary_session,
            "--window", primary_id, "--json",
        )
        select_window(env, secondary_id)
        control_json(
            env, "session", "resize", "--split-ratio", "0.31", "--target", primary_session,
            "--window", primary_id, "--json",
        )
        wait_for(
            lambda: abs(
                window_tree(env, primary_id)["workspaces"][0]["sessions"][0].get("splitRatio", 0) - 0.31
            ) < 0.001,
            "background split ratio was not persisted after its restore timer",
        )

        # Keep Preferences open on the primary, move focus away, and toggle a setting through the
        # background dialog. This covers both the GAction root context and settings widget ancestry.
        select_window(env, primary_id)
        primary = wait_for(
            lambda: named(app, "primary-session", role="frame"),
            "primary frame disappeared before Preferences coverage",
        )
        focus_accessible_window(primary, process.pid)
        press_ctrl_comma(process.pid, window_title="primary-session")
        preferences = wait_for(
            lambda: preferences_window(app),
            "primary Preferences dialog did not open",
        )
        select_window(env, secondary_id)
        right_click_switch = wait_for(
            lambda: actionable(preferences, "Right-click pastes"),
            "background Preferences switch is not actionable",
        )
        activate(right_click_switch)
        assert process.poll() is None, "background Preferences activity terminated the application"
        select_window(env, primary_id)
        press_escape(process.pid, window_title="primary-session")
        wait_for(
            lambda: not preferences_window(app),
            "background Preferences dialog did not close through its owning window",
        )

        # Closing a window keeps its persisted library entry. The Linux palette must expose that entry
        # explicitly as "Open Window", and activating it must lazily reload and present the same id.
        persisted_id = control_json(
            env, "window", "new", "persisted-reopen", "--json"
        )["result"]["id"]
        control_json(env, "window", "close", persisted_id, "--json")
        wait_for(
            lambda: not next(item for item in window_list(env) if item["id"] == persisted_id)["open"],
            "persisted test window did not close",
        )
        run_palette_action(
            app, process.pid, "primary-session", "Open Window: persisted-reopen"
        )
        wait_for(
            lambda: next(item for item in window_list(env) if item["id"] == persisted_id)["open"],
            "Open Window palette action did not reopen the persisted window",
        )
        control_json(env, "window", "close", persisted_id, "--json")

        # Repeatedly close secondary windows with a fresh split restore and palette/window callbacks in
        # flight. The application and the surviving primary controller must remain usable.
        for index in range(4):
            transient_id = control_json(
                env, "window", "new", f"teardown-{index}", "--json"
            )["result"]["id"]
            transient_session = window_tree(env, transient_id)["workspaces"][0]["sessions"][0]["id"]
            control_json(
                env, "session", "split", "on", "--target", transient_session,
                "--window", transient_id, "--json",
            )
            control_json(env, "window", "close", transient_id, "--json")
            assert process.poll() is None, "closing a secondary window terminated the application"
        control_json(env, "tree", "--window", primary_id, "--json")

        print("OK: background callbacks and pending secondary-window teardown keep their owners")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_notification_reveal(env):
    process, app = launch(env)
    try:
        primary_id = wait_for(
            lambda: next((item["id"] for item in window_list(env) if item["open"]), None),
            "primary notification window was not registered",
        )
        primary_tree = window_tree(env, primary_id)
        session_id = primary_tree["workspaces"][0]["sessions"][0]["id"]
        control_json(
            env, "session", "split", "on", "--target", session_id,
            "--window", primary_id, "--json",
        )
        control_json(
            env, "session", "focus", "right", "--target", session_id,
            "--window", primary_id, "--json",
        )
        secondary_id = control_json(env, "window", "new", "reveal-survivor", "--json")["result"]["id"]
        control_json(env, "window", "close", primary_id, "--json")
        wait_for(
            lambda: not next(
                (item for item in window_list(env) if item["id"] == primary_id), {"open": True}
            )["open"],
            "source notification window did not close",
        )

        identity = f"{primary_id}:{session_id}:split"
        activate_reveal_action(env, identity)
        wait_for(
            lambda: next(
                (item for item in window_list(env) if item["id"] == primary_id), {}
            ).get("open"),
            "notification reveal did not reopen its encoded window",
        )

        def revealed_split():
            tree = window_tree(env, primary_id)
            sessions = [session for workspace in tree["workspaces"] for session in workspace["sessions"]]
            target = next((session for session in sessions if session["id"] == session_id), None)
            return target and target.get("active") and target.get("splitFocused")

        wait_for(revealed_split, "notification reveal did not select the encoded split pane")
        assert next(
            item for item in window_list(env) if item["id"] == secondary_id
        )["open"], "notification reveal disturbed the surviving window"
        assert process.poll() is None, "notification reveal terminated the application"
        print("OK: notification action reopens its encoded window and split pane")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def gdk_supported_keys(variable, env):
    """Ask this runner's GTK for the exact key table consumed by its complement parser."""
    probe_env = dict(env)
    probe_env[variable] = "help"
    probe = subprocess.run(
        [
            sys.executable, "-c",
            "import gi; gi.require_version('Gtk', '4.0'); "
            "from gi.repository import Gtk; Gtk.init()",
        ],
        env=probe_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        timeout=10,
        check=False,
    )
    heading = f"Supported {variable} values:"
    lines = probe.stderr.splitlines()
    try:
        start = lines.index(heading) + 1
    except ValueError as error:
        raise AssertionError(f"GTK did not report its {variable} key table: {probe.stderr}") from error
    keys = []
    for line in lines[start:]:
        if not line.startswith("  "):
            if keys:
                break
            continue
        key = line.split()[0]
        if key == "all":
            break
        if key != "help":
            keys.append(key)
    assert keys, f"GTK reported an empty {variable} key table"
    return tuple(keys)


def gdk_inversion_fixture(env):
    """An `all` value whose effective GTK flags are exactly the policy-required pair.

    Every ordinary key is listed after `all`, so GDK's complement parser subtracts it. The input also
    deliberately lists the required pair; LinuxGdkPolicy must remove those exclusions before GTK parses
    the value. This lets the real app exercise inversion without turning on every unrelated debug flag.
    """
    if Gtk.get_major_version() > 4 or Gtk.get_minor_version() >= 16:
        variable = "GDK_DISABLE"
        required = ("gles-api", "vulkan")
    else:
        variable = "GDK_DEBUG"
        required = ("gl-disable-gles", "vulkan-disable")
    keys = gdk_supported_keys(variable, env)
    assert set(required).issubset(keys), f"GTK's {variable} table is missing {required}"
    original = ",".join(("all", *keys))
    normalized = ",".join(("all", *(key for key in keys if key not in required)))
    return variable, required, original, normalized


def verify_child_gdk_environment(env, expected_assignment=None):
    """A spawned shell must see the PRE-LAUNCH GDK environment, not agterm's own overrides.

    agterm sets GDK_DISABLE/GDK_DEBUG on itself before GTK initializes; the restore merged in
    GhosttySurface.init is the only thing keeping every child -- and any GTK app it launches -- from
    inheriting agterm's renderer constraints. Reverting that one line leaves every unit test green, so
    the wiring is pinned here instead.

    The normal scenario scrubs both variables before launch. The inversion scenario deliberately supplies
    an `all` fixture that excludes the required flags; the app must normalize its own value while restoring
    that original fixture byte-for-byte to the shell. In either case the expected readback comes directly
    from the environment captured before launch, rather than from the app's post-policy process environment.
    """
    readback = os.path.join(env["AGTERM_STATE_DIR"], "gdk-child-env.txt")
    command = (
        'printf "gdk[%s][%s]end\\n" "$GDK_DISABLE" "$GDK_DEBUG" > '
        f'"{readback}"\n'
    )
    process, app = launch(env)
    try:
        tree = control_json(env, "tree", "--json")["result"]["tree"]
        session_id = tree["workspaces"][0]["sessions"][0]["id"]
        window_id = next(item["id"] for item in window_list(env) if item["open"])

        def captured():
            if not os.path.exists(readback):
                return None
            with open(readback, encoding="utf-8", errors="replace") as source:
                text = source.read()
            return text if "end" in text else None

        # Typing before the login shell reaches its prompt loses the line for good, and the prompt can be
        # slow under software GL, so re-type until the file appears rather than betting on one sleep.
        # wait_for() cannot express this: it polls a predicate, it cannot re-send the input between polls.
        # The budget matches wait_for's own 12 s default, spent as 12 attempts one second apart.
        retype_attempts, retype_interval = 12, 1.0
        text = None
        for _ in range(retype_attempts):
            control_json(
                env, "session", "type", command, "--target", session_id,
                "--window", window_id, "--json",
            )
            time.sleep(retype_interval)
            text = captured()
            if text:
                break
        assert text, "the session shell never wrote its GDK environment back"
        expected = f"gdk[{env.get('GDK_DISABLE', '')}][{env.get('GDK_DEBUG', '')}]end"
        assert expected in text, (
            "spawned shell did not see the exact pre-launch GDK environment: "
            f"expected {expected!r}, got {text.strip()!r}"
        )
        if expected_assignment:
            stderr_path = env["AGTERM_UI_APP_STDERR"]

            def assignment_was_emitted():
                try:
                    with open(stderr_path, encoding="utf-8", errors="replace") as source:
                        return expected_assignment in source.read()
                except OSError:
                    return False

            wait_for(
                assignment_was_emitted,
                f"app did not emit normalized GDK assignment: {expected_assignment}",
            )
        assert process.poll() is None, "the child-environment check terminated the application"
        print("OK: spawned shells see the pre-launch GDK environment, not agterm's normalized overrides")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_notification_focus_policy(env):
    with open(os.path.join(env["AGTERM_STATE_DIR"], "settings.json"), "w", encoding="utf-8") as target:
        json.dump({"notificationsEnabled": False}, target)
    process, app = launch(env)
    try:
        focus_window(process.pid)
        tree = control_json(env, "tree", "--json")["result"]["tree"]
        initial = tree["workspaces"][0]["sessions"][0]
        window_id = next(item["id"] for item in window_list(env) if item["open"])
        time.sleep(1.0)  # let the initial login shell reach its prompt before injecting printf

        def unseen(session_id):
            current = window_tree(env, window_id)
            sessions = [session for workspace in current["workspaces"] for session in workspace["sessions"]]
            return next(session for session in sessions if session["id"] == session_id).get("unseen", 0)

        def emit_osc(session_id, title):
            command = f"printf '\\033]9;{title} Body\\007'\n"
            control_json(
                env, "session", "type", command, "--target", session_id,
                "--window", window_id, "--json",
            )

        emit_osc(initial["id"], "Focused")
        time.sleep(0.6)
        assert unseen(initial["id"]) == 0, "focused pane OSC notification created an unseen badge"

        foreground_id = control_json(
            env, "session", "new", "--name", "foreground", "--window", window_id, "--json"
        )["result"]["id"]
        wait_for(
            lambda: window_tree(env, window_id)["workspaces"][0]["sessions"][-1].get("active"),
            "new foreground session did not become active",
        )
        wait_for(
            lambda: named(app, "foreground", role="frame"),
            "new foreground session did not become the visible GTK surface",
        )
        time.sleep(0.5)
        events_anchor = raw_control_json(env, {"cmd": "events.read"})["result"]["events"]
        emit_osc(initial["id"], "Hidden")
        wait_for(
            lambda: unseen(initial["id"]) == 1,
            "hidden pane OSC notification did not create an unseen badge",
        )
        notifications = raw_control_json(env, {
            "cmd": "events.read", "args": {"run": events_anchor["run"],
                                          "after": str(events_anchor["next"]), "kinds": ["notify"]},
        })
        assert notifications["ok"] and any(
            item["session"] == initial["id"] and item["kind"] == "notify"
            for item in notifications["result"]["events"]["items"]
        ), "hidden OSC notification did not reach the control event ring"

        control_json(
            env, "notify", "--title", "Explicit", "--target", foreground_id,
            "control bypass", "--window", window_id, "--json",
        )
        wait_for(
            lambda: unseen(foreground_id) == 1,
            "explicit control notification did not bypass focused-pane suppression",
        )
        assert process.poll() is None, "notification focus policy terminated the application"
        print("OK: focused OSC suppresses badge while hidden and explicit notifications deliver")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_notification_banner_round_trip(env):
    assert shutil.which("makoctl"), "makoctl is required for the desktop-banner round trip"
    notification_id = None
    process, app = launch(env)
    try:
        focus_window(process.pid)
        tree = control_json(env, "tree", "--json")["result"]["tree"]
        initial = tree["workspaces"][0]["sessions"][0]
        window_id = next(item["id"] for item in window_list(env) if item["open"])
        time.sleep(1.0)

        def unseen(session_id):
            current = window_tree(env, window_id)
            sessions = [session for workspace in current["workspaces"] for session in workspace["sessions"]]
            return next(session for session in sessions if session["id"] == session_id).get("unseen", 0)

        def emit_osc(session_id, body):
            control_json(
                env, "session", "type", f"printf '\\033]9;{body}\\007'\n",
                "--target", session_id, "--window", window_id, "--json",
            )

        test_suffix = os.path.basename(env["AGTERM_STATE_DIR"])
        suppressed_body = f"Focused banner must suppress {test_suffix}"
        delivered_body = f"Hidden banner must deliver {test_suffix}"
        emit_osc(initial["id"], suppressed_body)
        time.sleep(0.8)
        assert unseen(initial["id"]) == 0
        assert not any(
            item.get("body") == suppressed_body
            for item in json.loads(subprocess.check_output(["makoctl", "list", "-j"], text=True))
        ), "focused pane posted a desktop banner"

        control_json(env, "session", "new", "--name", "banner-foreground", "--window", window_id, "--json")
        wait_for(lambda: named(app, "banner-foreground", role="frame"), "foreground banner session not visible")
        time.sleep(0.5)
        emit_osc(initial["id"], delivered_body)
        wait_for(lambda: unseen(initial["id"]) == 1, "hidden pane did not raise its badge")
        notification = wait_for(
            lambda: next((
                item for item in json.loads(subprocess.check_output(["makoctl", "list", "-j"], text=True))
                if item.get("body") == delivered_body
            ), None),
            "hidden pane did not post a desktop banner",
        )
        notification_id = notification["id"]

        survivor = control_json(env, "window", "new", "banner-survivor", "--json")["result"]["id"]
        control_json(env, "window", "close", window_id, "--json")
        wait_for(
            lambda: not next(item for item in window_list(env) if item["id"] == window_id)["open"],
            "banner source window did not close",
        )
        subprocess.run(["makoctl", "invoke", "-n", str(notification_id)], check=True)
        wait_for(
            lambda: next(item for item in window_list(env) if item["id"] == window_id)["open"],
            "desktop banner action did not reopen the source window",
        )
        wait_for(
            lambda: next(
                session for workspace in window_tree(env, window_id)["workspaces"]
                for session in workspace["sessions"] if session["id"] == initial["id"]
            ).get("active"),
            "desktop banner action did not select its source session",
        )
        assert next(item for item in window_list(env) if item["id"] == survivor)["open"]
        print("OK: real desktop banner suppresses, delivers, and reopens its source window")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        if notification_id is not None:
            subprocess.run(
                ["makoctl", "dismiss", "-n", str(notification_id), "-h"], check=False
            )
        stop(process)


def verify_custom_command_failures(env):
    config = os.path.join(env["AGTERM_STATE_DIR"], "config")
    os.makedirs(config)
    alternative_marker = os.path.join(env["AGTERM_STATE_DIR"], "alternative-command.marker")
    with open(os.path.join(config, "keymap.conf"), "w", encoding="utf-8") as target:
        target.write(
            'command "Launch Failure" true\n'
            'command "Exit Failure" exit 23\n'
            'command "Slow Failure" sleep 1; exit 29\n'
            'command "HUD Failure" --error-hud --error-position top-right '
            'echo failure-detail >&2; exit 71\n'
            # never fired — it exists so one palette row carries all three labels at once. ctrl+shift+e
            # is free in both the Linux and the upstream default chord tables, so it survives keymap
            # validation and reaches the row as the user's own raw token.
            'command "Chorded Demo" ctrl+shift+e true\n'
            f'command "Alternative Demo" ctrl+shift+u|ctrl+shift+y printf fired > {alternative_marker}\n'
        )
    process, app = launch(env)
    try:
        first_window = next(item["id"] for item in window_list(env) if item["open"])
        first_cwd = os.path.join(env["AGTERM_STATE_DIR"], "command-cwd-a")
        second_cwd = os.path.join(env["AGTERM_STATE_DIR"], "command-cwd-b")
        os.makedirs(first_cwd)
        os.makedirs(second_cwd)
        first_session = control_json(
            env, "session", "new", "--name", "command-origin-a", "--cwd", first_cwd,
            "--window", first_window, "--json",
        )["result"]["id"]
        second_window = control_json(env, "window", "new", "command-window-b", "--json")["result"]["id"]
        second_session = control_json(
            env, "session", "new", "--name", "command-origin-b", "--cwd", second_cwd,
            "--window", second_window, "--json",
        )["result"]["id"]

        def frame(title):
            return named(app, title, role="frame")

        wait_for(lambda: frame("command-origin-a"), "first command window did not become accessible")
        wait_for(lambda: frame("command-origin-b"), "second command window did not become accessible")
        press_x11_key("ctrl+shift+y", process.pid, window_title="command-origin-a")
        wait_for(lambda: os.path.exists(alternative_marker),
                 "the second custom-command alternative did not dispatch")
        check_palette_row_layout(app, process.pid, "command-origin-a")
        # Both frames are proven present by the waits above, so the keymap checks reuse this two-window
        # fixture instead of launching a scenario of their own. Each restores keymap.conf before returning.
        check_keymap_reload_fanout(app, process.pid, env, "command-origin-a", "command-origin-b")
        check_keymap_error_banner(app, env, "command-origin-a", "command-origin-b")
        run_palette_action(app, process.pid, "command-origin-a", "HUD Failure", badge="custom")

        def command_hud():
            tree = window_tree(env, first_window)
            session = next(
                item for workspace in tree["workspaces"] for item in workspace["sessions"]
                if item["id"] == first_session
            )
            return session.get("hud") or {}

        wait_for(
            lambda: command_hud().get("message") == "HUD Failure: exit 71",
            "custom-command failure did not open its opt-in HUD",
        )
        assert command_hud().get("detail") == "failure-detail", command_hud()
        assert command_hud().get("position") == "top-right", command_hud()
        control_json(env, "session", "hud", "close", "--target", first_session,
                     "--window", first_window, "--json")
        time.sleep(0.5)
        shutil.rmtree(first_cwd)
        shutil.rmtree(second_cwd)
        exit_titles = {}
        for window_id, session_id, title, other_title in (
            (first_window, first_session, "command-origin-a", "command-origin-b"),
            (second_window, second_session, "command-origin-b", "command-exit-a"),
        ):
            run_palette_action(app, process.pid, title, "Launch Failure", badge="custom")
            launch_prefix = "command failed to launch: Launch Failure —"
            wait_for(
                lambda: named_prefix(frame(title), launch_prefix),
                f"launch failure toast did not appear in {title}",
            )
            assert not named_prefix(frame(other_title), launch_prefix), (
                f"launch failure from {title} leaked into {other_title}"
            )

            suffix = "a" if window_id == first_window else "b"
            exit_title = f"command-exit-{suffix}"
            control_json(
                env, "session", "new", "--name", exit_title, "--cwd", "/tmp",
                "--window", window_id, "--json",
            )
            wait_for(lambda: frame(exit_title), f"{exit_title} did not become accessible")
            exit_titles[window_id] = exit_title
            run_palette_action(app, process.pid, exit_title, "Exit Failure", badge="custom")
            exit_message = "command failed (exit 23): Exit Failure"
            wait_for(
                lambda: named(frame(exit_title), exit_message),
                f"non-zero failure toast did not appear in {exit_title}",
            )
            assert not named(frame(other_title), exit_message), (
                f"non-zero failure from {exit_title} leaked into {other_title}"
            )

        run_palette_action(app, process.pid, exit_titles[first_window], "Slow Failure", badge="custom")
        control_json(env, "window", "close", first_window, "--json")
        wait_for(
            lambda: not next(item for item in window_list(env) if item["id"] == first_window)["open"],
            "slow-command source window did not close",
        )
        control_json(env, "window", "select", first_window, "--json")
        wait_for(
            lambda: next(item for item in window_list(env) if item["id"] == first_window)["open"],
            "slow-command source window did not reopen",
        )
        time.sleep(1.4)
        slow_message = "command failed (exit 29): Slow Failure"
        assert not named(frame(exit_titles[first_window]), slow_message), (
            "old command completion reached the reopened controller incarnation"
        )
        assert not named(frame(exit_titles[second_window]), slow_message), (
            "old command completion leaked into the other window"
        )
        print("OK: custom-command failures stay with their originating controller incarnation")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_remote_presentation(env):
    """Two isolated apps exchange the real zmx presentation stream through a local SSH stand-in."""
    assert shutil.which("cc"), "remote presentation smoke needs a C compiler"
    assert shutil.which("zsh"), "remote presentation smoke needs zsh"
    root = env["AGTERM_STATE_DIR"]
    origin_state = os.path.join(root, "origin")
    viewer_state = os.path.join(root, "viewer")
    fake_bin = os.path.join(root, "remote-bin")
    for path in (origin_state, viewer_state, fake_bin):
        os.makedirs(path)
    fixture = os.path.join(root, "login-shell-zsh.so")
    subprocess.run(["cc", "-shared", "-fPIC", "-o", fixture,
                    os.path.join(ROOT, "tests/login_shell_zsh_fixture.c"), "-ldl"], check=True)
    with open(os.path.join(origin_state, "settings.json"), "w", encoding="utf-8") as destination:
        json.dump({"restoreMode": "live", "closeGraceUndoEnabled": False}, destination)
    os.makedirs(os.path.join(origin_state, "config"))
    with open(os.path.join(origin_state, "config", "ghostty.conf"), "w", encoding="utf-8") as destination:
        destination.write("title = Static Origin\n")
    ssh = os.path.join(fake_bin, "ssh")
    ssh_down = os.path.join(root, "ssh-down")
    with open(ssh, "w", encoding="utf-8") as destination:
        destination.write(
            "#!/bin/sh\n"
            '[ "$1" = "-G" ] && { printf "serveraliveinterval 0\\n"; exit 0; }\n'
            'if [ -e "$AGTERM_TEST_SSH_DOWN.refused" ]; then\n'
            '  echo "agent refused operation" >&2\n'
            '  echo "Permission denied (publickey)." >&2\n'
            '  exit 255\n'
            'fi\n'
            '[ -e "$AGTERM_TEST_SSH_DOWN" ] && { echo "ssh: connect to host: Connection refused" >&2; exit 255; }\n'
            "for argument do remote=$argument; done\n"
            'export AGTERM_STATE_DIR="$AGTERM_TEST_ORIGIN_STATE"\n'
            'export AGTERM_CONTROL_SOCKET="$AGTERM_TEST_ORIGIN_SOCKET"\n'
            'case "$remote" in *"\'attach\'"*)\n'
            '  exec 3<&0\n'
            '  /bin/sh -c "$remote" <&3 3<&- & child=$!\n'
            '  trap \'kill "$child" 2>/dev/null; wait "$child" 2>/dev/null; exit 255\' TERM\n'
            '  wait "$child"; exit $?;;\n'
            'esac\n'
            'exec /bin/sh -c "$remote"\n'
        )
    os.chmod(ssh, 0o755)
    os.symlink(CTL, os.path.join(fake_bin, "agtermctl"))
    origin_env = dict(
        env, AGTERM_STATE_DIR=origin_state,
        AGTERM_CONTROL_SOCKET=os.path.join(origin_state, "agterm.sock"),
        AGTERM_APP_ID=env["AGTERM_APP_ID"] + ".origin",
        AGTERM_ZMX_PATH=os.path.join(ROOT, "vendor/zmx/zmx"),
        LD_PRELOAD=fixture,
    )
    viewer_env = dict(
        env, AGTERM_STATE_DIR=viewer_state,
        AGTERM_CONTROL_SOCKET=os.path.join(viewer_state, "agterm.sock"),
        AGTERM_APP_ID=env["AGTERM_APP_ID"] + ".viewer",
        AGTERM_TEST_ORIGIN_STATE=origin_state,
        AGTERM_TEST_ORIGIN_SOCKET=origin_env["AGTERM_CONTROL_SOCKET"],
        AGTERM_TEST_SSH_DOWN=ssh_down,
        PATH=fake_bin + ":" + env["PATH"],
    )
    origin_process = viewer_process = None
    origin_id = None
    try:
        origin_process, origin_app = launch(origin_env)
        def origin_tree():
            response = raw_control_json(origin_env, {"cmd": "zmx.tree"})
            return response.get("result", {}).get("remote", {}) if response["ok"] else {}

        offered = wait_for(lambda: origin_tree().get("sessions"),
                           "live origin did not offer a zmx session", timeout=10, required=False)
        assert offered, (
            "live origin did not offer a zmx session: "
            f"restore={raw_control_json(origin_env, {'cmd': 'restore.mode'})} "
            f"tree={raw_control_json(origin_env, {'cmd': 'tree'})} "
            f"zmx={raw_control_json(origin_env, {'cmd': 'zmx.list'})} "
            f"remote={origin_tree()}"
        )
        origin_id = offered[0]["id"]
        assert origin_tree().get("presentation") is not None, origin_tree()
        split = raw_control_json(origin_env, {
            "cmd": "session.split", "target": origin_id, "args": {"mode": "on"},
        })
        assert split["ok"], split
        wait_for(lambda: len(next(session for session in origin_tree()["sessions"]
                                  if session["id"] == origin_id)["panes"]) == 2,
                 "origin did not offer its split pane")
        initial_name = raw_control_json(origin_env, {"cmd": "session.rename", "target": origin_id,
                                                     "args": {"name": "Before rename"}})
        assert initial_name["ok"], initial_name
        wait_for(lambda: sidebar_session_row(origin_app, "Before rename"), "origin name missing")
        viewer_process, viewer_app = launch(viewer_env)
        discovered = control_json(viewer_env, "zmx", "tree", "local-test", "--json")
        assert discovered["ok"] and discovered["result"]["remote"]["presentation"], discovered
        attached = control_json(viewer_env, "zmx", "attach", "local-test", origin_id, "--json")
        assert attached["ok"], attached
        viewer_id = attached["result"]["id"]

        def viewer_session():
            tree = control_json(viewer_env, "tree", "--json")["result"]["tree"]
            return next(
                item for workspace in tree["workspaces"] for item in workspace["sessions"]
                if item["id"] == viewer_id
            )

        wait_for(lambda: viewer_session().get("presentation", {}).get("state") == "connected",
                 "attached viewer did not connect its presentation stream", timeout=20)
        wait_for(lambda: viewer_session().get("hasSplit") is True,
                 "attached viewer did not mirror the origin split")
        wait_for(lambda: next((surface.get("lead") for surface in viewer_session().get("surfaces", [])
                               if surface.get("kind") == "left"), None) == "leader",
                 "attached viewer did not claim the primary pane lead")

        # A local and a mirrored session can both start as "home". Verify the origin write and
        # identify this specific row by its new name during the disconnect assertions below.
        mapped = [item for item in viewer_session()['surfaces'] if item['kind'] in ('left', 'right')]
        assert len(mapped) == 2 and all(item.get('originPaneID') for item in mapped), mapped
        from atspi_phone_catalog import verify_android_lead
        verify_android_lead(origin_env, origin_app, origin_id, next(item["originPaneID"] for item in mapped if item["kind"] == "left"))
        rename = raw_control_json(viewer_env, {'cmd': 'session.rename', 'target': viewer_id,
                                               'args': {'name': 'Mirror renamed on origin'}})
        assert rename['ok'], rename
        wait_for(lambda: viewer_session()['name'] == 'Mirror renamed on origin'
                 and any(item['id'] == origin_id and item['name'] == 'Mirror renamed on origin'
                         for item in origin_tree()['sessions']), "rename did not reach both hosts")

        wait_for(lambda: sidebar_session_row(origin_app, "Mirror renamed on origin"),
                 "origin sidebar did not refresh after viewer rename")

        def remote_row_notice():
            """The viewer row's lead-icon tooltip, which GTK publishes as the image's accessible name."""
            row = sidebar_session_row(viewer_app, viewer_session()["name"])
            images = descendants(row, role="image") if row else []
            return (images[0].get_name() or images[0].get_description() or "") if images else None

        def drop_presentation_stream():
            """SIGTERM this viewer's `zmx present` stream, scoped by its environment to this scenario."""
            marker = ("AGTERM_TEST_ORIGIN_STATE=" + origin_state).encode()
            dropped = 0
            for pid in filter(str.isdigit, os.listdir("/proc")):
                try:
                    with open(f"/proc/{pid}/cmdline", "rb") as source:
                        cmdline = source.read()
                    with open(f"/proc/{pid}/environ", "rb") as source:
                        environ = source.read().split(b"\0")
                except OSError:
                    continue
                if b"zmx present" in cmdline.replace(b"\0", b" ") and marker in environ:
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(int(pid), signal.SIGTERM)
                        dropped += 1
            return dropped

        # The lead icon itself is not on the accessible tree; its tooltip, the stream notice, is.
        wait_for(lambda: remote_row_notice() == "",
                 "the connected remote row did not settle without a stream notice")
        with open(ssh_down, "w", encoding="utf-8"):
            pass
        assert drop_presentation_stream(), "found no presentation stream process to drop"
        wait_for(lambda: viewer_session().get("presentation", {}).get("state") == "failed",
                 "dropping the stream did not fail the viewer's presentation state")
        wait_for(lambda: (remote_row_notice() or "").startswith("Lost the connection to local-test ("),
                 "the disconnected remote row did not show its stream notice")
        os.remove(ssh_down)
        wait_for(lambda: viewer_session().get("presentation", {}).get("state") == "connected",
                 "the viewer did not reconnect its presentation stream", timeout=30)
        wait_for(lambda: remote_row_notice() == "",
                 "the stream notice outlived the reconnect")
        with open(ssh_down + ".refused", "w", encoding="utf-8"):
            pass
        assert drop_presentation_stream()
        wait_for(lambda: viewer_session().get("presentation", {}).get("paused"),
                 "SSH refusal did not pause the stream", timeout=20)
        wait_for(lambda: "stopped retrying" in (remote_row_notice() or ""), "paused row advertised automatic retry")
        os.remove(ssh_down + ".refused")
        control_json(viewer_env, "session", "reconnect", "--target", viewer_id, "--json")
        wait_for(lambda: viewer_session().get("presentation", {}).get("state") == "connected",
                 "explicit retry did not resume the stream", timeout=20)
        assert not viewer_session()["presentation"].get("paused")
        print("OK: agent refusal paused the stream and session reconnect resumed it")
        from atspi_reconnect_v0351 import verify_pane_reconnect
        verify_pane_reconnect(viewer_session, ssh, ssh_down, origin_state)
        for pane in ("left", "right"):
            reclaim = raw_control_json(viewer_env, {"cmd": "session.lead", "target": viewer_id, "args": {"pane": pane}})
            assert reclaim["ok"], reclaim
        wait_for(lambda: all(row.get("lead") == "leader" for row in viewer_session()["surfaces"]
                             if row["kind"] in ("left", "right")), "viewer did not reclaim its reconnected panes")
        status = raw_control_json(origin_env, {
            "cmd": "session.status", "target": origin_id, "args": {"status": "active"},
        })
        assert status["ok"], status
        wait_for(lambda: viewer_session().get("status") == "active",
                 "origin status did not reach the viewer")
        context = raw_control_json(origin_env, {
            "cmd": "session.context", "target": origin_id,
            "args": {"text": "remote-context", "mode": "set"},
        })
        assert context["ok"], context
        wait_for(lambda: viewer_session().get("context") == "remote-context",
                 "origin context did not reach the viewer")
        local_context = raw_control_json(viewer_env, {
            "cmd": "session.context", "target": viewer_id,
            "args": {"text": "viewer-context", "mode": "set"},
        })
        assert local_context["ok"], local_context
        changed_context = raw_control_json(origin_env, {
            "cmd": "session.context", "target": origin_id,
            "args": {"text": "new-origin-context", "mode": "set"},
        })
        assert changed_context["ok"], changed_context
        assert viewer_session().get("context") == "viewer-context", viewer_session()
        cleared_context = raw_control_json(viewer_env, {
            "cmd": "session.context", "target": viewer_id, "args": {"mode": "clear"},
        })
        assert cleared_context["ok"], cleared_context
        wait_for(lambda: viewer_session().get("context") == "new-origin-context",
                 "viewer clear did not restore the latest origin context")
        notice = raw_control_json(origin_env, {
            "cmd": "notify", "target": origin_id,
            "args": {"title": "origin notice", "body": "shown in viewer"},
        })
        assert notice["ok"], notice
        wait_for(lambda: viewer_session().get("unseen") == 1,
                 "origin notification did not reach the viewer badge")
        hud = raw_control_json(origin_env, {
            "cmd": "session.hud.open", "target": origin_id,
            "args": {"message": "origin HUD", "detail": "mirrored", "hideAfter": 10},
        })
        assert hud["ok"], hud
        wait_for(lambda: viewer_session().get("hud", {}).get("message") == "origin HUD",
                 "origin HUD did not reach the viewer")
        assert viewer_session().get("hud", {}).get("detail") == "mirrored", viewer_session()
        raw_control_json(origin_env, {"cmd": "session.hud.close", "target": origin_id})
        wait_for(lambda: not viewer_session().get("hud"),
                 "origin HUD withdrawal did not reach the viewer")
        wait_for(lambda: viewer_session().get("presentation", {}).get("mode") == "presenter",
                 "viewer was not granted presenter ownership")

        def origin_lead(kind="left"):
            tree = raw_control_json(origin_env, {"cmd": "tree"})["result"]["tree"]
            session = next(item for workspace in tree["workspaces"] for item in workspace["sessions"]
                           if item["id"] == origin_id)
            return next((surface.get("lead") for surface in session["surfaces"]
                         if surface["kind"] == kind), None)

        # A session-wide ask is handed over only while every origin pane follows.
        wait_for(lambda: origin_lead("left") == "follower" and origin_lead("right") == "follower",
                 "origin panes did not both report their follower role")
        terminal_ask = raw_control_json(origin_env, {
            "cmd": "ask.open", "target": origin_id,
            "args": {"title": "Remote terminal ask",
                     "buttons": [{"id": "go", "label": "Remote Proceed"}]},
        })
        assert terminal_ask["ok"], terminal_ask
        terminal_ask_id = terminal_ask["result"]["id"]
        wait_for(lambda: viewer_session().get("ask", {}).get("id") == terminal_ask_id,
                 "terminal ask was not handed to the viewer")
        activate(wait_for(lambda: named(viewer_app, "Remote Proceed", role="button"),
                          "viewer did not show the terminal ask button"))
        wait_for(lambda: raw_control_json(origin_env, {"cmd": "ask.result", "target": terminal_ask_id})
                 .get("result", {}).get("ask", {}).get("result") == "answered",
                 "origin did not receive the terminal ask answer")
        # The answer frame exceeds a pipe buffer, even though the field itself fits the protocol cap.
        payload = ("0123456789abcdef" * 4 + "\n") * 1000
        large = raw_control_json(origin_env, {
            "cmd": "ask.open", "target": origin_id,
            "args": {"title": "Large remote answer", "input": "multiline", "value": payload,
                     "buttons": [{"id": "send", "label": "Send large answer"}]},
        })
        assert large["ok"], large.get("error")
        activate(wait_for(lambda: named(viewer_app, "Send large answer", role="button"),
                          "viewer did not receive the large question"))

        def received_answer():
            reply = raw_control_json(origin_env, {"cmd": "ask.result", "target": large["result"]["id"]})
            return reply.get("result", {}).get("ask", {}).get("text")

        answer = wait_for(received_answer, "origin did not receive the large answer")
        assert answer == payload, "remote answer truncated or changed"
        assert viewer_session()["presentation"]["state"] == "connected"
        print("OK: remote multiline answer round-tripped intact")
        gui_ask = raw_control_json(origin_env, {
            "cmd": "ask.open", "target": origin_id,
            "args": {"title": "Remote GUI ask", "style": "gui",
                     "buttons": [{"id": "accept", "label": "Remote Accept"}]},
        })
        assert gui_ask["ok"], gui_ask
        gui_window = wait_for(lambda: named(viewer_app, "Remote GUI ask", role="frame"),
                              "viewer did not show the GUI ask window")
        collision = raw_control_json(viewer_env, {
            "cmd": "ask.open", "args": {"title": "Local GUI ask", "style": "gui",
                                           "buttons": [{"id": "local", "label": "Local"}]},
        })
        assert not collision["ok"] and collision.get("error") == "ask already pending", collision
        pick_collision = raw_control_json(viewer_env, {
            "cmd": "pick.open", "args": {"items": [{"id": "local", "label": "Local"}]},
        })
        assert not pick_collision["ok"] and pick_collision.get("error") == "ask already pending", (
            pick_collision
        )
        assert named(viewer_app, "Remote GUI ask", role="frame"), (
            "a rejected local ask replaced the remote GUI ask"
        )
        activate(wait_for(lambda: named(gui_window, "Remote Accept", role="button"),
                          "viewer did not show the GUI ask button"))
        wait_for(lambda: raw_control_json(origin_env, {"cmd": "ask.result", "target": gui_ask["result"]["id"]})
                 .get("result", {}).get("ask", {}).get("result") == "answered",
                 "origin did not receive the GUI ask answer")
        transfer = os.path.join(origin_state, "transfer.html")
        with open(transfer, "w", encoding="utf-8") as page:
            page.write("<title>Remote transfer test</title>")
        offered_page = raw_control_json(origin_env, {
            "cmd": "session.overlay.open", "target": origin_id,
            "args": {"html": transfer, "javascript": True, "acceptFiles": True},
        })
        assert offered_page["ok"], offered_page
        wait_for(lambda: any(page.get("title") == "Remote transfer test" for page in viewer_session().get("htmlOverlays", [])),
                 "file-accepting page did not reach the viewer")
        closed = raw_control_json(origin_env, {"cmd": "session.overlay.close", "target": origin_id})
        assert closed["ok"], closed
        overlay_marker = os.path.join(origin_state, "remote-overlay.marker")
        overlay = raw_control_json(origin_env, {
            "cmd": "session.overlay.open", "target": origin_id,
            "args": {"command": "printf 'origin-job' > " + shlex.quote(overlay_marker),
                     "sizePercent": 60},
        })
        assert overlay["ok"], overlay
        wait_for(lambda: file_holds(overlay_marker, "origin-job"), "remote overlay job did not run on origin")
        wait_for(lambda: raw_control_json(origin_env, {
            "cmd": "session.overlay.result", "target": origin_id,
        }).get("result", {}).get("exitCode") == 0,
                 "origin did not receive the remote overlay exit code")
        typed_marker = os.path.join(origin_state, "follower-type.marker")
        typed = raw_control_json(origin_env, {
            "cmd": "session.type", "target": origin_id,
            "args": {"text": "printf 'daemon-typed' > " + shlex.quote(typed_marker) + "\n"},
        })
        assert typed["ok"], typed
        wait_for(lambda: file_holds(typed_marker, "daemon-typed"),
                 "origin could not type through its daemon while following")
        text_read = raw_control_json(origin_env, {
            "cmd": "session.text", "target": origin_id, "args": {"all": True},
        })
        assert text_read["ok"], text_read
        refused = raw_control_json(origin_env, {"cmd": "session.paste", "target": origin_id})
        assert not refused["ok"] and "covered" in refused["error"], refused

        def focus_origin():
            # Both windows are titled after the same session, so `focus_window`'s title match can pick the viewer.
            # A PID-only search must end its xdotool invocation: a following argument becomes its pattern.
            pid = str(origin_process.pid)

            def origin_active():
                found = subprocess.run(["xdotool", "search", "--onlyvisible", "--pid", pid],
                                       check=False, capture_output=True, text=True)
                for window in found.stdout.split():
                    subprocess.run(["xdotool", "windowactivate", window], check=False,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                active = subprocess.run(["xdotool", "getactivewindow", "getwindowpid"],
                                        check=False, capture_output=True, text=True)
                return active.returncode == 0 and active.stdout.strip() == pid

            assert poll(origin_active, timeout=5), "the origin window did not take X11 focus"
            time.sleep(0.5)

        def origin_zoomed_surface():
            return raw_control_json(origin_env, {"cmd": "tree"})["result"]["tree"].get("zoomedSurface")

        def origin_zoom(slot):
            zoomed = control_json(origin_env, "surface", "zoom", "show",
                                  "--target", f"surface:{origin_id}:{slot}", "--json")
            assert zoomed["ok"], zoomed
            expected = f"surface:{origin_id}:{slot}".lower()
            wait_for(lambda: (origin_zoomed_surface() or "").lower() == expected,
                     f"origin {slot} zoom did not engage")

        # Staged through the daemon, so only a Return that reaches the shell writes the marker.
        leak_marker = os.path.join(origin_state, "zoom-takeover.marker")
        staged = raw_control_json(origin_env, {
            "cmd": "session.type", "target": origin_id,
            "args": {"text": "printf zoom-key-leak > " + shlex.quote(leak_marker), "pane": "right"},
        })
        assert staged["ok"], staged
        wait_for(lambda: "zoom-key-leak" in (raw_control_json(origin_env, {
            "cmd": "session.text", "target": origin_id, "args": {"pane": "right", "all": True},
        }).get("result", {}).get("text") or ""), "the staged command did not reach the covered split")
        focus_origin()
        origin_zoom("left")
        origin_zoom("right")
        assert origin_lead("left") == "follower" and origin_lead("right") == "follower", (
            "zooming a covered pane changed its lead before any key"
        )
        subprocess.run(["xdotool", "keydown", "Return"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            wait_for(lambda: origin_lead("right") == "leader",
                     "a key on the zoomed covered split did not take its lead")
            # Keep autorepeat running past its delay once the split is uncovered.
            time.sleep(1.5)
        finally:
            released = subprocess.run(["xdotool", "keyup", "Return"], check=False,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        assert released.returncode == 0, "xdotool could not release Return; it is still held"
        assert origin_lead("left") == "follower", "the split's takeover moved the other pane's lead"
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert not os.path.exists(leak_marker), "the takeover key or a repeat reached the shell"
        unzoomed = control_json(origin_env, "surface", "zoom", "hide",
                                "--target", f"surface:{origin_id}:right", "--json")
        assert unzoomed["ok"], unzoomed
        wait_for(lambda: not origin_zoomed_surface(), "origin zoom did not exit")
        split_reclaimed = raw_control_json(viewer_env, {
            "cmd": "session.lead", "target": viewer_id, "args": {"pane": "right"},
        })
        assert split_reclaimed["ok"], split_reclaimed
        wait_for(lambda: origin_lead("right") == "follower", "viewer did not reclaim the split pane lead")
        cleared = raw_control_json(origin_env, {
            "cmd": "session.type", "target": origin_id, "args": {"text": "\x15", "pane": "right"},
        })
        assert cleared["ok"], cleared
        from atspi_pane_lead import verify_takeover_release_in_entry
        for palette in (False, True):
            verify_takeover_release_in_entry(origin_env, origin_app, origin_id, origin_lead, origin_zoom, palette=palette)
            assert raw_control_json(viewer_env, {
                "cmd": "session.lead", "target": viewer_id, "args": {"pane": "right"},
            })["ok"]
            wait_for(lambda: origin_lead("right") == "follower", "viewer did not reclaim the release probe split")
        activate(wait_for(lambda: named(origin_app, "Pane in use elsewhere · Take lead", role="button"),
                          "origin did not cover its follower pane"))
        wait_for(lambda: origin_lead() == "leader", "origin did not take back the pane lead")
        wait_for(lambda: viewer_session()["surfaces"][0].get("lead") == "follower",
                 "viewer did not become a follower")
        local_ask = raw_control_json(origin_env, {
            "cmd": "ask.open", "target": origin_id,
            "args": {"title": "Origin-led GUI ask", "style": "gui",
                     "buttons": [{"id": "local", "label": "Answer while leading"}]},
        })
        assert local_ask["ok"], local_ask
        local_window = wait_for(lambda: named(origin_app, "Origin-led GUI ask", role="frame"),
                                "origin did not show a session-wide ask while it leads a pane")
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert not named(viewer_app, "Origin-led GUI ask", role="frame"), (
            "an ask opened while the origin leads a pane reached the viewer"
        )
        assert not viewer_session().get("ask"), viewer_session()
        activate(wait_for(lambda: named(local_window, "Answer while leading", role="button"),
                          "origin did not show the local ask button"))
        wait_for(lambda: raw_control_json(origin_env, {"cmd": "ask.result", "target": local_ask["result"]["id"]})
                 .get("result", {}).get("ask", {}).get("result") == "answered",
                 "origin did not answer its local ask")
        reclaimed = raw_control_json(viewer_env, {"cmd": "session.lead", "target": viewer_id})
        assert reclaimed["ok"], reclaimed
        wait_for(lambda: viewer_session()["surfaces"][0].get("lead") == "leader",
                 "viewer did not reclaim the pane lead")
        swapped = raw_control_json(origin_env, {"cmd": "session.swap", "target": origin_id})
        assert swapped["ok"], swapped
        wait_for(lambda: viewer_session().get("hasSplit") is True and
                 viewer_session().get("presentation", {}).get("state") == "connected",
                 "viewer lost its split after origin swap")
        closed = raw_control_json(origin_env, {"cmd": "session.split.close", "target": origin_id})
        assert closed["ok"], closed
        wait_for(lambda: viewer_session().get("hasSplit") is None,
                 "viewer did not remove the origin's closed split")
        wait_for(lambda: origin_lead() == "follower", "the surviving origin pane did not report its follower role")
        handback = raw_control_json(origin_env, {
            "cmd": "ask.open", "target": origin_id,
            "args": {"title": "Returned GUI ask", "style": "gui",
                     "buttons": [{"id": "return", "label": "Answer at origin"}]},
        })
        assert handback["ok"], handback
        wait_for(lambda: viewer_session().get("ask", {}).get("id") == handback["result"]["id"],
                 "the returned GUI ask was not handed to the viewer")
        wait_for(lambda: named(viewer_app, "Returned GUI ask", role="frame"),
                 "viewer did not show the returned GUI ask window")
        stop(viewer_process)
        viewer_process = None
        returned_window = wait_for(lambda: named(origin_app, "Returned GUI ask", role="frame"),
                                   "origin did not take back the viewer's GUI ask")
        activate(wait_for(lambda: named(returned_window, "Answer at origin", role="button"),
                          "origin did not show the returned ask button"))
        wait_for(lambda: raw_control_json(origin_env, {
            "cmd": "ask.result", "target": handback["result"]["id"],
        }).get("result", {}).get("ask", {}).get("result") == "answered",
                 "origin did not retain the returned GUI ask answer")
        print("OK: remote presentation, overlay jobs, pane leadership, split layout, and ask handback")
    finally:
        if viewer_process is not None:
            stop(viewer_process)
        if origin_process is not None:
            if origin_id is not None and origin_process.poll() is None:
                raw_control_json(origin_env, {"cmd": "session.close", "target": origin_id})
            stop(origin_process)


def verify_control_hooks(env):
    """A Linux hooks.conf line receives a real control event from the running app."""
    process, _ = launch(env)
    try:
        tree = control_json(env, "tree", "--json")["result"]["tree"]
        session = tree["workspaces"][0]["sessions"][0]["id"]
        marker = os.path.join(env["AGTERM_STATE_DIR"], "hook.marker")
        config = os.path.join(env["AGTERM_STATE_DIR"], "config")
        os.makedirs(config, exist_ok=True)
        with open(os.path.join(config, "hooks.conf"), "w", encoding="utf-8") as destination:
            destination.write("on status printf '%s %s' \"$AGT_SESSION_ID\" "
                              "\"$AGT_EVENT_STATUS\" > " + shlex.quote(marker) + "\n")
        reloaded = raw_control_json(env, {"cmd": "hooks.reload"})
        assert reloaded["ok"] and reloaded["result"]["count"] == 0, reloaded
        status = raw_control_json(env, {
            "cmd": "session.status", "target": session, "args": {"status": "active"},
        })
        assert status["ok"], status
        wait_for(lambda: os.path.exists(marker), "status hook did not run")
        with open(marker, encoding="utf-8") as source:
            assert source.read() == session + " active"
        listed = raw_control_json(env, {"cmd": "hooks.list"})
        assert listed["ok"] and listed["result"]["hooks"]["hooks"], listed
        print("OK: hooks reload/list and status-event shell delivery")
    finally:
        stop(process)


def verify_surface_configuration_lifetimes(env):
    """Exercise libghostty-owned command, cwd, overlay, and restored initial-input buffers."""
    state = env["AGTERM_STATE_DIR"]
    runner = os.path.join(state, "surface-lifetime-probe.sh")
    with open(runner, "w", encoding="utf-8") as target:
        target.write(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$PWD\" > \"$1\"\n"
            "sleep 0.4\n"
        )
    os.chmod(runner, 0o755)
    command_cwd = os.path.join(state, "command-cwd")
    overlay_cwd = os.path.join(state, "overlay-cwd")
    os.makedirs(command_cwd)
    os.makedirs(overlay_cwd)
    command_marker = os.path.join(state, "command.marker")
    overlay_marker = os.path.join(state, "overlay.marker")
    full_overlay_marker = os.path.join(state, "overlay-full.marker")
    restore_marker = os.path.join(state, "restore.marker")
    url_marker = os.path.join(state, "url.marker")
    url_callback_marker = os.path.join(state, "url-callback.marker")
    url = "https://example.test/agterm/" + ("length-delimited-" * 10) + "end?q=one%20two#fragment"
    xdg_data = os.path.join(state, "xdg-data")
    xdg_config = os.path.join(state, "xdg-config")
    applications = os.path.join(xdg_data, "applications")
    os.makedirs(applications)
    os.makedirs(xdg_config)
    url_capture = os.path.join(state, "capture-url.sh")
    with open(url_capture, "w", encoding="utf-8") as target:
        target.write(f"#!/bin/sh\nprintf '%s' \"$1\" > {url_marker}\n")
    os.chmod(url_capture, 0o755)
    with open(os.path.join(applications, "agterm-url-test.desktop"), "w", encoding="utf-8") as target:
        target.write(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=agterm URL test\n"
            f"Exec={url_capture} %u\n"
            "MimeType=x-scheme-handler/https;\n"
            "NoDisplay=true\n"
        )
    with open(os.path.join(xdg_config, "mimeapps.list"), "w", encoding="utf-8") as target:
        target.write("[Default Applications]\nx-scheme-handler/https=agterm-url-test.desktop;\n")
    env["XDG_DATA_HOME"] = xdg_data
    env["XDG_CONFIG_HOME"] = xdg_config
    env["GTK_A11Y"] = "atspi"
    subprocess.run(["gio", "open", url], env=env, check=True)
    wait_for(lambda: os.path.exists(url_marker), "test URL handler did not register")
    os.remove(url_marker)

    process, _ = launch(env)
    try:
        window_id = next(item["id"] for item in window_list(env) if item["open"])
        initial = window_tree(env, window_id)["workspaces"][0]["sessions"][0]
        control_json(
            env, "session", "new", "--name", "surface-command", "--cwd", command_cwd,
            "--command", f"{runner} {command_marker}", "--window", window_id, "--json",
        )
        wait_for(lambda: os.path.exists(command_marker), "session --command did not run")
        with open(command_marker, encoding="utf-8") as source:
            assert source.read().strip() == command_cwd

        # --size-percent makes this the FLOATING overlay: a framed card added to the deck overlay and
        # clipped to its rounded corners (GTK_OVERFLOW_HIDDEN in syncOverlay). --follow selects the
        # target so that card is actually VISIBLE and therefore rendered — a hidden frame is skipped in
        # layout, so without it the rounded clip over the GL texture node never reaches GSK and this
        # exercises nothing beyond construction. --follow also makes `initial` (not the just-created
        # `surface-command`) the SELECTED session, which is what the snapshot below persists and the
        # restore leg re-launches into; the restore assertion is unaffected either way, because
        # reconcile() realizes a surface for EVERY session in the tree, so the restored foreground
        # command is delivered whether or not its session is the selected one. The assertions stay
        # exactly as they were: the overlay's program must still run in its own cwd, whichever variant
        # hosts it.
        control_json(
            env, "session", "overlay", "open", f"{runner} {overlay_marker}",
            "--cwd", overlay_cwd, "--size-percent", "60", "--follow",
            "--target", initial["id"], "--window", window_id, "--json",
        )
        wait_for(lambda: os.path.exists(overlay_marker), "overlay command did not run")
        with open(overlay_marker, encoding="utf-8") as source:
            assert source.read().strip() == overlay_cwd

        # The floating card is one of TWO overlay shapes, and this scenario is the suite's only
        # `session overlay open`, so the un-sized DEFAULT shape has to run here as well or it has no
        # coverage anywhere: it takes syncOverlay's other branch entirely — gtk_stack_add_named
        # "overlay" / set_visible_child_name, and on teardown set_visible_child_name back plus
        # gtk_stack_remove — none of which the framed branch touches. openOverlay refuses a second
        # overlay while one is open, so wait out the card's teardown first; the tree's `overlay` flag is
        # the read side of that close, and polling it (rather than sleeping) also proves the floating
        # teardown ran. Waiting for the second close then carries the stack teardown too.
        def overlay_open():
            tree = window_tree(env, window_id)
            node = next(item for workspace in tree["workspaces"] for item in workspace["sessions"]
                        if item["id"] == initial["id"])
            return bool(node.get("overlay"))

        wait_for(lambda: not overlay_open(), "floating overlay stayed open after its command exited")
        control_json(
            env, "session", "overlay", "open", f"{runner} {full_overlay_marker}",
            "--cwd", overlay_cwd, "--target", initial["id"], "--window", window_id, "--json",
        )
        wait_for(lambda: os.path.exists(full_overlay_marker), "full-pane overlay command did not run")
        with open(full_overlay_marker, encoding="utf-8") as source:
            assert source.read().strip() == overlay_cwd
        wait_for(lambda: not overlay_open(), "full-pane overlay stayed open after its command exited")
    finally:
        stop(process)

    snapshot_path = os.path.join(state, "windows", f"{window_id}.json")
    with open(snapshot_path, encoding="utf-8") as source:
        snapshot = json.load(source)
    restored = next(
        session for workspace in snapshot["workspaces"] for session in workspace["sessions"]
        if session["id"] == initial["id"]
    )
    restored["foregroundCommand"] = [runner, restore_marker]
    with open(snapshot_path, "w", encoding="utf-8") as target:
        json.dump(snapshot, target)
    with open(os.path.join(state, "settings.json"), "w", encoding="utf-8") as target:
        json.dump({"restoreRunningCommand": True}, target)
    env["AGTERM_ATSPI_OPEN_URL"] = url
    env["AGTERM_ATSPI_URL_CAPTURE"] = url_callback_marker

    process, _ = launch(env)
    try:
        wait_for(
            lambda: os.path.exists(restore_marker),
            "restored foreground command was not delivered through initial input",
        )
        with open(restore_marker, encoding="utf-8") as source:
            assert source.read().strip() == initial["cwd"]
        wait_for(
            lambda: os.path.exists(url_callback_marker),
            "runtime URL action did not reach the Linux launch boundary",
        )
        with open(url_callback_marker, encoding="utf-8") as source:
            assert source.read() == url, "libghostty URL callback was truncated or changed"
        wait_for(lambda: os.path.exists(url_marker), "runtime URL action did not reach the URL launcher")
        with open(url_marker, encoding="utf-8") as source:
            assert source.read() == url, "terminal hyperlink was truncated or changed"
        print("OK: libghostty buffers survive command/cwd/restore paths and exact URL launch")
    finally:
        stop(process)


def verify_surface_failure_diagnostics(env):
    """Injected creation and GL-context failures select local and display-wide presentation."""
    failure_env = dict(env, AGTERM_ATSPI_SURFACE_FAILURE="creation:quick")
    process, app = launch(failure_env)
    try:
        window_id = next(item["id"] for item in window_list(failure_env) if item["open"])
        initial_tree = window_tree(failure_env, window_id)
        session_id = initial_tree["workspaces"][0]["sessions"][0]["id"]

        control_json(failure_env, "quick", "show", "--json")
        wait_for(
            lambda: named_prefix(app, "Quick terminal failed to start."),
            "generic quick-surface failure did not expose its role-local diagnostic",
        )
        assert not named_prefix(app, "Terminal rendering needs OpenGL."), (
            "generic surface failure incorrectly used the display-wide GL diagnostic"
        )

        marker = "healthy-sibling-visible"
        typed = control_json(
            failure_env, "session", "type", f"printf '{marker}\\n'\n",
            "--target", session_id, "--window", window_id, "--json",
        )
        assert typed["ok"], f"healthy sibling rejected terminal input: {typed}"

        def healthy_sibling_text():
            try:
                response = control_json(
                    failure_env, "session", "text", "--lines", "10",
                    "--target", session_id, "--window", window_id, "--json",
                )
                return marker in response.get("result", {}).get("text", "")
            except (subprocess.CalledProcessError, KeyError, TypeError):
                return False

        wait_for(
            healthy_sibling_text,
            "healthy main terminal stopped rendering/read-back after the quick surface failed",
        )
        control_json(failure_env, "quick", "hide", "--json")
        wait_for(
            lambda: not named_prefix(app, "Quick terminal failed to start."),
            "role-local failure diagnostic remained visible after its quick host was hidden",
        )
        control_json(failure_env, "quick", "show", "--json")
        wait_for(
            lambda: named_prefix(app, "Quick terminal failed to start."),
            "role-local failure diagnostic did not return with its retained quick host",
        )
        print("OK: generic failure stays role-local and leaves a healthy sibling usable")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)

    gl_env = dict(env, AGTERM_ATSPI_SURFACE_FAILURE="gl-context:quick")
    process, app = launch(gl_env)
    try:
        control_json(gl_env, "quick", "show", "--json")
        wait_for(
            lambda: named_prefix(app, "Terminal rendering needs OpenGL."),
            "injected GtkGLArea context failure did not use the display-wide diagnostic",
        )
        assert not named_prefix(app, "Quick terminal failed to start."), (
            "proven GL context failure incorrectly used a generic role-local diagnostic"
        )
        print("OK: proven GL context failure keeps the display-wide diagnostic")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_sidebar_click_and_rename(env):
    """Session-row gestures without a claiming click gesture: click selects, typing reaches
    the terminal, and a name double-click enters inline rename.

    Selection is asserted through the accessible STATE_SELECTED on the row state sets: the
    list boxes run GTK_SELECTION_NONE with passive rows, so GTK's native selection machinery
    is off, and the selection choke point publishes GTK_ACCESSIBLE_STATE_SELECTED alongside
    the `agterm-selected` paint — AT-SPI observes exactly what the user sees. The control
    tree is consulted only for model effects (the active session). The rename entry is
    detected by its editable-text interface inside a sidebar row rather than by role name
    (it surfaces as a `text` role, not `edit-field`)."""
    process, app = launch(env)
    try:
        window_id = wait_for(
            lambda: next((item["id"] for item in window_list(env) if item["open"]), None),
            "initial window was not registered",
        )
        initial_session = window_tree(env, window_id)["workspaces"][0]["sessions"][0]["name"]
        wait_for(
            lambda: row_selected(app, initial_session),
            "the startup sidebar did not publish SELECTED on the active row",
        )
        control_json(env, "session", "rename", "row-one", "--window", window_id, "--json")
        control_json(env, "session", "new", "--name", "row-two", "--window", window_id, "--json")

        def active_name():
            sessions = window_tree(env, window_id)["workspaces"][0]["sessions"]
            return next((s["name"] for s in sessions if s.get("active")), None)

        wait_for(lambda: active_name() == "row-two", "the created session did not become active")
        wait_for(lambda: sidebar_session_row_label(app, "row-one"), "the row-one sidebar row is missing")
        wait_for(
            lambda: row_selected(app, "row-two") and row_deselected(app, "row-one"),
            "the sidebar sync did not publish SELECTED on the active row",
        )

        # Single click on a session row selects it on mouse-down (calibrates the click offset,
        # with the row's published SELECTED state as the success predicate).
        row_dy = calibrate_row_click(app, process.pid, "row-one")

        # Click a row then TYPE: the input must land in the clicked session's TERMINAL, never the
        # sidebar row (passive rows keep the revived list-box click gesture from moving keyboard
        # focus to the row). There is no control command that reads terminal contents, so the
        # typed command proves itself through a marker file.
        mouse_click(lambda: sidebar_session_row_label(app, "row-two"), process.pid, button="left", dy=row_dy)
        # A plain click leaves exactly ONE row carrying the published SELECTED state
        # (`row_deselected` pins row-one's existence, so the negative half cannot vacuously
        # pass on a vanished row).
        wait_for(
            lambda: row_selected(app, "row-two") and row_deselected(app, "row-one"),
            "clicking the row-two sidebar row did not move the published SELECTED state to it",
        )
        wait_for(
            lambda: active_name() == "row-two",
            "clicking the row-two sidebar row did not select it",
        )
        marker = os.path.join(env["AGTERM_STATE_DIR"], "sidebar-click-typing")
        type_x11_text(f"printf sidebar-typing > {shlex.quote(marker)}", process.pid)
        press_return(process.pid)
        wait_for(
            lambda: os.path.exists(marker),
            "typed input did not reach the clicked session's terminal",
        )
        with open(marker, encoding="utf-8") as source:
            assert source.read() == "sidebar-typing", (
                "post-click terminal command produced unexpected output"
            )

        # Double-click on a session NAME label enters inline rename: the label is replaced by a
        # focused editable entry seeded with the name.
        mouse_click(lambda: sidebar_session_row_label(app, "row-one"), process.pid, button="left",
                    count=2, dy=row_dy)

        def rename_entry():
            for row in collect(app, role="list item"):
                entry = editable_descendant(row)
                if entry:
                    return entry
            return None

        wait_for(
            lambda: rename_entry(),
            "double-clicking the session name did not open the inline rename entry",
        )

        # The renamed row (its label replaced by the entry) stays the SOLE published selection:
        # the double-click's first press selected it, and opening the entry swaps the label for an
        # entry inside the SAME row, which keeps the state.
        def rename_row_is_sole_selection():
            editing_row = next(
                (row for row in collect(app, role="list item") if editable_descendant(row)), None
            )
            other_row = sidebar_session_row(app, "row-two")
            try:
                return bool(
                    editing_row and other_row
                    and editing_row.get_state_set().contains(Atspi.StateType.SELECTED)
                    and not other_row.get_state_set().contains(Atspi.StateType.SELECTED)
                )
            except Exception:
                return False

        wait_for(
            rename_row_is_sole_selection,
            "AT-SPI selection did not follow the rename double-click",
        )
        # A SHIFT-click INSIDE the open rename entry is a normal extend-text-selection gesture:
        # the press/release handlers ignore the row being renamed, so the entry must survive it.
        # Shift makes the press MODIFIED, which without the guard applies the selection logic
        # immediately on press — grab_focus to the terminal, whose focus-leave commits the
        # rename mid-edit. (A PLAIN caret click cannot observe the guard: the renamed row is
        # always in the selection, so the press defers, and the entry claims the sequence.)
        # The click must PROVABLY land inside the entry or the survival assert is vacuous: the
        # entry opens select-all with the caret at the text's END, so a shift-click aimed into
        # the text's left half MOVES the caret — the landing proof. An aim miss onto dead row
        # space moves nothing and retries at the next probe, exactly like the sibling pointer
        # legs; the grid also probes two x-fractions because the entry's left padding can
        # swallow a click the vertical nudge alone would have landed.
        def caret_offset():
            entry = rename_entry()
            try:
                return entry.get_text_iface().get_caret_offset() if entry else None
            except Exception:
                return None

        for nudge, fraction in [(n, f) for n in NUDGE_DYS for f in (0.3, 0.2)]:
            before = caret_offset()
            if before is None:
                break   # entry already gone — the survival assert below reports it
            pointer_leg_step(
                lambda: mouse_click(lambda: rename_entry(), process.pid, button="left",
                                    dy=row_dy + nudge, modifier="shift", x_fraction=fraction),
                "the rename-entry shift-click aborted: the entry stopped resolving mid-retry")
            if poll(lambda: caret_offset() != before, timeout=2):
                break
        else:
            raise AssertionError(
                "the shift-click never provably landed inside the rename entry "
                "(the caret did not move at any probed offset)"
            )
        assert not poll(lambda: rename_entry() is None, timeout=0.8), (
            "a shift-click inside the rename entry dismissed it "
            "(the renamed-row press guard is gone)"
        )
        press_escape(process.pid)
        wait_for(
            lambda: rename_entry() is None and sidebar_session_row_label(app, "row-one"),
            "Escape did not cancel the inline rename back to the label",
        )
        wait_for(
            lambda: row_selected(app, "row-one") and row_deselected(app, "row-two"),
            "the rename did not preserve SELECTED on the active row",
        )

        # A collapsed workspace hides its list box, which drops its rows from the accessibility tree;
        # expanding it brings the same widgets back and must immediately restore SELECTED on the active
        # session without another click.
        tree = window_tree(env, window_id)
        workspace_id = tree["workspaces"][0]["id"]
        control_json(env, "workspace", "collapse", "--target", workspace_id,
                     "--window", window_id, "--json")
        wait_for(lambda: sidebar_session_row(app, "row-one") is None,
                 "collapsing the workspace did not remove its session rows")
        control_json(env, "workspace", "expand", "--target", workspace_id,
                     "--window", window_id, "--json")
        wait_for(
            lambda: row_selected(app, "row-one") and row_deselected(app, "row-two"),
            "expanding the workspace did not restore SELECTED on the active row",
        )

        # Flagged working-set view inherits the same passive rows and click routing: a click on
        # a flagged row (its label carries the workspace breadcrumb) publishes SELECTED and
        # activates the session exactly as in tree mode.
        tree = window_tree(env, window_id)
        ws_name = tree["workspaces"][0]["name"]
        row_two_id = next(s["id"] for s in tree["workspaces"][0]["sessions"]
                          if s["name"] == "row-two")
        control_json(env, "session", "flag", "on", "--target", row_two_id,
                     "--window", window_id, "--json")
        control_json(env, "sidebar", "mode", "flagged", "--json")
        flagged_label = f"row-two  —  {ws_name}"
        wait_for(lambda: sidebar_session_row_label(app, flagged_label),
                 "the flagged view did not show the flagged row's breadcrumb label")
        for nudge in NUDGE_DYS:
            pointer_leg_step(
                lambda: mouse_click(lambda: sidebar_session_row_label(app, flagged_label),
                                    process.pid, button="left", dy=row_dy + nudge),
                "clicking the flagged-view row aborted: the row stopped resolving mid-retry")
            if poll(lambda: active_name() == "row-two" and row_selected(app, flagged_label),
                    timeout=3):
                break
        else:
            raise AssertionError("clicking the flagged-view row never selected its session")
        print("OK: sidebar click selects, typing reaches the terminal, double-click renames, "
              "and the flagged view selects on click")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_sidebar_session_drag(env):
    """Synthesized press-move-release drags reorder sessions through the y-midpoint drop slot.

    Leg 1 drops `drag-one` on the LAST row's bottom half (insert after -> append); leg 2 drops
    it back on the FIRST row's top half — the slot the old `SidebarDrop.onItemIndex` redirect
    made unreachable. Leg 3 drops it on ANOTHER workspace's session row (top half — precise
    cross-workspace placement); leg 4 drops a session on that workspace's HEADER (append
    semantics, `handleSessionToWorkspace`). Order is asserted over the CONTROL tree — drop
    order is a model effect; the published accessible selection is covered by the click and
    multiselect scenarios. An aim miss (the AT-SPI extents offset can push the pointer into a
    neighbouring row, the workspace header, or a section gap) either leaves the tree unchanged
    or lands wrong; the latter is restored to the leg's base distribution over the control
    channel before the retry at a nudged offset, so a miss never cascades — while a drag that
    can never produce the expected placement still fails the leg.
    """
    process, app = launch(env)
    try:
        window_id = wait_for(
            lambda: next((item["id"] for item in window_list(env) if item["open"]), None),
            "initial window was not registered",
        )
        control_json(env, "workspace", "rename", "ws-src", "--json")
        control_json(env, "session", "rename", "drag-one", "--window", window_id, "--json")
        control_json(env, "session", "new", "--name", "drag-two", "--window", window_id, "--json")
        control_json(env, "session", "new", "--name", "drag-three", "--window", window_id, "--json")

        def workspaces():
            return window_tree(env, window_id)["workspaces"]

        def distribution():
            return {w["name"]: [s["name"] for s in w["sessions"]] for w in workspaces()
                    if not w.get("root") or w["sessions"]}

        def session_id_of(name):
            session_id = next((s["id"] for w in workspaces() for s in w["sessions"]
                               if s["name"] == name), None)
            assert session_id is not None, (
                f"session {name} vanished from the control tree while restoring a drag retry"
            )
            return session_id

        wait_for(lambda: distribution() == {"ws-src": ["drag-one", "drag-two", "drag-three"]},
                 "the created sessions did not settle into their creation order")
        wait_for(lambda: sidebar_session_row_label(app, "drag-one"),
                 "the drag-one sidebar row is missing")

        # Calibrate the extents offset with a plain click before any drag (the same
        # STATE_SELECTED probe as the sidebar-click-rename scenario; dy=0 first so
        # exact-extents hosts are unaffected).
        row_dy = calibrate_row_click(app, process.pid, "drag-one")

        def restore(base):
            # Move every strayed session back to its home workspace, then rebuild each
            # workspace's order with bottom-moves (bottom-moving every session in the desired
            # order rebuilds exactly that order, so multi-session workspaces restore too).
            # A miss in a row's middle band nests the dragged session as a companion, which a
            # bottom-move only reorders among its siblings, so promote it first.
            for ws_name, session_names in base.items():
                ws_id = next(w["id"] for w in workspaces() if w["name"] == ws_name)
                for w in workspaces():
                    for s in w["sessions"]:
                        if s.get("parent") and s["name"] in session_names:
                            control_json(env, "session", "move", "--top-level", ws_id,
                                         "--target", s["id"], "--json")
            for ws_name, session_names in base.items():
                ws_id = next((w["id"] for w in workspaces() if w["name"] == ws_name), None)
                assert ws_id is not None, (
                    f"workspace {ws_name} vanished while restoring a drag retry"
                )
                for name in session_names:
                    if name not in distribution().get(ws_name, []):
                        control_json(env, "session", "move", ws_id,
                                     "--target", session_id_of(name), "--json")
            for session_names in base.values():
                for name in session_names:
                    control_json(env, "session", "move", "--to", "bottom",
                                 "--target", session_id_of(name), "--json")
            wait_for(lambda: distribution() == base,
                     "restoring the session distribution for a retry failed")

        def drag_leg(source, target_provider, fraction, expected, label):
            for nudge in NUDGE_DYS:
                base = distribution()
                pointer_leg_step(
                    lambda: mouse_drag(lambda: sidebar_session_row_label(app, source),
                                       target_provider, process.pid,
                                       target_fraction=fraction, dy=row_dy + nudge),
                    f"{label}: a drag endpoint stopped resolving mid-retry")
                poll(lambda: distribution() != base, timeout=4)
                if distribution() == expected:
                    return
                if distribution() != base:
                    restore(base)
            raise AssertionError(f"{label} never produced the distribution {expected}")

        def row_provider(name):
            return lambda: sidebar_session_row_label(app, name)

        drag_leg("drag-one", row_provider("drag-three"), 0.75,
                 {"ws-src": ["drag-two", "drag-three", "drag-one"]},
                 "dropping drag-one on drag-three's bottom half")
        drag_leg("drag-one", row_provider("drag-two"), 0.25,
                 {"ws-src": ["drag-one", "drag-two", "drag-three"]},
                 "dropping drag-one on the first row's top half")

        # A second workspace for the cross-workspace legs (`workspace new` creates it EMPTY,
        # so the anchor session is created into it by name) — a stably-named row makes the
        # leg's expected placement addressable.
        control_json(env, "workspace", "new", "ws-dest", "--json")
        control_json(env, "session", "new", "--name", "drop-anchor",
                     "--workspace-name", "ws-dest", "--window", window_id, "--json")
        wait_for(lambda: distribution().get("ws-dest") == ["drop-anchor"],
                 "the drop-anchor session did not appear in ws-dest")
        wait_for(lambda: sidebar_session_row_label(app, "drop-anchor"),
                 "the drop-anchor sidebar row is missing")

        drag_leg("drag-one", row_provider("drop-anchor"), 0.25,
                 {"ws-src": ["drag-two", "drag-three"],
                  "ws-dest": ["drag-one", "drop-anchor"]},
                 "dropping drag-one on another workspace's row top half")
        drag_leg("drag-two", lambda: named(app, "ws-dest", role="label"), 0.5,
                 {"ws-src": ["drag-three"],
                  "ws-dest": ["drag-one", "drop-anchor", "drag-two"]},
                 "dropping drag-two on the ws-dest workspace header (append)")
        print("OK: session drags reorder through the y-midpoint slot "
              "(append, first slot, cross-workspace row, header append)")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_sidebar_workspace_drag(env):
    """Drag a workspace header onto the other's bottom half (the reported "drag A to last"
    repro that the old raw-index slot silently dropped as a no-op), then back onto its TOP
    half — both directions of the y-midpoint slot through the real GTK glue.

    Workspace order is asserted over the CONTROL tree. With two workspaces each drop can only
    succeed or no-op, so retries walk the dy offsets; the one hazardous aim miss — the press
    landing on a session row instead of the header, which the header's append semantics turn
    into a SESSION moving between workspaces — is detected by comparing the per-workspace
    session-id lists and repaired over the control channel before the retry. The repair's
    order check relies on each workspace holding AT MOST one session (a cross-workspace
    append cannot break within-workspace order); a multi-session variant would need
    order-restoring moves on top of the append.
    """
    process, app = launch(env)
    try:
        window_id = wait_for(
            lambda: next((item["id"] for item in window_list(env) if item["open"]), None),
            "initial window was not registered",
        )
        control_json(env, "workspace", "rename", "ws-alpha", "--json")
        control_json(env, "workspace", "new", "ws-beta", "--json")

        def workspaces():
            return window_tree(env, window_id)["workspaces"]

        def ws_names():
            return [w["name"] for w in workspaces() if not w.get("root")]

        def distribution():
            return {w["name"]: [s["id"] for s in w["sessions"]] for w in workspaces()}

        def header_label(name):
            # Workspace headers are plain boxes, not list rows; the name label is the only
            # accessible carrying the workspace name (the title bar shows the SESSION name).
            return named(app, name, role="label")

        wait_for(lambda: ws_names() == ["ws-alpha", "ws-beta"], "the workspaces did not settle")
        wait_for(lambda: header_label("ws-alpha") and header_label("ws-beta"),
                 "the workspace header labels are missing from the sidebar")

        base_distribution = distribution()

        def repair_strayed():
            strayed = distribution()
            if strayed == base_distribution:
                return
            for ws_name, ids in base_distribution.items():
                # next(..., None) + assert, not a bare next(): an uncaught StopIteration
                # would abort with no tree dump.
                ws_id = next((w["id"] for w in workspaces() if w["name"] == ws_name), None)
                assert ws_id is not None, (
                    f"workspace {ws_name} vanished after an aim miss — cannot repair the "
                    "strayed session"
                )
                for session_id in ids:
                    if session_id not in strayed.get(ws_name, []):
                        control_json(env, "session", "move", ws_id,
                                     "--target", session_id, "--json")
            wait_for(lambda: distribution() == base_distribution,
                     "restoring the strayed session for a retry failed")

        def header_drag_leg(source, target, fraction, expected, label):
            for dy in ABSOLUTE_DYS:
                pointer_leg_step(
                    lambda: mouse_drag(lambda: header_label(source),
                                       lambda: header_label(target),
                                       process.pid, target_fraction=fraction, dy=dy),
                    f"{label}: a header stopped resolving mid-retry")
                if poll(lambda: ws_names() == expected, timeout=4):
                    assert distribution() == base_distribution, (
                        "the workspace drag moved a session between workspaces"
                    )
                    return
                repair_strayed()
            raise AssertionError(f"{label} never reordered the workspaces to {expected}")

        header_drag_leg("ws-alpha", "ws-beta", 0.75, ["ws-beta", "ws-alpha"],
                        "dragging ws-alpha onto ws-beta's bottom half")
        header_drag_leg("ws-alpha", "ws-beta", 0.25, ["ws-alpha", "ws-beta"],
                        "dragging ws-alpha back onto ws-beta's top half")
        print("OK: workspace header drags reorder through both halves of the y-midpoint slot")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_sidebar_multiselect_collapse(env):
    """Shift-click builds a selection block on PRESS, a plain press inside the block changes
    nothing until release (the deferred collapse), a ctrl-click toggles a member out on press,
    and a drag of a selected row moves the whole block — onto a session row AND onto a
    workspace header (the header append must expand the same block, not just the pressed row).

    The selection block is observed directly through the accessible STATE_SELECTED the
    choke point publishes on every member row: all members mid-block, the whole block still
    published mid-hold, and the collapse to the single clicked row after release. The control
    tree supplies the model effects — the ACTIVE session (a click makes the clicked row
    active; a deferred press leaves it alone until release) and the block drag's order (both
    selected sessions move together). The mid-hold probe of `mouse_press_probe_release` is
    what distinguishes "applied on press" from "deferred to release" — the split the GTK
    press/release glue exists for.
    """
    process, app = launch(env)
    try:
        window_id = wait_for(
            lambda: next((item["id"] for item in window_list(env) if item["open"]), None),
            "initial window was not registered",
        )
        control_json(env, "session", "rename", "pick-one", "--window", window_id, "--json")
        control_json(env, "session", "new", "--name", "pick-two", "--window", window_id, "--json")
        control_json(env, "session", "new", "--name", "pick-three", "--window", window_id, "--json")

        def sessions():
            return window_tree(env, window_id)["workspaces"][0]["sessions"]

        def names():
            return [s["name"] for s in sessions()]

        def active_name():
            return next((s["name"] for s in sessions() if s.get("active")), None)

        wait_for(lambda: names() == ["pick-one", "pick-two", "pick-three"],
                 "the created sessions did not settle into their creation order")
        wait_for(lambda: sidebar_session_row_label(app, "pick-one"),
                 "the pick-one sidebar row is missing")
        # Calibrate on a different row from the anchor. Re-clicking pick-one immediately after
        # calibration is classified as a double-click and correctly opens inline rename, which
        # would turn this multi-selection test into an accidental rename test.
        row_dy = calibrate_row_click(app, process.pid, "pick-two")

        def build_block(last, members):
            """Anchor on pick-one, then shift-click `last` to extend the block on PRESS.

            The block is observed two ways: the published STATE_SELECTED on EVERY member row
            (the a11y leg) and the active session over the control tree (the model leg — the
            shift-click makes `last` active)."""
            mouse_click(lambda: sidebar_session_row_label(app, "pick-one"), process.pid,
                        button="left", dy=row_dy)
            wait_for(lambda: active_name() == "pick-one", "anchoring the block on pick-one failed")
            wait_for(lambda: row_selected(app, "pick-one"),
                     "anchoring the block did not publish SELECTED on pick-one")
            for nudge in NUDGE_DYS:
                pointer_leg_step(
                    lambda: mouse_click(lambda: sidebar_session_row_label(app, last),
                                        process.pid, button="left", dy=row_dy + nudge,
                                        modifier="shift"),
                    f"shift-clicking {last} aborted: the row stopped resolving mid-retry")
                if poll(lambda: active_name() == last
                        and all(row_selected(app, member) for member in members), timeout=3):
                    return
            raise AssertionError(
                f"shift-clicking {last} never published SELECTED on the whole block {members}"
            )

        # Leg 1: a plain press INSIDE the block changes nothing while the button is down, and
        # the release collapses to the clicked row. A press that misses pick-two lands on a
        # row whose release-collapse leaves the active session elsewhere, so the outer loop
        # rebuilds the block and retries at a nudged offset.
        block = ("pick-one", "pick-two", "pick-three")

        def probe_mid_hold():
            time.sleep(0.6)   # give a wrongly-applied press time to reach the store
            return active_name(), tuple(m for m in block if row_selected(app, m))

        for nudge in NUDGE_DYS:
            build_block("pick-three", block)   # selection [one, two, three], active = pick-three
            held_active, held_selected = pointer_leg_step(
                lambda: mouse_press_probe_release(
                    lambda: sidebar_session_row_label(app, "pick-two"), process.pid,
                    probe_mid_hold, dy=row_dy + nudge),
                "the mid-hold press aborted: the row stopped resolving mid-retry")
            if poll(lambda: active_name() == "pick-two", timeout=3):
                assert held_active == "pick-three", (
                    "a plain press inside the multi-selection must change nothing until "
                    f"release, but the active session became {held_active!r} mid-hold "
                    "(sampled 0.6s after the press)"
                )
                assert held_selected == block, (
                    "a plain press inside the multi-selection must keep the whole block "
                    f"published as SELECTED until release, but mid-hold only {held_selected!r} "
                    "carried the state (sampled 0.6s after the press)"
                )
                # The release collapse narrows the published state to the clicked row alone
                # (`row_deselected` pins the other rows' existence, so the negative halves
                # cannot vacuously pass on vanished rows).
                wait_for(
                    lambda: row_selected(app, "pick-two")
                    and row_deselected(app, "pick-one")
                    and row_deselected(app, "pick-three"),
                    "the release collapse did not narrow the published SELECTED state to pick-two",
                )
                break
        else:
            raise AssertionError(
                "releasing a plain press inside the selection never collapsed to pick-two"
            )

        # Leg 2: a CTRL-click on a block member is a MODIFIED press — it applies on press and
        # toggles the member OUT (never the deferred collapse), leaving the rest of the block
        # published. Pins the control bit of the press-modifier mask end-to-end: without it a
        # ctrl-click inside the block would defer and the release would collapse to pick-two.
        for nudge in NUDGE_DYS:
            build_block("pick-three", block)   # selection [one, two, three], active = pick-three
            pointer_leg_step(
                lambda: mouse_click(lambda: sidebar_session_row_label(app, "pick-two"),
                                    process.pid, button="left", dy=row_dy + nudge,
                                    modifier="ctrl"),
                "ctrl-clicking pick-two aborted: the row stopped resolving mid-retry")
            if poll(lambda: row_deselected(app, "pick-two")
                    and row_selected(app, "pick-one") and row_selected(app, "pick-three"),
                    timeout=3):
                break
        else:
            raise AssertionError(
                "ctrl-clicking pick-two never toggled it out of the published selection block"
            )

        # Leg 3: the block survives a drag — press pick-one (inside the rebuilt [one, two]
        # block) and drop on pick-three's bottom half; both selected sessions move together,
        # preserving their visual order.
        base = ["pick-one", "pick-two", "pick-three"]
        expected = ["pick-three", "pick-one", "pick-two"]
        for nudge in NUDGE_DYS:
            build_block("pick-two", ("pick-one", "pick-two"))   # selection [one, two]
            pointer_leg_step(
                lambda: mouse_drag(lambda: sidebar_session_row_label(app, "pick-one"),
                                   lambda: sidebar_session_row_label(app, "pick-three"),
                                   process.pid, target_fraction=0.75, dy=row_dy + nudge),
                "the block drag aborted: a row stopped resolving mid-retry")
            poll(lambda: names() != base, timeout=4)
            if names() == expected:
                # The drop RE-ROOTS the dragged rows (a list-box remove + insert); GTK resets
                # SELECTED whenever it roots a row, so this leg pins the deferred re-publish the
                # move arms.
                wait_for(
                    lambda: row_selected(app, "pick-one") and row_selected(app, "pick-two")
                    and row_deselected(app, "pick-three"),
                    "AT-SPI lost the selected block while re-rooting the dragged rows",
                )
                break
            if names() != base:
                # A miss moved something else — rebuild the base order for the retry.
                for name in base:
                    session_id = next(s["id"] for s in sessions() if s["name"] == name)
                    control_json(env, "session", "move", "--to", "bottom",
                                 "--target", session_id, "--json")
                wait_for(lambda: names() == base,
                         "restoring the session order for a retry failed")
        else:
            raise AssertionError(
                "dragging a selected block never moved both sessions together"
            )

        # Leg 4: a workspace-HEADER drop carries the same block — rebuild the [one, two] block
        # and drop pick-one on the ws-dest header; BOTH sessions append in order. Without the
        # block expansion in `handleSessionToWorkspace` only the pressed row moves, which the
        # expected-distribution check turns into a failed leg.
        control_json(env, "workspace", "rename", "ws-home", "--json")
        control_json(env, "workspace", "new", "ws-dest", "--json")

        def distribution():
            return {w["name"]: [s["name"] for s in w["sessions"]]
                    for w in window_tree(env, window_id)["workspaces"] if not w.get("root") or w["sessions"]}

        def session_id_of(name):
            session_id = next((s["id"] for w in window_tree(env, window_id)["workspaces"]
                               for s in w["sessions"] if s["name"] == name), None)
            assert session_id is not None, (
                f"session {name} vanished while restoring a header-drop retry"
            )
            return session_id

        wait_for(lambda: named(app, "ws-dest", role="label"),
                 "the ws-dest workspace header is missing from the sidebar")
        header_base = {"ws-home": ["pick-three", "pick-one", "pick-two"], "ws-dest": []}
        header_expected = {"ws-home": ["pick-three"], "ws-dest": ["pick-one", "pick-two"]}
        wait_for(lambda: distribution() == header_base,
                 "the tree did not settle before the header block drop")

        # Nest the block on the parent, then promote it through the workspace header.
        # Both operations preserve the flat order here, so inspect the actual parent IDs.
        parent = session_id_of("pick-three")

        def grouped_under(identity):
            rows = sessions()
            return [item["name"] for item in rows] == expected and all(
                item.get("parent") == identity for item in rows[1:])

        for destination, identity in ((lambda: sidebar_session_row_label(app, "pick-three"), parent),
                                      (lambda: named(app, "ws-home", role="label"), None)):
            if not all(row_selected(app, name) for name in ("pick-one", "pick-two")):
                build_block("pick-two", ("pick-one", "pick-two"))
            mouse_drag(lambda: sidebar_session_row_label(app, "pick-one"), destination,
                       process.pid, target_fraction=0.5, dy=row_dy + 4)
            wait_for(lambda: grouped_under(identity), f"dragged rows did not move together under {identity}")
            # Allow GTK to reallocate the indented rows before targeting the next drag.
            time.sleep(0.5)

        def restore_header_base():
            ws_home_id = next((w["id"] for w in window_tree(env, window_id)["workspaces"]
                               if w["name"] == "ws-home"), None)
            assert ws_home_id is not None, "ws-home vanished while restoring a header-drop retry"
            for name in header_base["ws-home"]:
                if name not in distribution().get("ws-home", []):
                    control_json(env, "session", "move", ws_home_id,
                                 "--target", session_id_of(name), "--json")
            for name in header_base["ws-home"]:
                control_json(env, "session", "move", "--to", "bottom",
                             "--target", session_id_of(name), "--json")
            wait_for(lambda: distribution() == header_base,
                     "restoring the distribution for a header-drop retry failed")

        for nudge in NUDGE_DYS:
            build_block("pick-two", ("pick-one", "pick-two"))   # selection [one, two]
            pointer_leg_step(
                lambda: mouse_drag(lambda: sidebar_session_row_label(app, "pick-one"),
                                   lambda: named(app, "ws-dest", role="label"),
                                   process.pid, target_fraction=0.5, dy=row_dy + nudge),
                "the header block drag aborted: an endpoint stopped resolving mid-retry")
            poll(lambda: distribution() != header_base, timeout=4)
            if distribution() == header_expected:
                break
            if distribution() != header_base:
                restore_header_base()
        else:
            raise AssertionError(
                "dropping the selected block on the ws-dest header never moved both sessions"
            )
        print("OK: shift-click builds a block, a plain press defers its collapse to release, "
              "ctrl-click toggles a member out, and a block drag moves the whole block "
              "onto a row and onto a workspace header")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def sidebar_accessible_live(node, name=None):
    """Whether a captured sidebar accessible still stands for a LIVE widget.

    The incremental engine's discriminator: a full rebuild leaves every captured proxy defunct. The
    AT-SPI cache can still answer a stale read on one, so the check is three-legged — no DEFUNCT
    state, a parent that still owns it, and (when `name` is given) that label still resolving
    underneath. Every leg is wrapped: a read against a destroyed widget raises rather than answering,
    and for this predicate that is a `False`.
    """
    if node is None:
        return False
    try:
        if node.get_state_set().contains(Atspi.StateType.DEFUNCT):
            return False
        if node.get_parent() is None:
            return False
        return name is None or named(node, name, role="label") is not None
    except Exception:
        return False


def sidebar_row_name_order(app):
    """Every VISIBLE sidebar row's name label, in tree order.

    The name is the row's FIRST label: the status glyph and the unseen badge are labels too and both
    follow it in the row box. A collapsed workspace contributes nothing — GTK drops an invisible list
    box's whole subtree from the accessible tree.
    """
    order = []
    for row in collect(app, role="list item"):
        labels = [item.get_name() for item in descendants(row, role="label") if item.get_name()]
        if labels:
            order.append(labels[0])
    return order


def verify_sidebar_incremental(env):
    """Sidebar rows are keyed by id and updated IN PLACE: a model change touches its own row and
    leaves every other row and the workspace header alive.

    IDENTITY is the discriminator, not content — a rebuild leaves the captured proxies defunct, so
    every leg below reds on the pre-incremental engine. Content is asserted on the mutated row only.
    The three structural cases the diff still performs — a row move, a collapse/expand and the
    tree ↔ flagged switch — get their own legs; what becomes of a PROXY across those is GTK/AT-SPI
    behaviour this scenario measures and prints, never a contract it asserts.
    """
    process, app = launch(env)
    try:
        window_id = wait_for(
            lambda: next((item["id"] for item in window_list(env) if item["open"]), None),
            "initial window was not registered")

        def workspace():
            return window_tree(env, window_id)["workspaces"][0]

        def sessions():
            return workspace()["sessions"]

        def names():
            return [session["name"] for session in sessions()]

        # The first session keeps its auto basename: `displayName` follows an OSC title only while no
        # manual rename has won, which is what the title leg below needs.
        titled = wait_for(lambda: (names() or [None])[0],
                          "the launched session never reported a name")
        control_json(env, "session", "new", "--name", "inc-two", "--window", window_id, "--json")
        control_json(env, "session", "new", "--name", "inc-three", "--window", window_id, "--json")
        wait_for(lambda: names() == [titled, "inc-two", "inc-three"],
                 "the created sessions did not settle into their creation order")

        label = {"one": titled, "two": "inc-two", "three": "inc-three"}
        ident = {key: next(s["id"] for s in sessions() if s["name"] == label[key]) for key in label}
        for key in ("one", "two", "three"):
            wait_for(lambda key=key: sidebar_session_row(app, label[key]),
                     f"the {label[key]} sidebar row never appeared")
        rows = {key: sidebar_session_row(app, label[key]) for key in label}
        header = wait_for(lambda: named(app, "workspace 1", role="label"),
                          "the workspace header label never appeared").get_parent()

        def survived(step, order=("one", "two", "three")):
            for key in order:
                assert sidebar_accessible_live(rows[key], label[key]), (
                    f"{step} recreated the {label[key]} row — an in-place update must leave every "
                    "other row's accessible alive")
            assert sidebar_accessible_live(header, workspace()["name"]), (
                f"{step} recreated the workspace header")
            assert sidebar_row_name_order(app) == [label[key] for key in order], (
                f"{step} left the sidebar in row order {sidebar_row_name_order(app)}")

        def glyphed(key):
            return named(rows[key], "●", role="label") is not None

        # A status update grows the target row's glyph label and touches nothing else.
        control_json(env, "session", "status", "active", "--blink", "--target", ident["two"],
                     "--json")
        wait_for(lambda: glyphed("two"),
                 "session.status never added the status glyph to the inc-two row IN PLACE")
        survived("a session.status update")

        # A name change reaches the SAME label the row already owns. Driven over the socket rather than
        # by an OSC title from the session's own shell: `displayName` follows a title only while no
        # manual rename has won, but a shell that has not yet drawn its first prompt silently drops the
        # injected line, and nothing in the model says when that happened.
        control_json(env, "session", "rename", "inc-titled", "--target", ident["one"], "--json")
        wait_for(lambda: sidebar_session_row(app, "inc-titled"),
                 "the rename never reached the sidebar")
        assert sidebar_accessible_live(rows["one"], "inc-titled"), (
            "the new name landed in a NEW row — the first row was rebuilt instead of updated")
        label["one"] = "inc-titled"
        survived("a session rename over the control socket")

        # The unseen badge is a third label; the notified session must NOT be selected afterwards,
        # since `selectSession` zeroes `unseenCount`.
        control_json(env, "notify", "--title", "incremental", "badge", "--target", ident["three"],
                     "--window", window_id, "--json")
        wait_for(lambda: any((item.get_name() or "").strip() == "1"
                             for item in descendants(rows["three"], role="label")),
                 "notify never added the unseen badge to the inc-three row IN PLACE")
        survived("an unseen-badge bump")

        # The flag star is the row's second image (the leading terminal icon is the first).
        control_json(env, "session", "flag", "on", "--target", ident["two"], "--json")
        wait_for(lambda: len(descendants(rows["two"], role="image")) >= 2,
                 "session.flag never added the star image to the inc-two row IN PLACE")
        survived("a session.flag toggle")

        # The inline rename is the one per-row structural edit: the name label is swapped for an
        # entry inside the SAME row, survives unrelated churn, and swaps back on commit.
        row_dy = calibrate_row_click(app, process.pid, label["two"])
        mouse_click(lambda: sidebar_session_row_label(app, label["two"]), process.pid,
                    button="left", count=2, dy=row_dy)
        wait_for(lambda: editable_descendant(rows["two"]),
                 "double-clicking the inc-two name did not open an inline rename entry in its row")
        control_json(env, "session", "status", "blocked", "--target", ident["three"], "--json")
        wait_for(lambda: glyphed("three"),
                 "a status on another session never reached its row while a rename was in flight")
        assert editable_descendant(rows["two"]) is not None, (
            "an unrelated session.status destroyed the in-flight inline rename entry")
        type_x11_text("inc-renamed", process.pid)
        press_return(process.pid)
        wait_for(lambda: "inc-renamed" in names(), "the inline rename never committed to the model")
        wait_for(lambda: sidebar_accessible_live(rows["two"], "inc-renamed"),
                 "the committed rename did not land back in the SAME inc-two row")
        label["two"] = "inc-renamed"
        survived("an inline session rename commit")

        # The header takes the same swap, and `beginRename` reads the entry `makeNameWidget` sets.
        workspace_id = workspace()["id"]
        for dy in ABSOLUTE_DYS:
            mouse_click(lambda: named(app, workspace()["name"], role="label"), process.pid,
                        button="left", count=2, dy=dy)
            if poll(lambda: editable_descendant(header) is not None, timeout=2):
                break
            if workspace().get("collapsed"):
                control_json(env, "workspace", "expand", "--target", workspace_id, "--json")
                wait_for(lambda: not workspace().get("collapsed"),
                         "a missed header double-click collapsed the workspace for good")
        assert editable_descendant(header) is not None, (
            "double-clicking the workspace name never opened its inline rename entry")
        type_x11_text("inc-workspace", process.pid)
        press_return(process.pid)
        wait_for(lambda: workspace()["name"] == "inc-workspace",
                 "the workspace rename never committed to the model")
        wait_for(lambda: sidebar_accessible_live(header, "inc-workspace"),
                 "the committed workspace rename did not land back in the SAME header")
        survived("an inline workspace rename commit")

        # The add-session button is built once and updated in place like everything else, so the rename
        # above owes it a new tooltip — the button is otherwise left naming a workspace that is gone.
        wait_for(lambda: named(app, "New Session in inc-workspace", role="button"),
                 "the workspace rename never reached the add-session button's tooltip")

        # Only a structural op owes the context menu a dismissal, so an in-place update must leave it
        # standing.
        # The calibrated offset goes first: where the extents sit a row-fraction above the pixels, the
        # blind dy=0 probe opens the row ABOVE's menu, and every later probe lands on that popover.
        def menu_on_three():
            return actionable(app, "Flag") and any(
                s["name"] == label["three"] and s["active"] for s in sessions())
        for dy in (row_dy, *(d for d in ABSOLUTE_DYS if d != row_dy)):
            right_click(lambda: sidebar_session_row_label(app, label["three"]), process.pid, dy=dy)
            if poll(menu_on_three, timeout=1):
                break
            if actionable(app, "Close Session"):
                press_escape(process.pid)
                wait_for(lambda: not actionable(app, "Close Session"), "a stray context menu never closed")
        assert menu_on_three(), "the sidebar row context menu did not open"
        control_json(env, "session", "status", "completed", "--target", ident["one"], "--json")
        wait_for(lambda: glyphed("one"),
                 "the status on the first row never landed while a context menu was open")
        assert actionable(app, "Flag"), "an in-place row update dismissed the open context menu"
        press_escape(process.pid)
        wait_for(lambda: actionable(app, "Flag") is None, "Escape did not dismiss the context menu")
        survived("an update with a context menu open")

        # A one-row move re-inserts only the moved row; the others keep their proxies. The moved
        # row's own proxy is re-rooted by a remove + insert, whose AT-SPI effect is measured.
        control_json(env, "session", "move", "--to", "top", "--target", ident["three"], "--json")
        wait_for(lambda: sidebar_row_name_order(app)
                 == [label[key] for key in ("three", "one", "two")],
                 "session.move --to top never settled the sidebar into the moved order")
        for key in ("one", "two"):
            assert sidebar_accessible_live(rows[key], label[key]), (
                f"moving another row recreated the {label[key]} row")
        moved_proxy_survived = sidebar_accessible_live(rows["three"], label["three"])
        control_json(env, "session", "move", "--to", "bottom", "--target", ident["three"], "--json")
        wait_for(lambda: sidebar_row_name_order(app)
                 == [label[key] for key in ("one", "two", "three")],
                 "moving the row back never restored the sidebar order")
        rows["three"] = sidebar_session_row(app, label["three"])
        survived("a one-row move")

        # A collapsed workspace keeps its rows' widgets, so a status posted while it is collapsed is
        # an ordinary in-place update that becomes visible on expansion.
        control_json(env, "session", "status", "idle", "--target", ident["two"], "--json")
        wait_for(lambda: not glyphed("two"),
                 "clearing the status never removed the inc-two glyph, so the collapsed leg below "
                 "would assert nothing")
        control_json(env, "workspace", "collapse", "--target", workspace_id, "--json")
        wait_for(lambda: sidebar_row_name_order(app) == [],
                 "collapsing the workspace did not drop its rows from the accessible tree")
        control_json(env, "session", "status", "active", "--target", ident["two"], "--json")
        control_json(env, "workspace", "expand", "--target", workspace_id, "--json")
        wait_for(lambda: sidebar_row_name_order(app)
                 == [label[key] for key in ("one", "two", "three")],
                 "expanding the workspace did not bring its rows back")
        assert sidebar_accessible_live(rows["two"], label["two"]), (
            "collapsing and expanding destroyed the row widgets — a collapse must only hide the "
            "list box, or a status posted while collapsed has nowhere to land")
        assert sidebar_accessible_live(header, workspace()["name"]), (
            "collapsing and expanding recreated the header")
        assert glyphed("two"), (
            "the status posted while the workspace was collapsed never reached its hidden row")

        # ...but a RENAME asked for while the workspace is collapsed is declined instead: the entry the
        # sync would build lives in that hidden list box, where no activate, focus-leave or Escape can
        # ever reach it, so starting one there pins `renaming` — and with it the deferred-refresh gate —
        # for the rest of the session. Driven from the palette because Linux binds no rename chord.
        control_json(env, "session", "select", "--target", ident["two"], "--json")
        control_json(env, "workspace", "collapse", "--target", workspace_id, "--json")
        wait_for(lambda: sidebar_row_name_order(app) == [],
                 "collapsing the workspace a second time did not drop its rows")
        run_palette_action(app, process.pid, None, "Rename Session")
        control_json(env, "workspace", "expand", "--target", workspace_id, "--json")
        wait_for(lambda: sidebar_row_name_order(app)
                 == [label[key] for key in ("one", "two", "three")],
                 "expanding the workspace after the declined rename did not bring its rows back")
        assert editable_descendant(rows["two"]) is None, (
            "a rename started while the workspace was collapsed left a rename entry on the hidden row "
            "— nothing can commit or cancel it, so the sidebar stays in an interaction forever")
        # The declined gesture left no state behind: the same rename opens once the row is back.
        run_palette_action(app, process.pid, None, "Rename Session")
        wait_for(lambda: editable_descendant(rows["two"]),
                 "the rename declined while collapsed left the state stuck — asking again on the "
                 "visible row opened no entry")
        press_escape(process.pid)
        wait_for(lambda: editable_descendant(rows["two"]) is None,
                 "Escape did not close the inline rename entry")
        survived("a rename declined while the workspace was collapsed")

        # An auto-reset glyph is cleared by VISITING the session, and only a content sync takes it off
        # the row: selecting through a click used to bypass the sidebar entirely.
        control_json(env, "session", "status", "completed", "--auto-reset", "--target",
                     ident["three"], "--json")
        wait_for(lambda: glyphed("three"), "the auto-reset status never reached the inc-three row")
        mouse_click(lambda: sidebar_session_row_label(app, label["three"]), process.pid,
                    button="left", dy=row_dy)
        wait_for(lambda: not glyphed("three"),
                 "clicking the row cleared the auto-reset indicator in the model but left the glyph "
                 "on the row")
        survived("an auto-reset glyph cleared by a row click")
        rows = {key: sidebar_session_row(app, label[key]) for key in label}

        # The mode switch is the full rebuild the planner still emits: every row is a new widget, and
        # the only contract is that they resolve again by name.
        control_json(env, "session", "flag", "on", "--target", ident["one"], "--json")
        control_json(env, "sidebar", "mode", "flagged", "--json")
        wait_for(lambda: sorted(name.split("  —  ")[0] for name in sidebar_row_name_order(app))
                 == sorted([label["one"], label["two"]]),
                 "flagged mode never rendered exactly the two flagged rows")
        control_json(env, "sidebar", "mode", "tree", "--json")
        wait_for(lambda: sidebar_row_name_order(app)
                 == [label[key] for key in ("one", "two", "three")],
                 "switching back to tree mode did not restore the rows")

        print("OK: sidebar rows and headers update in place across status, name, badge, flag, "
              "rename, reorder, collapse (which declines an unreachable rename) and an auto-reset click "
              f"(measured: a moved row's proxy survives = {moved_proxy_survived})")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_sidebar_row_height_follows_font_size(env):
    """Sidebar rows must follow the sidebar font size instead of Adwaita's 36px navigation-sidebar pin."""
    settings_path = os.path.join(env["AGTERM_STATE_DIR"], "settings.json")

    def sample_row_height(app):
        # Preferences AdwActionRows carry the same `list item` role, so this scenario's single-session
        # state is what pins the measurement to the sidebar row; an extra row means something else
        # opened and the reading would be meaningless, so that case ASSERTS (naming the count) instead
        # of polling, which would otherwise surface 12s later as a generic timeout. Extents are read in
        # WINDOW coordinates because SCREEN reports a 0,0 origin under Wayland. A row is published to
        # the accessibility tree before its first allocate and reports height 0, so an implausible
        # sample returns None and lets the caller poll; the 20px gate sits deliberately BELOW the
        # smallest CSS floor this scenario can reach (24px at 9pt) so an override that never applied
        # fails loudly in the band assertion rather than as "never reported a settled height".
        rows = collect(app, role="list item")
        if not rows:
            return None
        assert len(rows) == 1, f"expected exactly one sidebar row, found {len(rows)} list items"
        try:
            component = rows[0].get_component_iface()
            if component is None:
                return None
            height = component.get_extents(Atspi.CoordType.WINDOW).height
        except Exception:
            return None
        return height if height >= 20 else None

    def settled_row_height(app):
        first = sample_row_height(app)
        if first is None:
            return None
        time.sleep(0.1)
        return first if sample_row_height(app) == first else None

    def measure(font_size, label, check):
        if font_size is not None:
            # Merge rather than clobber, so a future first-run settings write is not silently reset and
            # this keeps measuring a font-size change against otherwise unchanged state.
            settings = {}
            if os.path.exists(settings_path):
                with open(settings_path, encoding="utf-8") as source:
                    settings = json.load(source)
            settings["sidebarFontSize"] = font_size
            with open(settings_path, "w", encoding="utf-8") as destination:
                json.dump(settings, destination)
        process, app = launch(env)
        try:
            height = wait_for(
                lambda: settled_row_height(app),
                f"the sidebar row never reported a settled height {label}",
            )
            check(height)
            return height
        except AssertionError:
            describe_tree(app)
            raise
        finally:
            stop(process)

    def default_band(height):
        # Triage: a height at or near 36 means the emitted CSS override never applied at all - the theme
        # pin makes anything under 36 unreachable without it.
        assert 28 <= height < 36, (
            f"default sidebar row height {height}px left the 28px floor .. 36px Adwaita pin band"
        )

    def dense_band(height):
        # Only the CSS floor is asserted upward: the exact height is host font metrics (Cantarell here,
        # whatever fontconfig picks in the CI container), and the densification claim is carried by the
        # comparison against the default row rather than by a hand-tuned pixel cap.
        assert height >= 24, f"9pt sidebar row height {height}px sank below the 24px floor"
        assert height < default_height, (
            f"9pt rows ({height}px) did not densify below the default rows ({default_height}px)"
        )

    def large_band(height):
        # min-height is a FLOOR, not a cap: 20pt text must grow the row past both its own floor and the
        # default row instead of being clipped to a fixed height.
        assert height >= 35, f"20pt sidebar row height {height}px sank below the 35px floor"
        assert height > default_height, (
            f"20pt rows ({height}px) did not grow past the default rows ({default_height}px)"
        )

    # The two comparison bands read `default_height`, so the passes must stay in this order.
    default_height = measure(None, "at the default sidebar font size", default_band)
    small_height = measure(9, "at the 9pt sidebar font size", dense_band)
    large_height = measure(20, "at the 20pt sidebar font size", large_band)
    print(
        "OK: sidebar row height follows the sidebar font size "
        f"({default_height}px default -> {small_height}px at 9pt -> {large_height}px at 20pt)"
    )


# How far past the sidebar column's right edge a row part may sit — and how far the column itself may
# grow — before it counts as a regression. THEME-INSET tolerance, not a fudge factor: AT-SPI extents
# include a widget's own CSS margin and padding, and a trailing widget's inset from the scroller's
# content edge varies by libadwaita version, so shrinking this back to 1 fails on some hosts for a clip
# nobody can see. It costs no discriminating power: with the fix backed out one leg at a time the
# tree-row name lands 426px past the column's right edge, the flagged breadcrumb 771px and the unwrapped
# hint 114px, so nothing real lands in the 1..8 band.
SIDEBAR_EDGE_SLACK = 8


def window_extents(node):
    """Window-relative extents for an accessible, or None while it is still unallocated.

    WINDOW and never SCREEN: Wayland withholds global coordinates from AT-SPI, so SCREEN reports a 0,0
    origin. Returning None for the empty box GTK publishes before a node's first allocate lets `wait_for`
    keep polling instead of asserting on a placeholder.

    ⚠️ A NEGATIVE ORIGIN is NORMAL, never "not yet allocated" — WINDOW coordinates start inside the CSD
    border. Every caller is origin-relative, so do not add an `x < 0` guard here.
    """
    try:
        component = node.get_component_iface()
        if not component:
            return None
        bounds = component.get_extents(Atspi.CoordType.WINDOW)
    except Exception:
        return None
    return bounds if bounds.width > 1 and bounds.height > 1 else None


def sidebar_column(app):
    """The sidebar column's own window-relative box, or None while it is still unallocated.

    The `GtkScrolledWindow` IS the column: it is the clipping boundary, so its allocation tracks the
    paned position rather than the overflowing content — unlike the viewport, content box, list box and
    row parent box BELOW it, which inherit the overflow under the bug and would make containment
    vacuously true. It is the LEFTMOST scrolled window in the tree, and both edges come from it because
    the CSD inset means the left edge is not reliably 0.
    """
    boxes = [box for node in collect(app, role="scroll pane") if (box := window_extents(node))]
    return min(boxes, key=lambda box: box.x) if boxes else None


def sidebar_settled_label(app, prefix):
    """The box of the first label whose name starts with `prefix` and that reports a real extent."""
    for candidate in collect(app, role="label"):
        if (candidate.get_name() or "").startswith(prefix) and (box := window_extents(candidate)):
            return box
    return None


def sidebar_fits(app, box, description, column=None):
    """CONTAINMENT: fails when `box` sticks out past the sidebar column's right edge.

    `column` defaults to a fresh read and must never be hoisted ACROSS the scenario's steps — each goes
    through a sidebar sync, so a limit captured once would be stale for the rest. Callers measuring
    several parts of ONE row pass the column they resolved for it (see `sidebar_row_parts_fit`).

    ⚠️ Half the gate on any site — `sidebar_does_not_widen` is the other half.
    """
    if column is None:
        column = wait_for(lambda: sidebar_column(app), "the sidebar column never allocated")
    limit = column.x + column.width
    edge = box.x + box.width
    assert edge <= limit + SIDEBAR_EDGE_SLACK, (
        f"{description} is pushed past the {column.width}px sidebar column (right edge {limit}px): "
        f"x={box.x} width={box.width} right={edge} — a sidebar label lost its PANGO_ELLIPSIZE_END (or a "
        "new row builder never set one), so it reports its whole text as its minimum width")


def sidebar_does_not_widen(app, baseline, description):
    """NO GROWTH: fails when the sidebar column had to grow to hold `description`.

    Never redundant with `sidebar_fits`: containment is the load-bearing half while the sidebar's minimum
    stays pinned independent of its rows, and goes quiet the moment that minimum follows them instead,
    because every part then sits inside the widened column.

    Asserting no width of its own is what makes this independent of the host font family and text
    scaling: a part that truncates correctly reports a minimum FAR narrower than the decorated row that
    already sized the column, so it cannot move that column at any font size.

    `baseline` must be an EARLIER column read, never a re-read: re-reading it after the offending text
    appeared would measure the regression against itself.
    """
    column = wait_for(lambda: sidebar_column(app), "the sidebar column never allocated")
    assert column.width <= baseline + SIDEBAR_EDGE_SLACK, (
        f"the sidebar column GREW from {baseline}px to {column.width}px when {description} appeared — "
        "correctly truncated it is narrower than the decorated row that already sized the column and "
        "cannot move it, so this is a sidebar label reporting its whole text as its minimum width (a "
        "lost PANGO_ELLIPSIZE_END on a user-text label, or a lost wrap on the fixed hint)")


def sidebar_row_settled(app, carrying=None, images=0, labels=0):
    """The settled sidebar row PROVABLY the one under test, or None while it is not in the tree yet.

    Never merely "the first list item reporting an extent": the sidebar is refreshed ASYNCHRONOUSLY
    while the model state flips as soon as the control call returns, so a not-yet-decorated row — and,
    across a forced rebuild, a stale accessible from before it — both report an extent, and either
    would satisfy every assertion downstream against the wrong row. `carrying` pins the row's TEXT,
    `images`/`labels` its DECORATIONS; rows are SEARCHED, not indexed, so a stale sibling is skipped
    rather than measured.
    """
    for row in collect(app, role="list item"):
        if not window_extents(row):
            continue
        parts = [item for item in descendants(row) if window_extents(item)]
        roles = [item.get_role_name() for item in parts]
        if roles.count("image") < images or roles.count("label") < labels:
            continue
        if carrying is None or any((item.get_name() or "").startswith(carrying) for item in parts):
            return row
    return None


def sidebar_row_parts_fit(app, row, images=0, labels=0):
    """CONTAINMENT for every visible part of one sidebar row; returns how many it measured.

    ⚠️ The row's OWN box is deliberately NOT contained, and restoring that check fails this scenario on
    some libadwaita versions for a clip nobody can see: a `GtkListBoxRow`'s extents include the Adwaita
    `.navigation-sidebar > row` margin, empty space whose inset inside the column is theme-dependent. The
    parts are the reported symptom anyway — the bug pushed the status glyph, flag star and unseen badge
    out of the viewport.

    `images`/`labels` are re-asserted on the parts collected HERE, never inherited from the
    `sidebar_row_settled` poll that found the row: that poll walked an EARLIER collection, and an async
    forced rebuild in between leaves this one empty — the loop would then assert nothing while the
    caller still printed a success line. The column is resolved once for the whole row, which is the
    limit these parts were laid out under and one AT-SPI round trip instead of one per part.
    """
    column = wait_for(lambda: sidebar_column(app), "the sidebar column never allocated")
    parts = [(item, box) for item in descendants(row) if (box := window_extents(item))]
    roles = [item.get_role_name() for item, _ in parts]
    assert roles.count("image") >= images and roles.count("label") >= labels, (
        f"the sidebar row no longer exposes a fully built set of parts — rebuilt away before they could "
        f"be measured? {len(parts)} parts with extents ({roles.count('image')} images, "
        f"{roles.count('label')} labels), expected at least {images} images and {labels} labels")
    for item, box in parts:
        sidebar_fits(app, box, f"{item.get_role_name()} {(item.get_name() or '')[:32]!r}", column=column)
    return len(parts)


def sidebar_isolated_env(env, css=None):
    """`env` with an ISOLATED, empty `XDG_CONFIG_HOME`, optionally carrying one user `gtk-4.0/gtk.css`.

    Sidebar-geometry scenarios are made of width measurements, so none may inherit the developer's own
    `gtk-4.0/gtk.css` or `settings.ini`: a stray `min-width` on a sidebar label can quietly DISARM a gate
    rather than merely fail it. The optional `css` is the deliberate opposite — a stylesheet for a
    scenario that needs to move the measured minimum on any host, honoured at
    GTK_STYLE_PROVIDER_PRIORITY_USER (800), above the app's own sidebar provider.
    """
    config = os.path.join(env["AGTERM_STATE_DIR"], "xdg-config")
    gtk_config = os.path.join(config, "gtk-4.0")
    os.makedirs(gtk_config, exist_ok=True)
    user_css = os.path.join(gtk_config, "gtk.css")
    if css is None:
        if os.path.exists(user_css):
            os.remove(user_css)
    else:
        with open(user_css, "w", encoding="utf-8") as target:
            target.write(css)
    return dict(env, XDG_CONFIG_HOME=config)


def seed_legacy_sidebar_width(env, width, workspace_name, workspace_id, session_id):
    """Seed the legacy `workspaces.json` with one workspace, one session and a `sidebarWidth` request.

    `sidebarWidth` is per-window state in `windows/<uuid>.json` and that uuid does not exist before the
    FIRST launch of a state dir, so a narrow starting width can only be ASKED FOR through the legacy
    file, which `WindowLibrary` migrates while `windows.json` is absent — a later launch reads the
    migrated record instead, which makes a second call here inert. Callers pass 160,
    `AppStore.sidebarWidthMin`, the narrowest width the shared model will carry; the ids are fixed
    constants so a failing run's `describe_tree` output compares across runs.
    """
    with open(os.path.join(env["AGTERM_STATE_DIR"], "workspaces.json"), "w", encoding="utf-8") as target:
        json.dump({
            "version": 1,
            "sidebarWidth": width,
            "workspaces": [{
                "id": workspace_id,
                "name": workspace_name,
                "sessions": [{"id": session_id, "cwd": env["HOME"]}],
            }],
        }, target)


def verify_sidebar_narrow_clipping(env):
    """A narrow sidebar truncates fully decorated rows instead of overflowing its column.

    Regression cover for the shrink-clipping bug; the label sizing contract it gates — which sites
    ellipsize, which wraps, and which get nothing — is in `agterm-linux/docs/sidebar.md`. Three sites, one
    launch: the tree row's name (`makeNameWidget`), the flagged row's breadcrumb, and the wrapped
    flagged-empty hint, each checked BOTH ways — containment (`sidebar_row_parts_fit`, `sidebar_fits`)
    and no growth (`sidebar_does_not_widen`), neither redundant with the other.

    ⚠️ Driving the decorations re-allocates the row, and GTK allocates only while the window
    is being rendered — always true under Xvfb, which is how this suite runs. On a live Wayland session
    `launch()` parks the window on a silent workspace and the frame clock stalls, so the settle polls
    below time out; run it as `env -u HYPRLAND_INSTANCE_SIGNATURE AGTERM_ATSPI_SCENARIO=…` there.
    """
    workspace_name = "narrow sidebar workspace"
    # Far longer than any sidebar column, so an un-ellipsized label reports a minimum hundreds of pixels
    # past it and the row overflows rather than truncating.
    session_name = "sidebar-clipping-regression-session-name"
    # The LARGEST sidebar font is what gives the flagged-empty hint's leg any discriminating power: its
    # longest LINE measures ~354px at 20pt, comfortably past the column, but already fits at the default.
    with open(os.path.join(env["AGTERM_STATE_DIR"], "settings.json"), "w", encoding="utf-8") as target:
        json.dump({"sidebarFontSize": 20}, target)
    # GTK floors this request at the sidebar's own minimum, which is the tightest column obtainable here.
    seed_legacy_sidebar_width(env, 160, workspace_name,
                              "4C2A1E80-6C1E-4C6B-9B2E-1B0A5F3D77A1",
                              "9E6D3F14-2B77-4A55-8C31-0D5E9A2B6C48")
    # This scenario compares measured widths, so the developer's own `gtk.css` must not be one of the
    # inputs — see `sidebar_isolated_env`.
    process, app = launch(sidebar_isolated_env(env))
    try:
        window_id = next(item["id"] for item in window_list(env) if item["open"])
        session_id = window_tree(env, window_id)["workspaces"][0]["sessions"][0]["id"]
        control_json(env, "session", "flag", "on", "--target", session_id, "--json")
        control_json(env, "session", "status", "blocked", "--target", session_id, "--json")
        # `unseenCount` and `agentIndicator` are EPHEMERAL — SessionSnapshot carries neither — so badge
        # and status glyph can only be driven at runtime, and the session must NOT be re-selected
        # afterwards, because AppStore.selectSession zeroes unseenCount.
        control_json(env, "notify", "--title", "clipping", "narrow sidebar",
                     "--target", session_id, "--window", window_id, "--json")

        def decorated():
            session = window_tree(env, window_id)["workspaces"][0]["sessions"][0]
            return (session.get("status") == "blocked" and session.get("flagged")
                    and session.get("unseen", 0) > 0)

        wait_for(decorated, "session never took the status, flag and unseen-badge decorations")
        # Tree mode: terminal icon and flag star are the two images; the name, the status glyph (a
        # GtkLabel, not a GtkImage — `LinuxStatusGlyph.makeStatusGlyphLabel`) and the unseen badge the
        # three labels. `decorated()` polls the MODEL and the sidebar sync LAGS it, so wait on the parts
        # themselves: a yardstick read off the still-undecorated row would be too narrow.
        wait_for(lambda: sidebar_row_settled(app, images=2, labels=3),
                 "the sidebar row never showed the status glyph, flag star and unseen badge")
        # The YARDSTICK for every `sidebar_does_not_widen` below, captured with the row FULLY decorated
        # but its name still short: the decorations are legitimate chrome a column following its content
        # may widen for, so a baseline taken before them would report that growth as a regression.
        baseline = wait_for(lambda: sidebar_column(app), "the sidebar column never allocated").width

        # Only NOW rename, so the long name is the SINGLE variable between the baseline and the checks.
        control_json(env, "session", "rename", session_name, "--target", session_id, "--json")
        row = wait_for(lambda: sidebar_row_settled(app, session_name, images=2, labels=3),
                       "no sidebar row carrying the long session name reported a settled, fully "
                       "decorated extent")
        tree_parts = sidebar_row_parts_fit(app, row, images=2, labels=3)
        sidebar_does_not_widen(app, baseline, "the long tree-row name")

        # Flagged mode renders the sidebar's LONGEST string, the "<session>  —  <workspace>" breadcrumb,
        # through a different label site than makeNameWidget; its flag star is suppressed (every row is
        # flagged), so only the terminal icon remains.
        control_json(env, "sidebar", "mode", "flagged", "--json")
        breadcrumb = f"{session_name}  —  {workspace_name}"
        # Filtered by the BREADCRUMB, not just by role: a tree-mode row still in the accessibility tree
        # carries 2 images and 3 labels, so it satisfies these counts and would pass containment while
        # the breadcrumb site this leg exists to gate went unmeasured.
        flagged_row = wait_for(lambda: sidebar_row_settled(app, breadcrumb, images=1, labels=3),
                               "the flagged view never rebuilt a settled row carrying the breadcrumb")
        flagged_parts = sidebar_row_parts_fit(app, flagged_row, images=1, labels=3)
        sidebar_does_not_widen(app, baseline, "the flagged breadcrumb")

        control_json(env, "session", "flag", "off", "--target", session_id, "--json")
        hint_box = wait_for(lambda: sidebar_settled_label(app, "No flagged sessions"),
                            "the empty flagged view never showed its hint")
        sidebar_fits(app, hint_box, "the flagged-empty hint")
        # The empty view drops the rows entirely, so the column can only be NARROWER than the yardstick
        # — unless the hint stopped wrapping and started reporting its longest LINE.
        sidebar_does_not_widen(app, baseline, "the flagged-empty hint")
        print(f"OK: decorated sidebar rows truncate inside the narrow column and never widen it "
              f"({tree_parts} tree parts, {flagged_parts} flagged parts and the wrapped empty-state "
              f"hint all inside the {baseline}px column the decorated short-named row sized)")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


# `AppStore.sidebarWidthDefault` — the width the floor pins to while the content fits inside it.
SIDEBAR_PIN_WIDTH = 220
# A saved request above the pin and below `AppStore.sidebarWidthMax` (560), so the window-width leg can
# be capped from above with neither the floor nor the shared maximum interfering.
SIDEBAR_REQUESTED_WIDTH = 400


def sidebar_window_frame_width(app):
    """The toplevel frame's own allocated width, or None while it is unallocated.

    The window-width leg's PRECONDITION, read off the FRAME so a compositor declining the resize stays
    distinguishable from the regression that leg gates. The WIDEST frame is the toplevel.
    """
    widths = [box.width for node in collect(app, role="frame") if (box := window_extents(node))]
    return max(widths) if widths else None


def sidebar_column_settled(app, accept):
    """The sidebar column's width once two reads 0.1s apart agree AND `accept` takes it, else None.

    `accept` is REQUIRED: the pre-transition value is itself stable, so without a predicate `wait_for`
    returns the seeded width and the caller fails hard instead of polling on. Re-read per assertion and
    never hoisted — every step below re-measures the floor and re-lays the divider.
    """
    first = sidebar_column(app)
    if first is None:
        return None
    time.sleep(0.1)
    second = sidebar_column(app)
    if second is None or second.width != first.width:
        return None
    return first.width if accept(first.width) else None


def sidebar_width_record(state, width=None):
    """The per-window record's path, after optionally patching its `sidebarWidth` to `width`.

    Launch 1 has no window record yet — `sidebarWidth` is per-window state in `windows/<uuid>.json` — so
    it seeds through the legacy `workspaces.json` and `WindowLibrary` migrates it; every later launch
    patches the migrated record through here.
    """
    windows = os.path.join(state, "windows")
    records = [os.path.join(windows, name) for name in sorted(os.listdir(windows))
               if name.endswith(".json")]
    assert len(records) == 1, (
        f"expected exactly one window record under {windows}, found {len(records)} — the file this "
        "patches and the file the on-disk assertions read are only the same one while there is one")
    path = records[0]
    if width is not None:
        with open(path, encoding="utf-8") as source:
            record = json.load(source)
        record["sidebarWidth"] = width
        with open(path, "w", encoding="utf-8") as target:
            json.dump(record, target)
    return path


def verify_sidebar_width_floor(env):
    """The sidebar's ONE derived width floor: it PINS at the default width, FOLLOWS the measured content
    once that stops fitting, and never lets the LAYOUT overwrite the saved request.

    The contract, and what makes each of the five launches non-redundant, is the width-floor section of
    `agterm-linux/docs/sidebar.md`. Every leg asserts a width the app CHOSE, which is what makes them
    discriminating; `SIDEBAR_EDGE_SLACK` appears throughout as a PIXEL-EQUALITY tolerance, because these
    legs compare the SCROLLER's width against a number applied to the paned start child above it.

    Launches 1-3 seed `toolbarMode: hidden`, the smallest sidebar font, and an isolated `XDG_CONFIG_HOME`
    so the content floor alone holds the column open and no host theming reaches an exact-pixel
    assertion. Launch 4 puts the header back deliberately — see it for why.
    """
    state = env["AGTERM_STATE_DIR"]
    settings_path = os.path.join(state, "settings.json")
    seed_legacy_sidebar_width(env, 160, "width floor workspace",
                              "7B1D4E62-0F3A-4D18-9C55-3E7A2B6F91C0",
                              "1A9C5D30-8E42-4B77-A0F6-2D8B4C1E5093")
    # GTK reads overlay scrolling from the ENVIRONMENT as well as GtkSettings, so a host that already
    # exports 0 would make launches 2 and 2b identical and the scrollbar leg could never fail.
    overlay_env = dict(env, GTK_OVERLAY_SCROLLING="1")

    def seed_settings(**overrides):
        # Merge rather than clobber, so a first-run settings write is not silently reset.
        settings = {}
        if os.path.exists(settings_path):
            with open(settings_path, encoding="utf-8") as source:
                settings = json.load(source)
        settings.update({"toolbarMode": "hidden", "sidebarFontSize": 9, **overrides})
        with open(settings_path, "w", encoding="utf-8") as target:
            json.dump(settings, target)

    # LAUNCH 1 — the PIN gate. The store holds a 160px request and the layout refuses it, because the
    # floor pins at the default width whatever the request says.
    seed_settings()
    process, app = launch(sidebar_isolated_env(overlay_env))
    try:
        # The predicate carries the SAME slack the assertion does, and still excludes the seeded 160.
        pinned = wait_for(
            lambda: sidebar_column_settled(
                app, lambda width: width >= SIDEBAR_PIN_WIDTH - SIDEBAR_EDGE_SLACK),
            f"the sidebar column never settled at or above the {SIDEBAR_PIN_WIDTH}px pin — it stayed at "
            "the seeded 160px request, so nothing floored it")
        # SLACK, not equality: `pinned` is the SCROLLER's width, the floor a request on the view above it.
        assert abs(pinned - SIDEBAR_PIN_WIDTH) <= SIDEBAR_EDGE_SLACK, (
            f"the sidebar laid out at {pinned}px, not the {SIDEBAR_PIN_WIDTH}px "
            "`AppStore.sidebarWidthDefault` the floor pins to while the measured content fits inside "
            "it — that is a SECOND width constraint on the sidebar tree (a `gtk_widget_set_size_request` "
            "that came back) binding ahead of the derived floor")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)

    # LAUNCH 2 — the MEASUREMENT gate. The lever is a user `gtk-4.0/gtk.css` in the isolated
    # XDG_CONFIG_HOME, honoured at GTK_STYLE_PROVIDER_PRIORITY_USER (800), above the app's own sidebar
    # provider. `min-width` in px, so the raised minimum is identical on every host, font family and text
    # scale, and stays under `AppStore.sidebarWidthMax` (560).
    sidebar_width_record(state, 160)
    seed_settings()
    process, app = launch(
        sidebar_isolated_env(overlay_env, ".agterm-sidebar label { min-width: 300px; }\n"))
    try:
        window_id = next(item["id"] for item in window_list(env) if item["open"])
        session_id = window_tree(env, window_id)["workspaces"][0]["sessions"][0]["id"]
        measured = wait_for(
            lambda: sidebar_column_settled(app, lambda width: width > SIDEBAR_PIN_WIDTH),
            f"the sidebar stayed at or below the {SIDEBAR_PIN_WIDTH}px pin while its content needs more "
            "— the floor is no longer following `gtk_widget_measure` (a constant, or a measure pointed "
            "at the wrong widget: the scroller measures ~46px, the sidebar box is the widest sidebar "
            "site by construction)")
        # Showing the status glyph grows the row a label the lever pins at 300px, so the content
        # minimum jumps and the floor has to follow it — the `syncSidebar` -> `refreshSidebarWidthFloor`
        # tail every re-measure ends in, and the only half an Xvfb session can drive. Driven ALONE, and
        # the notify only after the column has answered: batched, a floor that followed nothing but the
        # badge would pass just as happily.
        control_json(env, "session", "status", "blocked", "--target", session_id, "--json")

        def session_node():
            return window_tree(env, window_id)["workspaces"][0]["sessions"][0]

        wait_for(lambda: session_node().get("status") == "blocked",
                 "session never took the status decoration")
        regrown = wait_for(
            lambda: sidebar_column_settled(app, lambda width: width > measured),
            f"the sidebar stayed at {measured}px after an IN-PLACE status update grew the row a 300px "
            "glyph label — the floor is re-measured only where rows are rebuilt, so every in-place "
            "update leaves the sidebar clipped for the rest of the session")
        control_json(env, "notify", "--title", "floor", "width floor",
                     "--target", session_id, "--window", window_id, "--json")
        wait_for(lambda: session_node().get("unseen", 0) > 0,
                 "session never took the unseen-badge decoration")
        wait_for(lambda: sidebar_row_settled(app, images=1, labels=3),
                 "the unseen badge never joined the status glyph and the name on the row")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)

    # LAUNCH 2b — the SCROLLBAR gate: launch 2's configuration with one env var flipped, so `measured` is
    # the baseline and a non-overlay bar taking width out of the viewport is the ONLY difference.
    sidebar_width_record(state, 160)
    seed_settings()
    process, app = launch(sidebar_isolated_env(
        dict(env, GTK_OVERLAY_SCROLLING="0"), ".agterm-sidebar label { min-width: 300px; }\n"))
    try:
        widened = wait_for(
            lambda: sidebar_column_settled(app, lambda width: width > measured + SIDEBAR_EDGE_SLACK),
            f"the sidebar settled at the same {measured}px it did with overlay scrollbars, so the floor "
            "carries no scrollbar term — the bar now takes ~15px out of the viewport and carries the "
            "row's trailing badge exactly that far past the right edge, the clipping the floor exists to "
            "prevent")
        # A BAND, not a floor: 8px of slack against a ~15px signal is loose enough that an unrelated
        # difference would also clear the lower bound, so cap the delta at a few times the bar's width.
        assert widened <= measured + 40, (
            f"the sidebar widened from {measured}px to {widened}px, far past the ~15px a non-overlay "
            "vertical scrollbar takes out of the viewport — these two launches differ only in "
            "GTK_OVERLAY_SCROLLING, so something other than the scrollbar term moved the column and "
            "this leg is no longer measuring what it names")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)

    # LAUNCH 3 — the WINDOW-WIDTH gate, the only cover for `notify::max-position`: GTK emits no
    # `notify::position` when the window widens again, so without that handler the divider stays at the
    # narrow window's cap. No `gtk.css` lever, so the floor is the plain pin and the request sits above it.
    sidebar_width_record(state, SIDEBAR_REQUESTED_WIDTH)
    seed_settings()
    process, app = launch(sidebar_isolated_env(overlay_env))
    try:
        window_id = next(item["id"] for item in window_list(env) if item["open"])

        def at_request(width):
            return abs(width - SIDEBAR_REQUESTED_WIDTH) <= SIDEBAR_EDGE_SLACK

        wait_for(lambda: sidebar_column_settled(app, at_request),
                 f"the sidebar never restored its saved {SIDEBAR_REQUESTED_WIDTH}px request")

        def resize(width):
            control_json(env, "window", "resize", window_id,
                         "--width", str(width), "--height", "700", "--json")

        wide_window = wait_for(lambda: sidebar_window_frame_width(app),
                               "the window frame never reported an allocation")
        resize(360)

        def narrowed_window():
            width = sidebar_window_frame_width(app)
            return width if width is not None and width < wide_window - SIDEBAR_EDGE_SLACK else None

        # The PRECONDITION is read off the FRAME, never inferred from the sidebar: `window.resize` is
        # `gtk_window_set_default_size` and a Wayland compositor may decline it, which asking the sidebar
        # would conflate with the very regression this leg is the SOLE cover for — printing SKIP and
        # passing. It does take under the Xvfb + openbox session, where this gate is authoritative.
        narrowed = wait_for(narrowed_window, "the window never narrowed", timeout=8, required=False)
        if narrowed is None:
            capped = None
            print(f"SKIP: the compositor kept the window at {wide_window}px instead of the 360px asked "
                  "for, so the sidebar cannot be capped and the widen-restores-the-request cycle cannot "
                  "run here (it runs under the Xvfb + openbox session CI uses)")
        else:
            capped = wait_for(
                lambda: sidebar_column_settled(
                    app, lambda width: width < SIDEBAR_REQUESTED_WIDTH - SIDEBAR_EDGE_SLACK),
                f"the window narrowed from {wide_window}px to {narrowed}px and the sidebar column held "
                f"its {SIDEBAR_REQUESTED_WIDTH}px request anyway — `applySidebarWidth` is not capping at "
                "GtkPaned's `max-position`, so it re-asserts the over-wide position from inside GtkPaned's"
                " own `size_allocate`, where GTK does not re-clamp it, and the sidebar overhangs the "
                "window", timeout=8)
            resize(1100)
            wait_for(lambda: sidebar_column_settled(app, at_request),
                     f"the sidebar stayed at the narrow window's {capped}px cap after the window "
                     f"widened again instead of returning to its {SIDEBAR_REQUESTED_WIDTH}px request — "
                     "`notify::position` does not fire for a widening, so `notify::max-position` is the "
                     "only signal that can pull the divider back up")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)
    # Read AFTER the quit: the 0.4s save debouncer only guarantees a current record once the SIGTERM
    # flush has run. Guarded on `capped`, since without it the divider provably never moved.
    record_path = sidebar_width_record(state)
    if capped is None:
        saved = None
    else:
        with open(record_path, encoding="utf-8") as source:
            saved = json.load(source).get("sidebarWidth")
        assert saved == SIDEBAR_REQUESTED_WIDTH, (
            f"the saved sidebar width is {saved}px, not the {SIDEBAR_REQUESTED_WIDTH}px request — the "
            f"narrow window's {capped}px `max-position` cap was persisted over the request, which "
            "destroys it for good: nothing restores a width the store no longer remembers")

    # LAUNCH 4 — the WIRING gate: `captureSidebarWidth` must weigh the divider against
    # `sidebarEffectiveMinimum`, not the content floor. The launches above HIDE the sidebar header, which
    # leaves the two numbers EQUAL, so three levers separate them here — a 160px request, so the minimum
    # rather than the request decides; `.agterm-sidebar-column headerbar`, lifting the VISIBLE sidebar
    # header's minimum to ~310px without touching the content floor (it is an `AdwToolbarView` top bar,
    # not a child of `sidebarBox`); and `.agterm-sidebar row label`, driving the content floor to ~404px
    # in tree mode. Flagged mode with nothing flagged then empties the list — the wrapped hint is a bare
    # label the second lever misses — and the floor drops back to the 220px pin while the header holds
    # the minimum at 310. That is the one moment the two candidates disagree; see the rule's wiring
    # bullet for the half this cannot cover.
    record_path = sidebar_width_record(state, 160)
    seed_settings(toolbarMode="normal")
    process, app = launch(sidebar_isolated_env(
        overlay_env, ".agterm-sidebar-column headerbar { min-width: 300px; }\n"
                     ".agterm-sidebar row label { min-width: 300px; }\n"))
    try:
        wide = wait_for(
            lambda: sidebar_column_settled(app, lambda width: width > SIDEBAR_PIN_WIDTH),
            "the sidebar never rose above the pin in tree mode, so the row-label lever never reached the "
            "content floor and the mode switch below would not move the divider")
        control_json(env, "sidebar", "mode", "flagged", "--json")
        bound = wait_for(
            lambda: sidebar_column_settled(app, lambda width: width < wide - SIDEBAR_EDGE_SLACK),
            f"the sidebar stayed at {wide}px after flagged mode emptied the list — the floor did not "
            "fall back to the pin, so the divider never moved and this leg cannot see the wiring")
        assert bound > SIDEBAR_PIN_WIDTH + SIDEBAR_EDGE_SLACK, (
            f"the sidebar fell all the way to {bound}px, at or below the {SIDEBAR_PIN_WIDTH}px pin — the "
            "raised `headerbar` minimum never reached the paned start child, so the effective minimum "
            "and the content floor are the same number here and the assertion below cannot fail")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)
    with open(record_path, encoding="utf-8") as source:
        requested = json.load(source).get("sidebarWidth")
    assert requested == 160, (
        f"the saved sidebar width is {requested}px, not the 160px request — the divider settled at "
        f"{bound}px, held there by the start child's minimum rather than by the request, and that LAYOUT "
        "position was persisted over the request. `captureSidebarWidth` is reasoning with the content "
        f"floor ({SIDEBAR_PIN_WIDTH}px here) instead of `sidebarEffectiveMinimum`, so GTK's clamp up to "
        "the real minimum reads as a drag — the user's saved width is destroyed on any client-side-"
        "decorated desktop, and no unit test can see it")
    narrow_leg = (f"survives the narrow window's {capped}px cap" if capped is not None
                  else "SKIPPED the compositor-dependent narrow-window cycle")
    print(f"OK: the sidebar width floor pins at {SIDEBAR_PIN_WIDTH}px, follows its measured content to "
          f"{measured}px, re-measures to {regrown}px when the row grows, widens to {widened}px for a "
          f"non-overlay scrollbar, the saved {SIDEBAR_REQUESTED_WIDTH}px request {narrow_leg}, and a "
          f"160px request survives a {bound}px effective minimum instead of being overwritten by it")


def verify_preferences_pages(env, home):
    process, app = launch(env)
    try:
        focus_window(process.pid)
        assert not named(app, "Main Menu"), "Preferences test found the removed Main Menu button"
        wait_for(
            lambda: named(app, "Right-click pastes"),
            "Preferences did not expose the corrected Right-click pastes row",
        )
        for page in ["General", "Appearance", "Notifications", "Agent Status", "Key Mapping", "Integrations"]:
            assert named(app, page), f"Preferences page {page!r} is missing"

        wait_for(lambda: actionable(app, "Right-click pastes"), "Right-click switch is not actionable")
        stop(process)
        process = None
        os.makedirs(os.path.join(home, ".pi/agent"))
        env = dict(
            env,
            AGTERM_APP_ID=env["AGTERM_APP_ID"] + ".integrations",
            AGTERM_ATSPI_OPEN_PREFERENCES="integrations",
        )
        process, app = launch(env)
        window_title = wait_for(
            lambda: next((item.get_name() for item in collect(app, role="frame") if item.get_name()), None),
            "integration test window title is missing",
        )
        pi_row = wait_for(lambda: named(app, "Pi Extension"), "Pi integration row is missing")
        pi_install = wait_for(
            lambda: next((item for item in descendants(pi_row) if item.get_name() == "Install"), None),
            "Pi extension did not become installable",
        )
        activate(pi_install)
        wait_for(lambda: named(app, "Apply Integration Changes?"), "Pi hooks preflight was not shown")
        pi_extension = os.path.join(home, ".pi/agent/extensions/agterm-status.ts")
        assert not os.path.exists(pi_extension), "Pi preflight mutated HOME"
        wait_for(lambda: actionable(app, "Apply"), "Pi hooks preflight has no Apply action")
        press_return(process.pid, window_title=window_title)
        wait_for(lambda: os.path.exists(pi_extension), "Pi extension was not installed")
        with open(pi_extension, encoding="utf-8") as source:
            assert "// agterm-pi-status-extension" in source.read(), "Pi ownership marker is missing"
        wait_for(lambda: named(app, "Integration Updated"), "Pi hooks result was not shown")
        wait_for(lambda: actionable(app, "OK"), "Pi hooks result has no OK action")
        press_escape(process.pid, window_title=window_title)
        wait_for(
            lambda: next((item for item in descendants(pi_row) if item.get_name() == "Current"), None),
            "Pi row did not refresh to Current",
        )

        skill_row = wait_for(
            lambda: named(app, "Agent Skill", role="list item"),
            "Agent Skill integration row is missing",
        )
        install = wait_for(
            lambda: next((item for item in descendants(skill_row) if item.get_name() == "Install"), None),
            "Agent Skill did not become installable",
        )
        activate(install)
        wait_for(lambda: named(app, "Apply Integration Changes?"), "integration preflight was not shown")
        assert not os.path.exists(os.path.join(home, ".claude/skills/agterm")), "preflight mutated HOME"
        stop(process)
        process = None
        assert not os.path.exists(os.path.join(home, ".claude/skills/agterm")), "closing preflight mutated HOME"

        subprocess.run(
            [CTL, "integration", "install", "skill"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        wait_for(
            lambda: os.path.exists(os.path.join(home, ".claude/skills/agterm/SKILL.md"))
            and os.path.exists(os.path.join(home, ".codex/skills/agterm/SKILL.md")),
            "safe skill installation did not write both isolated destinations",
        )
        assert os.path.realpath(home) not in os.path.realpath(os.path.expanduser("~/.claude")), "test HOME is not isolated"
        print("OK: Preferences pages, Pi hooks preflight/apply, and safe skill install")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        if process is not None:
            stop(process)


def verify_hidden_toolbar(env, state):
    settings_path = os.path.join(state, "settings.json")
    settings = {}
    if os.path.exists(settings_path):
        with open(settings_path, encoding="utf-8") as source:
            settings = json.load(source)
    settings["toolbarMode"] = "hidden"
    with open(settings_path, "w", encoding="utf-8") as destination:
        json.dump(settings, destination)

    process, app = launch(env)
    try:
        assert not named(app, "Main Menu"), "hidden toolbar still exposes the header menu"
        window_id = next(item["id"] for item in window_list(env) if item["open"])
        control_json(env, "dashboard", "--mru", "--window", window_id, "--json")
        wait_for(
            lambda: window_tree(env, window_id).get("dashboardMembers"),
            "hidden-toolbar dashboard did not open over control",
        )
        assert not named(app, "Exit Dashboard", role="button"), (
            "hidden toolbar exposed the dashboard modal header"
        )
        control_json(env, "dashboard", "--close", "--window", window_id, "--json")
        control_json(
            env, "surface", "zoom", "show", "--target", "active",
            "--window", window_id, "--json",
        )
        wait_for(
            lambda: window_tree(env, window_id).get("zoomedSurface"),
            "hidden-toolbar terminal zoom did not open",
        )
        assert not named(app, "Exit Terminal Zoom", role="button"), (
            "hidden toolbar exposed the terminal-zoom modal header"
        )
        control_json(
            env, "surface", "zoom", "hide", "--target", "active",
            "--window", window_id, "--json",
        )
        assert not preferences_window(app), "Preferences was open before hidden-toolbar shortcut"
        focus_window(process.pid)
        press_ctrl_comma(process.pid)
        wait_for(
            lambda: preferences_window(app),
            "Ctrl+, did not open Preferences with toolbar hidden",
        )
        print("OK: hidden modal chrome stays hidden and Preferences remains keyboard-accessible")
    finally:
        stop(process)


def verify_session_pickers(env, state):
    settings_path = os.path.join(state, "settings.json")
    with open(settings_path, "w", encoding="utf-8") as destination:
        json.dump({"attentionButtonEnabled": True}, destination)

    process, app = launch(env)
    try:
        tree = control_json(env, "tree", "--json")["result"]["tree"]
        original_id = tree["workspaces"][0]["sessions"][0]["id"]
        subprocess.run(
            [CTL, "session", "new", "--socket", env["AGTERM_CONTROL_SOCKET"]],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )

        def session_nodes():
            return [session
                    for workspace in control_json(env, "tree", "--json")["result"]["tree"]["workspaces"]
                    for session in workspace["sessions"]]

        # BOTH sessions carry attention, so the popover below has two rows to tell apart by name, and
        # both start on the primary pane — the pane the last leg moves.
        second_id = wait_for(
            lambda: next((session["id"] for session in session_nodes()
                          if session["id"] != original_id), None),
            "session new never registered a second session")
        for session_id, name in ((original_id, "picker-one"), (second_id, "picker-two")):
            control_json(env, "session", "rename", name, "--target", session_id, "--json")
            control_json(env, "session", "status", "blocked", "--target", session_id,
                         "--pane", "left", "--json")
        wait_for(lambda: all(session.get("status") == "blocked" for session in session_nodes()),
                 "both sessions did not take the blocked status")

        recent = wait_for(
            lambda: actionable(app, "Recent Sessions (Ctrl+Tab)"),
            "Recent Sessions button is missing or not actionable",
        )
        activate(recent)
        recent_row = wait_for(
            lambda: next(
                (
                    item for item in collect(app, role="button")
                    if "workspace 1 ·" in (item.get_name() or "")
                ),
                None,
            ),
            "Recent Sessions popover did not expose a session row",
        )
        activate(recent_row)
        wait_for(
            lambda: actionable(app, "Show sessions that need attention (Ctrl+Shift+I)"),
            "Attention button is missing or not actionable",
        )
        config = os.path.join(state, "config")
        os.makedirs(config, exist_ok=True)
        with open(os.path.join(config, "keymap.conf"), "w", encoding="utf-8") as target:
            target.write("map ctrl+alt+i show_attention\n")
        control_json(env, "keymap", "reload", "--json")
        activate(wait_for(lambda: actionable(app, "Show sessions that need attention (Ctrl+Alt+I)"),
                          "attention tooltip did not follow the reloaded keymap"))

        def attention_row(prefix):
            """The INNERMOST match. The attention toggle is un-labelled, so GTK4 derives its name from
            its descendants — the popover rows included — and the outer match would be the toggle
            itself. `collect` is depth-first, so the real row is last."""
            rows = [item for item in collect(app, role="button")
                    if prefix in (item.get_name() or "") and "workspace 1 ·" in (item.get_name() or "")]
            return rows[-1] if rows else None

        row = wait_for(lambda: attention_row("picker-one") if attention_row("picker-two") else None,
                       "the attention popover did not expose both sessions that need attention")
        # A status re-posted while the popover is UP refreshes the row's glyph in place instead of
        # taking the popover down, so the row outlives the status it was BUILT with — and activating it
        # must follow the pane the model carries NOW.
        control_json(env, "session", "status", "blocked", "--target", original_id,
                     "--pane", "scratch", "--json")
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert sidebar_accessible_live(row), (
            "re-posting a status while the attention popover was open took its rows down instead of "
            "refreshing their glyphs in place")
        activate(row)
        wait_for(lambda: any(session["id"] == original_id and session.get("scratch")
                             for session in session_nodes()),
                 "activating the attention row did not reveal the scratch terminal its session's "
                 "CURRENT status names — the row auto-followed the pane it was BUILT with")

        def recent_row_titles():
            """Session names the open picker lists; its rows pair a name with `workspace · detail`.

            The popover is parented to the Recent Sessions button, so while it is up GTK folds the rows'
            labels into that anchor's own subtree — and its name with them. A row is therefore the
            matching button that holds no further button; without that test the anchor doubles every row.
            """
            titles = []
            for button in collect(app, role="button"):
                if descendants(button, role="button"):
                    continue
                labels = [item.get_name() or "" for item in collect(button, role="label")]
                if any("workspace 1 ·" in label for label in labels):
                    titles.append(labels[0])
            return titles

        # Flagged mode is where the popover's `navigableRecentSessions` scope becomes visible.
        control_json(env, "session", "rename", "picker-current", "--target", original_id, "--json")
        control_json(env, "session", "flag", "on", "--target", original_id, "--json")
        flagged_id = control_json(
            env, "session", "new", "--name", "picker-flagged", "--json"
        )["result"]["id"]
        control_json(env, "session", "flag", "on", "--target", flagged_id, "--json")
        control_json(env, "sidebar", "mode", "flagged", "--json")
        control_json(env, "session", "select", "--target", original_id, "--json")
        wait_for(
            lambda: control_json(env, "tree", "--json")["result"]["tree"].get("sidebarMode") == "flagged",
            "the sidebar did not switch to flagged mode",
        )
        activate(wait_for(
            lambda: actionable(app, "Recent Sessions (Ctrl+Tab)"),
            "Recent Sessions button is missing or not actionable in flagged mode",
        ))
        wait_for(
            lambda: recent_row_titles() == ["picker-flagged"],
            "the flagged popover did not list exactly the flagged, non-current session",
        )

        def recent_button_insensitive():
            button = named(app, "Recent Sessions (Ctrl+Tab)", role="button")
            return button is not None and not button.get_state_set().contains(Atspi.StateType.SENSITIVE)

        control_json(env, "session", "flag", "off", "--target", flagged_id, "--json")
        wait_for(
            recent_button_insensitive,
            "the Recent Sessions button stayed enabled with no navigable recent session",
        )
        print("OK: recent-session and attention popovers expose actionable rows, an attention row "
              "follows the pane its session carries at activation, and the recent popover follows "
              "the navigable scope")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_session_switch_commit(env):
    """Ctrl-Tab cycles WITHOUT selecting; the Ctrl release commits exactly once (macOS parity).

    `SessionSwitcherModel` unit tests pin the commit DECISION, but the AppController wiring — no
    selection while Ctrl is held, one on release, none after an Esc abort, a blur or a dashboard open —
    has no host-free seam, so this scenario is its only guard. The MRU order it pins is what makes a
    second Ctrl-Tab toggle back: selecting per step instead would leave `[C,B,A]` and walk the list away
    from the previous session.
    """
    process, app = launch(env)
    try:
        window_id = window_list(env)[0]["id"]

        _, _, third_id = seed_mru_sessions(env, window_id, "switch")
        workspace_name = window_tree(env, window_id)["workspaces"][0]["name"]

        sidebar = wait_for(lambda: sidebar_column(app), "the sidebar column never reported an allocation")
        # The hold outlasts the auto-follow idle tick; it is safe only because this scenario writes no
        # settings.json, so `LinuxAutoFollowCoordinator.timeout` is nil and no reconcile blurs the surface.
        with ctrl_held(process.pid) as tap:
            tap("Tab")
            if not poll(lambda: switcher_overlay_names(app) == ["switch-c", "switch-b", "switch-a"], 12):
                raise AssertionError(f"the Ctrl-Tab overlay did not list the MRU: {switcher_overlay_names(app)}")
            if not poll(lambda: switcher_placement_error(app, sidebar) is None, 4):
                raise AssertionError(switcher_placement_error(app, sidebar))
            prefix = f"{workspace_name} · "
            subtitles = [subtitle for _, subtitle in switcher_overlay_rows(app)]
            assert all(item.startswith(prefix) and len(item) > len(prefix) for item in subtitles), (
                f"a switcher row lacks its `workspace · detail` subtitle: {subtitles}"
            )
            tap("Tab")
            time.sleep(NEGATIVE_SETTLE_SECONDS)
            assert active_session_name(env, window_id) == "switch-c", (
                "a Ctrl-Tab press selected a session before the Ctrl release"
            )
        wait_for(
            lambda: active_session_name(env, window_id) == "switch-a",
            "the Ctrl release did not commit the highlighted session",
        )
        wait_for(lambda: not switcher_overlay_names(app), "the switcher overlay outlived the commit")
        assert switcher_dim(app) is None, "the switcher dim outlived the commit"

        # The commit pushed recency exactly once, leaving `[a, c, b]`.
        for expected in ("switch-c", "switch-a"):
            with ctrl_held(process.pid) as tap:
                tap("Tab")
            if not poll(lambda: active_session_name(env, window_id) == expected, 12):
                raise AssertionError(f"a single Ctrl-Tab did not toggle to {expected}, "
                                     f"it stayed on {active_session_name(env, window_id)}")

        with ctrl_held(process.pid) as tap:
            tap("Tab")
            wait_for(
                lambda: switcher_overlay_names(app),
                "the Ctrl-Tab overlay never appeared for the Esc leg",
            )
            tap("Escape")
            wait_for(lambda: not switcher_overlay_names(app), "Esc left the switcher overlay up")
            assert switcher_dim(app) is None, "Esc left the switcher dim up"
            assert active_session_name(env, window_id) == "switch-a", "Esc committed a selection"
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert active_session_name(env, window_id) == "switch-a", (
            "the Ctrl release after an Esc abort still selected a session"
        )

        # Reverse walks the same hold forward twice and back once, so the commit lands on the MIDDLE
        # candidate of `[a, c, b]`; a forward-only shift+Tab would wrap onto the current session instead.
        with ctrl_held(process.pid) as tap:
            tap("Tab")
            tap("Tab")
            tap("shift+Tab")
        if not poll(lambda: active_session_name(env, window_id) == "switch-c", 12):
            raise AssertionError(
                f"Ctrl+Shift+Tab did not step back to switch-c, it left {active_session_name(env, window_id)}")

        # A blur is the catch-all cancel for a focus move no gate term names: agterm-linux/docs/menu-actions.md.
        with ctrl_held(process.pid) as tap:
            tap("Tab")
            wait_for(lambda: switcher_overlay_names(app), "the Ctrl-Tab overlay never appeared for the blur leg")
            control_json(env, "session", "split", "on", "--target", third_id, "--json")
            wait_for(lambda: not switcher_overlay_names(app),
                     "focus moving to the split pane left the switcher overlay up")
            assert switcher_dim(app) is None, "focus moving to the split pane left the switcher dim up"
        # Ctrl+C runs the same commit path with no cycle in flight, so one settle covers both releases.
        press_x11_key("ctrl+c", process.pid)
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert active_session_name(env, window_id) == "switch-c", (
            "a Ctrl release with no cycle in flight selected a session"
        )
        control_json(env, "session", "split", "off", "--target", third_id, "--json")

        # Opening the dashboard discards the cycle rather than committing it — it takes the keyboard.
        with ctrl_held(process.pid) as tap:
            tap("Tab")
            wait_for(lambda: switcher_overlay_names(app),
                     "the Ctrl-Tab overlay never appeared for the dashboard leg")
            control_json(env, "dashboard", "--mru", "--window", window_id, "--json")
            wait_for(lambda: not switcher_overlay_names(app), "opening the dashboard left the switcher overlay up")
            assert switcher_dim(app) is None, "opening the dashboard left the switcher dim up"
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert active_session_name(env, window_id) == "switch-c", (
            "the dashboard-cancelled cycle still committed on the Ctrl release"
        )
        control_json(env, "dashboard", "--close", "--window", window_id, "--json")

        # With BOTH Ctrl keys down the commit waits for the modifier to clear, not for the first key up:
        # macOS reads `.control` off the post-change flags, while a GDK release reports the state before it.
        # Control_R has to be the OUTER hold — `xdotool keyup Control_R` lifts Control_L with it, so the
        # reverse nesting releases both at once and can never observe the case.
        held = active_session_name(env, window_id)
        with ctrl_held(process.pid, hold="Control_R") as tap:
            tap("Tab")
            names = wait_for(lambda: switcher_overlay_names(app) or None,
                             "the Ctrl-Tab overlay never appeared for the two-Ctrl leg")
            with ctrl_held(process.pid) as tap_both:
                tap_both("Tab")
            time.sleep(NEGATIVE_SETTLE_SECONDS)
            assert active_session_name(env, window_id) == held, (
                "releasing one of two held Ctrl keys committed the cycle early"
            )
            assert switcher_overlay_names(app) == names, "releasing one of two held Ctrl keys ended the cycle"
        wait_for(lambda: active_session_name(env, window_id) == names[2],
                 "the release of the last held Ctrl key did not commit the two-step cycle")

        # Seed BOTH physical Ctrl keys in another window, then focus a fresh controller before Tab.
        # Its HeldControlKeys set has seen neither press, so only the keyboard device's current state can
        # distinguish the first release from the last. No synthetic re-press reaches the new window.
        preheld_window = control_json(
            env, "window", "new", "preheld-controls", "--json"
        )["result"]["id"]
        seed_mru_sessions(env, preheld_window, "preheld")
        select_window(env, window_id)

        def xdotool(*args, check=True):
            return subprocess.run(
                ["xdotool", *args], check=check,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )

        xdotool("keydown", "Control_R")
        xdotool("keydown", "Control_L")
        try:
            select_window(env, preheld_window)
            xdotool("key", "Tab")
            names = wait_for(
                lambda: switcher_overlay_names(app) or None,
                "the pre-held Ctrl-Tab overlay never appeared",
            )
            xdotool("keyup", "Control_L")
            time.sleep(NEGATIVE_SETTLE_SECONDS)
            assert active_session_name(env, preheld_window) == "preheld-c", (
                "the first unobserved Ctrl release committed while Control_R remained held"
            )
            assert switcher_overlay_names(app) == names, (
                "the first unobserved Ctrl release ended the cycle while Control_R remained held"
            )
            xdotool("keyup", "Control_R")
            wait_for(
                lambda: active_session_name(env, preheld_window) == "preheld-b",
                "the last pre-held Ctrl release did not commit the cycle",
            )
        finally:
            # A failed assertion must not poison the remainder of the suite or the user's keyboard.
            xdotool("keyup", "Control_L", "Control_R", check=False)

        print("OK: Ctrl-Tab cycles without selecting, commits once the last Ctrl comes up, reverses, "
              "survives pre-held Ctrl keys, and Esc / a blur / the dashboard abort")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_session_switch_zoom(env):
    """Terminal zoom owns the keyboard, so Ctrl-Tab under it neither begins nor commits a cycle."""
    process, app = launch(env)
    try:
        window_id = window_list(env)[0]["id"]

        def zoom(action):
            control_json(env, "surface", "zoom", action, "--target", "active", "--window", window_id, "--json")
            wait_for(
                lambda: bool(window_tree(env, window_id).get("zoomedSurface")) == (action == "show"),
                f"terminal zoom {action} did not take effect",
            )

        seed_mru_sessions(env, window_id, "zoom")

        zoom("show")
        with ctrl_held(process.pid) as tap:
            tap("Tab")
            assert not poll(lambda: switcher_overlay_names(app), NEGATIVE_SETTLE_SECONDS), (
                "Ctrl-Tab under terminal zoom opened the switcher overlay"
            )
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert active_session_name(env, window_id) == "zoom-c", (
            "the Ctrl release under terminal zoom selected a session"
        )
        zoom("hide")

        with ctrl_held(process.pid) as tap:
            tap("Tab")
            wait_for(lambda: switcher_overlay_names(app), "the Ctrl-Tab overlay never appeared before the zoom")
            zoom("show")
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert active_session_name(env, window_id) == "zoom-c", (
            "a cycle overtaken by terminal zoom still committed on the Ctrl release"
        )
        assert not switcher_overlay_names(app), "the switcher overlay outlived the zoom-refused commit"
        zoom("hide")

        # The refusals above prove nothing unless the same keys still cycle once the zoom is gone.
        with ctrl_held(process.pid) as tap:
            tap("Tab")
        wait_for(lambda: active_session_name(env, window_id) == "zoom-b",
                 "Ctrl-Tab did not commit after the terminal zoom closed")

        print("OK: Ctrl-Tab under terminal zoom opens no switcher, and a zoom mid-hold commits nothing")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_session_switch_scroll(env):
    """A highlight cycled below the fold of a ten-row card scrolls into view (macOS `scrollTo(index)`)."""
    # Auto-follow stays explicitly off: this settings.json would otherwise let an idle reconcile blur the
    # surface mid-hold and cancel the cycle.
    with open(os.path.join(env["AGTERM_STATE_DIR"], "settings.json"), "w", encoding="utf-8") as target:
        json.dump({"interfaceFontSize": 20, "autoFollowAttention": "off"}, target)
    process, app = launch(env)
    try:
        window_id = window_list(env)[0]["id"]

        def frame_height():
            heights = [box.height for node in collect(app, role="frame") if (box := window_extents(node))]
            return max(heights) if heights else None

        def row_inside(name):
            card = switcher_card(app)
            if card is None:
                return None
            labels = collect(card, role="label")
            title = next((index for index, item in enumerate(labels) if item.get_name() == name), None)
            if title is None or title + 1 >= len(labels):
                return None
            # The subtitle's parent is the row box, whose extents take in the padding its highlight paints.
            row = labels[title + 1].get_parent()
            card_box = window_extents(card)
            row_box = window_extents(row) if row else None
            if not card_box or not row_box:
                return None
            return card_box.y <= row_box.y and row_box.y + row_box.height <= card_box.y + card_box.height

        first_id = control_json(env, "tree", "--json")["result"]["tree"]["workspaces"][0]["sessions"][0]["id"]
        control_json(env, "session", "rename", "scroll-0", "--target", first_id, "--json")
        ids = [first_id] + [
            control_json(env, "session", "new", "--name", f"scroll-{n}", "--json")["result"]["id"]
            for n in range(1, 10)
        ]
        # Selecting in order leaves the MRU `[9 ... 0]`, so `scroll-0` is the card's LAST row.
        for target in ids:
            control_json(env, "session", "select", "--target", target, "--json")
        assert active_session_name(env, window_id) == "scroll-9", (
            f"the setup left {active_session_name(env, window_id)!r} selected"
        )

        tall = wait_for(frame_height, "the window frame never reported an allocation")
        control_json(env, "window", "resize", window_id, "--width", "900", "--height", "300", "--json")
        if wait_for(lambda: (frame_height() or tall) < tall - 50, "", timeout=8, required=False) is None:
            print(f"SKIP: the compositor kept the window {tall}px tall, so ten rows cannot overflow the card")
            return

        with ctrl_held(process.pid) as tap:
            tap("Tab")
            wait_for(lambda: len(switcher_overlay_names(app)) == 10, "the Ctrl-Tab card did not list ten rows")
            # Without an overflowing card the reveal below proves nothing.
            assert poll(lambda: row_inside("scroll-0") is False, 4), (
                "the last row already fits the card, so the window is not short enough to test scrolling"
            )
            for _ in range(8):
                tap("Tab")
            wait_for(lambda: row_inside("scroll-0"), "the highlighted last row stayed below the card's fold")
        wait_for(lambda: active_session_name(env, window_id) == "scroll-0",
                 "the Ctrl release did not commit the last row")
        wait_for(lambda: not switcher_overlay_names(app), "the switcher overlay outlived the commit")

        print("OK: cycling to the last of ten rows scrolls it into the switcher card")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_session_switch_sessionless(env):
    """With no active session over live ones, Ctrl-Tab still commits and a keymap launcher still runs.

    A restore that drops a dangling selected id leaves `activeSession == nil`, so no surface holds the
    keyboard and every key reaches the window itself.
    """
    state = env["AGTERM_STATE_DIR"]
    config = os.path.join(state, "config")
    os.makedirs(config)
    marker = os.path.join(state, "sessionless-command.marker")
    with open(os.path.join(config, "keymap.conf"), "w", encoding="utf-8") as target:
        target.write(f'command "Sessionless Marker" ctrl+shift+u printf fired > {shlex.quote(marker)}\n')
    ids = {
        "lost-a": "5E55107E-0000-4000-8000-00000000000A",
        "lost-b": "5E55107E-0000-4000-8000-00000000000B",
        "lost-c": "5E55107E-0000-4000-8000-00000000000C",
    }
    with open(os.path.join(state, "workspaces.json"), "w", encoding="utf-8") as target:
        json.dump({
            "version": 1,
            "selectedSessionID": "5E55107E-0000-4000-8000-0000000000FF",
            "sessionRecency": [ids["lost-c"], ids["lost-b"], ids["lost-a"]],
            "workspaces": [{
                "id": "5E55107E-0000-4000-8000-000000000001",
                "name": "sessionless",
                "sessions": [{"id": ids[name], "customName": name, "cwd": env["HOME"]} for name in ids],
            }],
        }, target)
    process, app = launch(env)
    try:
        window_id = wait_for(
            lambda: next((item["id"] for item in window_list(env) if item["open"]), None),
            "initial window was not registered",
        )

        wait_for(lambda: len(window_sessions(env, window_id)) == 3, "the seeded sessions were not restored")
        assert not any(session["active"] for session in window_sessions(env, window_id)), (
            "the dangling selected id did not restore to a sessionless window"
        )

        press_x11_key("ctrl+shift+u", process.pid)
        wait_for(lambda: os.path.exists(marker), "a keymap launcher did not run in a sessionless window")

        with ctrl_held(process.pid) as tap:
            tap("Tab")
            if not poll(lambda: switcher_overlay_names(app) == ["lost-c", "lost-b", "lost-a"], 12):
                raise AssertionError(
                    f"sessionless Ctrl-Tab did not list the restored MRU: {switcher_overlay_names(app)}")
        wait_for(
            lambda: any(session["active"] and session["name"] == "lost-b"
                        for session in window_sessions(env, window_id)),
            "the Ctrl release in a sessionless window did not commit the highlighted session",
        )
        wait_for(lambda: not switcher_overlay_names(app), "the switcher overlay outlived the sessionless commit")

        print("OK: a sessionless window runs keymap launchers and commits a Ctrl-Tab cycle")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_session_switch_leader(env):
    """A Ctrl-Tab inside a leader sequence abandons it, even when no cycle begins.

    One session keeps the Tab from starting a cycle or moving focus, and a single xdotool run keeps both
    `a` presses well inside the 1.5s deadline with no fresh Ctrl press between Tab and `a`: either would
    clear the leader on its own and hide a missing reset.
    """
    state = env["AGTERM_STATE_DIR"]
    config = os.path.join(state, "config")
    os.makedirs(config)
    marker = os.path.join(state, "leader-command.marker")
    with open(os.path.join(config, "keymap.conf"), "w", encoding="utf-8") as target:
        target.write(f'command "Leader Marker" ctrl+x>a printf fired > {shlex.quote(marker)}\n')
    process, app = launch(env)
    try:
        window_id = wait_for(
            lambda: next((item["id"] for item in window_list(env) if item["open"]), None),
            "initial window was not registered",
        )
        wait_for(
            lambda: session_count(window_tree(env, window_id)) == 1
            and window_tree(env, window_id)["workspaces"][0]["sessions"][0]["active"],
            "the launch did not settle on one active session",
        )

        def chord_then_a(*between):
            focus_window(process.pid)
            time.sleep(0.5)
            subprocess.run(
                ["xdotool", "keydown", "Control_L", "key", "x", *between, "keyup", "Control_L", "key", "a"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )

        chord_then_a()
        wait_for(lambda: os.path.exists(marker), "the ctrl+x>a leader did not fire")
        os.remove(marker)

        chord_then_a("key", "Tab")
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert not os.path.exists(marker), "a Ctrl-Tab inside the leader left it armed for `a`"
        assert not switcher_overlay_names(app), "Ctrl-Tab over one session opened the switcher overlay"

        print("OK: a Ctrl-Tab abandons a half-typed leader")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_session_switch_entry(env):
    """Ctrl-Tab cycles from the search entry and an inline rename, and stays inert under Preferences.

    GTK's own Ctrl-Tab moves focus out of an entry, so only the window's capture-phase controller can reach
    the switcher from there, as macOS's app-wide monitor does.
    """
    config = os.path.join(env["AGTERM_STATE_DIR"], "config")
    os.makedirs(config)
    with open(os.path.join(config, "keymap.conf"), "w", encoding="utf-8") as target:
        target.write("map ctrl+alt+r rename_session\n")
    process, app = launch(env)
    try:
        window_id = window_list(env)[0]["id"]

        def search_open():
            return actionable(app, "Next match (Enter)") is not None

        def editable_texts():
            texts = []
            for item in collect(app):
                try:
                    if item.get_editable_text_iface():
                        # Not `get_text_iface().get_text(0, -1)`: libatspi 2.52 binds that to the deprecated
                        # zero-argument Accessible.get_text, and GTK 4.14 clamps an end offset of -1 to 0.
                        texts.append(Atspi.Text.get_text(item, 0, Atspi.Text.get_character_count(item)))
                except Exception:
                    pass
            return texts

        def rename_entry():
            return next((entry for row in collect(app, role="list item")
                         if (entry := editable_descendant(row))), None)

        _, second_id, _ = seed_mru_sessions(env, window_id, "entry")

        press_x11_key("ctrl+shift+f", process.pid)
        wait_for(search_open, "Ctrl+Shift+F did not open the search bar")
        type_x11_text("zzq", process.pid)
        wait_for(lambda: "zzq" in editable_texts(), "the typed query never reached the search entry")
        with ctrl_held(process.pid) as tap:
            tap("Tab")
            if not poll(lambda: switcher_overlay_names(app) == ["entry-c", "entry-b", "entry-a"], 12):
                raise AssertionError(
                    f"Ctrl-Tab from the search entry did not open the switcher: {switcher_overlay_names(app)}")
            tap("Escape")
            wait_for(lambda: not switcher_overlay_names(app), "Esc left the switcher overlay up over the search")
            assert search_open() and "zzq" in editable_texts(), "Esc during a cycle also ended the search"
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert active_session_name(env, window_id) == "entry-c", (
            "the release after an Esc abort from the search entry selected a session"
        )
        press_escape(process.pid)
        wait_for(lambda: not search_open(), "Esc with no cycle up did not close the search")

        press_x11_key("ctrl+shift+f", process.pid)
        wait_for(search_open, "Ctrl+Shift+F did not reopen the search bar")
        with ctrl_held(process.pid) as tap:
            tap("Tab")
            wait_for(lambda: switcher_overlay_names(app), "Ctrl-Tab from the reopened search opened no switcher")
        wait_for(lambda: active_session_name(env, window_id) == "entry-b",
                 "the Ctrl release from the search entry did not commit")
        wait_for(lambda: not switcher_overlay_names(app), "the switcher overlay outlived the search-entry commit")

        press_ctrl_comma(process.pid)
        wait_for(lambda: preferences_window(app), "Ctrl+, did not open Preferences")
        with ctrl_held(process.pid) as tap:
            tap("Tab")
            assert not poll(lambda: switcher_overlay_names(app), NEGATIVE_SETTLE_SECONDS), (
                "Ctrl-Tab under Preferences opened the switcher overlay"
            )
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert active_session_name(env, window_id) == "entry-b", "the Ctrl release under Preferences selected a session"
        press_escape(process.pid)
        wait_for(lambda: not preferences_window(app), "Preferences did not close")

        # The commit's surface grab ends the rename through the entry's focus-leave, its one commit path.
        press_x11_key("ctrl+alt+r", process.pid)
        wait_for(rename_entry, "the mapped rename_session did not open the inline rename entry")
        type_x11_text("entry-renamed", process.pid)
        with ctrl_held(process.pid) as tap:
            tap("Tab")
            wait_for(lambda: switcher_overlay_names(app), "Ctrl-Tab from the rename entry opened no switcher")
        wait_for(lambda: active_session_name(env, window_id) == "entry-c",
                 "the Ctrl release from the rename entry did not commit")
        wait_for(lambda: rename_entry() is None, "the commit left the inline rename entry open")
        renamed = [session["id"] for session in window_sessions(env, window_id) if session["name"] == "entry-renamed"]
        assert renamed == [second_id], f"the rename landed on {renamed}, not only on the renamed session"
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert active_session_name(env, window_id) == "entry-c", (
            "the deferred sidebar rebuild after the rename lost the new selection"
        )

        print("OK: Ctrl-Tab cycles from the search and rename entries, Esc cancels only the cycle, "
              "and Preferences refuses it")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_session_switch_deactivate(env):
    """A cycle ends when another window, the palette or a control picker takes the keyboard mid-hold.

    Each of those receives the Ctrl release instead, so an uncancelled cycle would commit on the NEXT
    release back in this window. Preferences stays inside the window, so its refusal is the commit-time gate.
    """
    process, app = launch(env)
    try:
        window_id = window_list(env)[0]["id"]

        def assert_abandoned(reason):
            wait_for(lambda: not switcher_overlay_names(app), f"{reason} left the switcher overlay up")
            assert switcher_dim(app) is None, f"{reason} left the switcher dim up"

        def assert_nothing_committed(reason):
            time.sleep(NEGATIVE_SETTLE_SECONDS)
            assert active_session_name(env, window_id) == "deact-c", (
                f"{reason}: the Ctrl release selected {active_session_name(env, window_id)!r}"
            )
            # A later bare Ctrl press and release in this window must not commit a stranded cycle.
            select_window(env, window_id)
            with ctrl_held(process.pid):
                pass
            time.sleep(NEGATIVE_SETTLE_SECONDS)
            assert active_session_name(env, window_id) == "deact-c", (
                f"{reason}: a later Ctrl release committed {active_session_name(env, window_id)!r}"
            )

        seed_mru_sessions(env, window_id, "deact")

        with ctrl_held(process.pid) as tap:
            tap("Tab")
            wait_for(lambda: switcher_overlay_names(app), "the Ctrl-Tab overlay never appeared for the palette leg")
            tap("shift+p")
            wait_for(lambda: named(app, "Command Palette", role="frame"), "Ctrl+Shift+P mid-hold opened no palette")
            assert_abandoned("opening the palette")
        press_escape(process.pid, window_title="Command Palette")
        wait_for(lambda: not named(app, "Command Palette", role="frame"), "the palette did not close")
        assert_nothing_committed("the palette leg")

        with ctrl_held(process.pid) as tap:
            tap("Tab")
            wait_for(lambda: switcher_overlay_names(app), "the Ctrl-Tab overlay never appeared for the picker leg")
            opened = raw_control_json(env, {
                "cmd": "pick.open", "args": {"items": [{"id": "only", "label": "Only"}]},
            })
            assert opened["ok"], opened
            wait_for(lambda: named(app, "Select", role="frame"), "the control picker did not open mid-hold")
            assert_abandoned("opening a control picker")
        press_return(process.pid, window_title="Select")
        wait_for(lambda: not named(app, "Select", role="frame"), "the answered picker stayed open")
        assert_nothing_committed("the picker leg")

        with ctrl_held(process.pid) as tap:
            tap("Tab")
            wait_for(lambda: switcher_overlay_names(app),
                     "the Ctrl-Tab overlay never appeared for the Preferences leg")
            tap("comma")
            wait_for(lambda: preferences_window(app), "Ctrl+, mid-hold did not open Preferences")
        wait_for(lambda: not switcher_overlay_names(app), "the switcher overlay outlived the refused commit")
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert active_session_name(env, window_id) == "deact-c", (
            "the Ctrl release under Preferences committed the cycle"
        )
        press_escape(process.pid)
        wait_for(lambda: not preferences_window(app), "Preferences did not close")

        other_id = control_json(env, "window", "new", "deactivate-b", "--json")["result"]["id"]
        other_first = window_tree(env, other_id)["workspaces"][0]["sessions"][0]["id"]
        control_json(env, "session", "rename", "other-a", "--target", other_first, "--window", other_id, "--json")
        control_json(env, "session", "new", "--name", "other-b", "--window", other_id, "--json")
        assert active_session_name(env, other_id) == "other-b", (
            f"the second window selected {active_session_name(env, other_id)!r}"
        )
        select_window(env, window_id)
        with ctrl_held(process.pid) as tap:
            tap("Tab")
            wait_for(lambda: switcher_overlay_names(app) == ["deact-c", "deact-b", "deact-a"],
                     "the Ctrl-Tab overlay never appeared for the deactivation leg")
            select_window(env, other_id)
            assert_abandoned("activating another window")
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert active_session_name(env, other_id) == "other-b", (
            "the release in the second window selected a session there"
        )
        assert_nothing_committed("the deactivation leg")

        # The refusals above prove nothing unless the same keys still cycle afterwards.
        with ctrl_held(process.pid) as tap:
            tap("Tab")
        wait_for(lambda: active_session_name(env, window_id) == "deact-b",
                 "Ctrl-Tab did not commit after the cancelled cycles")

        print("OK: another window, the palette and a control picker cancel a Ctrl-Tab cycle mid-hold, "
              "and Preferences refuses its commit")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def keyboard_owner(marker_path, process_id):
    """Type a command that names WHICH surface received it, and return what that surface wrote.

    A session shell carries BOTH `AGTERM_SESSION_ID` and `AGTERM_WINDOW_ID`; the quick terminal
    deliberately carries only the window id (`SurfaceEnvironment.quickTerminal`); and `AGTERM_PANE`
    names the surface's slot within its session (`left` for the main pane, `scratch` for the scratch
    terminal, absent for the quick terminal). So the marker's CONTENT —
    `owner=<session>/<window>/left` vs `owner=<session>/<window>/right` vs
    `owner=/<window>/` vs `owner=<session>/<window>/scratch` —
    identifies the answering surface POSITIVELY rather than by an absence. Existence alone would not
    identify anything: after the quick terminal is hidden, GTK leaves focus on its unmapped GLArea, and
    typing that still reached the quick shell would write the file just as happily as the wanted session
    shell. And an absence alone would not either — a regression that stopped injecting
    `AGTERM_SESSION_ID` would make the SESSION shell answer with the quick terminal's shape.

    The pane field is what makes the two shells of ONE session distinguishable, which the dashboard-close
    step needs: primary and scratch share a session id, so `owner=<session>/<window>` alone could not
    tell "typed into the scratch the user can see" from "typed into the pane behind it".

    All three variables are QUOTED so an unset one still contributes an EMPTY argument; unquoted,
    `%s/%s/%s` would consume the window id first and the quick terminal would answer `owner=<window>//`.
    Quoted expansion of an unset variable yields one empty string under sh/bash/zsh AND fish, and the
    harness inherits `SHELL` from whoever runs it. Returns None when nothing typed ever landed.
    """
    if os.path.exists(marker_path):
        os.remove(marker_path)
    command = (
        "printf 'owner=%s/%s/%s' \"$AGTERM_SESSION_ID\" \"$AGTERM_WINDOW_ID\" \"$AGTERM_PANE\" > "
        + shlex.quote(marker_path)
    )
    for attempt in range(3):
        if attempt:
            # A partially delivered attempt (focus moved mid-type) leaves half a command in the line
            # buffer, and appending the retry to it runs garbage — which makes a REAL failure unreadable.
            press_x11_key("ctrl+c", process_id)
        type_x11_text(command, process_id)
        press_return(process_id)
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if os.path.exists(marker_path):
                with open(marker_path, encoding="utf-8") as marker:
                    value = marker.read()
                if value:
                    return value
            time.sleep(0.1)
    return None


class ChromeFocus:
    """Shared fixture for the three `chrome-focus-*` scenarios: one launched app plus focus helpers.

    Chrome must never be left holding the GTK keyboard; the invariants live in
    `.claude/rules/main-loop.md`. A chrome BUTTON must be clicked with `mouse_click`, never `activate()`:
    `do_action(0)` bypasses GtkButton's click gesture and never grabs focus, so such a step passes
    unfixed. Popover ROWS are exempt — the theft there is `popup`'s, not the click's.
    """

    def __init__(self, env):
        self.env = env
        self.process, self.app = launch(env)

    def setup(self):
        """Resolve the window and session this scenario asserts against. Called INSIDE the scenario's
        `try`, so a failure here still dumps the tree and stops the app instead of leaking it into the
        rest of the sweep."""
        self.window_id = wait_for(
            lambda: next((item["id"] for item in window_list(self.env) if item["open"]), None),
            "initial window was not registered",
        )
        wait_for(lambda: self.tree().get("sidebarVisible"), "sidebar was not visible at launch")
        # Resolve the session by its `active` flag at a known-clean point, before any step mutates
        # sidebar state: a positional index would silently assert against the wrong session once a step
        # reorders it. (`workspace()` may index positionally — these scenarios launch with exactly one.)
        self.session_id = next(
            (session["id"] for session in self.sessions() if session.get("active")), None)
        assert self.session_id, "the launched window has no active session to assert against"
        self.session_owner = f"owner={self.session_id}/{self.window_id}/left"
        self.split_owner = f"owner={self.session_id}/{self.window_id}/right"
        self.quick_owner = f"owner=/{self.window_id}/"
        self.scratch_owner = f"owner={self.session_id}/{self.window_id}/scratch"

    def tree(self):
        return window_tree(self.env, self.window_id)

    def sessions(self):
        return [session for workspace in self.tree()["workspaces"]
                for session in workspace["sessions"]]

    def workspace(self):
        return self.tree()["workspaces"][0]

    def owner_after(self, step):
        """Type a marker from whichever surface holds the keyboard, and return which one answered."""
        return keyboard_owner(
            os.path.join(self.env["AGTERM_STATE_DIR"], f"chrome-focus-{step}"), self.process.pid)

    def assert_space_does_not_refire(self, key, message):
        """Press Space and assert `key` did not flip back — the negative half of every chrome click."""
        before = self.tree().get(key)
        press_x11_key("space", self.process.pid)
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert self.tree().get(key) == before, message

    def shift_tab_until(self, predicate, message):
        """Walk the chrome BACKWARD until `predicate` holds. Forward Tab is absorbed by the terminal
        (libghostty hands it to the shell), so the chrome is entered from the search entry and walked
        with Shift+Tab; the loop breaks on the a11y FOCUSED state, never on a press count, which is
        layout-dependent."""
        for _ in range(20):
            press_x11_key("shift+Tab", self.process.pid)
            time.sleep(0.3)
            if predicate():
                break
        assert predicate(), message

    def wait_scratch(self, on, message):
        """Wait until the scenario session's scratch flag reads `on` off the tree."""
        wait_for(lambda: any(session["id"] == self.session_id and bool(session.get("scratch")) == on
                             for session in self.sessions()), message)

    def open_search(self, reason):
        press_x11_key("ctrl+shift+f", self.process.pid)
        wait_for(lambda: actionable(self.app, "Next match (Enter)"),
                 "Ctrl+Shift+F did not open the search bar " + reason)

    def close_search(self, reason):
        """Ctrl+Shift+F is a toggle (`toggleSearch`), so this also hands focus back via `searchDidEnd`."""
        press_x11_key("ctrl+shift+f", self.process.pid)
        wait_for(lambda: actionable(self.app, "Next match (Enter)") is None,
                 "the search bar did not close " + reason)

    def match_count(self):
        """The match count is a plain GtkLabel, so its accessible NAME is its text ("5/6")."""
        return next((label.get_name() for label in collect(self.app, role="label")
                     if re.fullmatch(r"\d+/\d+", label.get_name() or "")), None)

    def open_counted_query(self, reason):
        """Open the search bar on a needle the scrollback matches. A reopened search carries the previous
        needle back into the entry (`searchDidStart` applies whatever start_search reports), so it is
        cleared first: the query must READ a count before the popover, or the "No results" flip below
        could not discriminate."""
        self.open_search(reason)
        press_x11_key("ctrl+a", self.process.pid)
        type_x11_text("zzq", self.process.pid)
        wait_for(self.match_count, "the search never counted matches " + reason)

    def assert_typing_reaches_query(self, message):
        """Append to the query: it then matches nothing, which the label reports as "No results". When
        the keyboard was handed to the shell instead, the count just sits where it was."""
        type_x11_text("x", self.process.pid)
        wait_for(lambda: named(self.app, "No results", role="label"), message)

    def picker_row(self):
        return next((item for item in collect(self.app, role="button")
                     if "workspace 1 ·" in (item.get_name() or "")), None)

    def attention_row(self):
        """The INNERMOST row match. `picker_row` returns the first, which here is the attention HEADER
        button itself: the popover is parented to it and GTK4 derives the un-labelled toggle's name from
        its descendants, popover row included, so activating that would toggle the picker instead of the
        row. `collect` is depth-first, so the real row is last."""
        rows = [item for item in collect(self.app, role="button")
                if "workspace 1 ·" in (item.get_name() or "")]
        return rows[-1] if rows else None

    def enable_attention_button(self):
        """Settings are re-read on every sidebar sync, so writing the file is enough."""
        settings_path = os.path.join(self.env["AGTERM_STATE_DIR"], "settings.json")
        settings = {}
        if os.path.exists(settings_path):
            with open(settings_path, encoding="utf-8") as source:
                settings = json.load(source)
        settings["attentionButtonEnabled"] = True
        with open(settings_path, "w", encoding="utf-8") as destination:
            json.dump(settings, destination)

    def open_attention_picker(self, reason):
        """Mark the session blocked so the attention button becomes actionable, then click it open."""
        control_json(self.env, "session", "status", "blocked", "--target", self.session_id, "--json")
        wait_for(lambda: actionable(self.app, "Show sessions that need attention (Ctrl+Shift+I)"),
                 "the attention button did not become actionable " + reason)
        mouse_click(lambda: actionable(self.app, "Show sessions that need attention (Ctrl+Shift+I)"),
                    self.process.pid, button="left")
        wait_for(self.picker_row, "clicking the attention button did not open the picker " + reason)

    def open_session_picker(self, reason):
        mouse_click(lambda: actionable(self.app, "Recent Sessions (Ctrl+Tab)"),
                    self.process.pid, button="left")
        wait_for(self.picker_row, "clicking Recent Sessions did not open the session picker " + reason)

    def select_session(self, session_id, message):
        control_json(self.env, "session", "select", "--target", session_id, "--json")
        wait_for(lambda: any(session["id"] == session_id and session.get("active")
                             for session in self.sessions()), message)

    def sole_nameless_button(self):
        """The workspace disclosure triangle. It carries no tooltip, so it is looked up by ROLE alone —
        exactly one push button is nameless in the default layout. The count has to SETTLE at one rather
        than be trusted on the first non-empty read: a widget GTK has just destroyed lingers in the
        AT-SPI cache reporting an EMPTY name. Returning the button itself keeps every use index-free."""
        buttons = [button for button in collect(self.app, role="button")
                   if not (button.get_name() or "")]
        return buttons[0] if len(buttons) == 1 else None

    @staticmethod
    def has_keyboard(button):
        """A state read races a rebuild — a widget GTK has just destroyed raises here rather than
        answering, and for a focus predicate that is a `False`, not an error."""
        try:
            return bool(button) and button.get_state_set().contains(Atspi.StateType.FOCUSED)
        except Exception:
            return False

    def disclosure_has_keyboard(self):
        return any(self.has_keyboard(button) for button in collect(self.app, role="button")
                   if not (button.get_name() or ""))

    def add_session_has_keyboard(self):
        return self.has_keyboard(named(self.app, "New Session in workspace 1", role="button"))

    def repark_on_add_session(self, reason):
        """Cycle the search bar and walk back onto the add-session button. The marker typing moved the
        keyboard into the terminal, and Shift+Tab is terminal-absorbed there, so the walk has to re-enter
        the chrome through a freshly-focused search entry every time."""
        self.close_search("before re-parking " + reason)
        self.open_search("to re-park " + reason)
        self.shift_tab_until(
            self.add_session_has_keyboard,
            "Shift+Tab never re-parked the keyboard on the add-session button " + reason)


def verify_chrome_focus_buttons(env):
    """Chrome BUTTONS and the surface-stranding paths: a real click must leave the keyboard on the
    terminal, and hiding or tearing down a focused surface must hand it back to a VISIBLE one."""
    ctx = ChromeFocus(env)
    try:
        ctx.setup()
        # Click the toggle from a HIDDEN sidebar, not a visible one. GTK4 reports the accessible extents
        # of a content-header `pack_start` child well to the LEFT of where it really is while the sidebar
        # is visible (measured under Xvfb), and mouse_click trusts those extents, so the click silently
        # lands on the paned divider. Hidden, the button is anchored to the window's left edge. Same
        # button, same seam — only the starting state differs.
        control_json(env, "sidebar", "hide", "--json")
        wait_for(lambda: not ctx.tree().get("sidebarVisible"),
                 "sidebar did not hide over the control socket")
        mouse_click(lambda: actionable(ctx.app, "Toggle Sidebar (Ctrl+Shift+S)"),
                    ctx.process.pid, button="left")
        wait_for(lambda: ctx.tree().get("sidebarVisible"),
                 "clicking the Toggle Sidebar button did not show the sidebar")
        ctx.assert_space_does_not_refire(
            "sidebarVisible",
            "Space after a Toggle Sidebar click toggled the sidebar again — the header button kept "
            "keyboard focus")
        # That Space landed in the shell's line buffer instead, so the marker command is typed with a
        # LEADING SPACE (harmless in sh/bash/zsh). `owner_after` proves WHICH surface answered.
        owner = ctx.owner_after("input")
        assert owner == ctx.session_owner, (
            "the terminal did not accept keyboard input after a title-bar button click — the header "
            f"button kept keyboard focus (marker read {owner!r})")

        # The sidebar FOOTER is its own construction seam (`footerButton`), and `toggleFlaggedView` has
        # no refocus of its own — unlike a sidebar-row click, which already calls showActive().
        assert ctx.tree().get("sidebarMode") == "tree", "sidebar did not start in workspace-tree mode"
        mouse_click(lambda: actionable(ctx.app, "Show Flagged Only"), ctx.process.pid, button="left")
        wait_for(lambda: ctx.tree().get("sidebarMode") == "flagged",
                 "clicking Show Flagged Only did not switch the sidebar to flagged mode")
        ctx.assert_space_does_not_refire(
            "sidebarMode",
            "Space after a Show Flagged Only click toggled the sidebar mode back — the footer button "
            "kept keyboard focus")
        # The positive half: `toggleFlaggedView` has no refocus of its own, so the failure mode the
        # negative assertion cannot see is focus stranded NOWHERE — which only a marker read catches.
        owner = ctx.owner_after("footer-button")
        assert owner == ctx.session_owner, (
            "the terminal did not accept keyboard input after a sidebar-footer button click "
            f"(marker read {owner!r})")

        # Hiding a widget that HOLDS focus is a second, independent stranding path that focus-on-click
        # cannot touch: after `gtk_widget_set_visible(frame, 0)` the window's focus widget is STILL the
        # quick terminal's GLArea, now unmapped — GTK4 does not clear it — so every keystroke is routed
        # at a widget that is off screen.
        press_x11_key("ctrl+grave", ctx.process.pid)
        wait_for(lambda: ctx.tree().get("quickVisible"), "Ctrl+` did not open the quick terminal")
        owner = ctx.owner_after("quick")
        assert owner == ctx.quick_owner, (
            f"the quick terminal did not take keyboard focus when shown (marker read {owner!r})")
        # Hide over the control socket, not Ctrl+`: the next assertion is about where keystrokes go, so
        # the hide itself must not depend on that.
        control_json(env, "quick", "hide", "--json")
        wait_for(lambda: not ctx.tree().get("quickVisible"),
                 "quick terminal did not hide over the control socket")
        owner = ctx.owner_after("session")
        assert owner == ctx.session_owner, (
            "typing after the quick terminal was hidden did not reach the session terminal — GTK left "
            f"keyboard focus on the unmapped quick pane (marker read {owner!r})")

        # Third stranding path: EXITING a quick-terminal zoom re-shows the quick card (nothing on the
        # zoom path clears `quickVisible`), so the refocus must resolve the card and not the deck pane
        # behind it. Driven over the socket, which is what the `Exit Terminal Zoom` button reaches too.
        press_x11_key("ctrl+grave", ctx.process.pid)
        wait_for(lambda: ctx.tree().get("quickVisible"), "Ctrl+` did not re-open the quick terminal")
        control_json(env, "surface", "zoom", "show", "--target", "quick", "--json")
        wait_for(lambda: ctx.tree().get("zoomedSurface") == "quick",
                 "the quick terminal did not zoom over the control socket")
        control_json(env, "surface", "zoom", "hide", "--target", "quick", "--json")
        wait_for(lambda: not ctx.tree().get("zoomedSurface"),
                 "the quick terminal did not un-zoom over the control socket")
        assert ctx.tree().get("quickVisible"), (
            "exiting the zoom hid the quick terminal, so the assertion below would not be about a "
            "VISIBLE card")
        owner = ctx.owner_after("unzoom-quick")
        assert owner == ctx.quick_owner, (
            "exiting a quick-terminal zoom moved the keyboard to the deck session behind the still-"
            f"visible quick card, so typing went into a shell the user cannot see (marker read {owner!r})")

        # Fourth stranding path, from the SAME zoom: a quick shell that EXITS while zoomed. Its frame
        # remains mounted until closeQuick() drops the `.quick` zoom before freeing the surface.
        control_json(env, "surface", "zoom", "show", "--target", "quick", "--json")
        wait_for(lambda: ctx.tree().get("zoomedSurface") == "quick",
                 "the quick terminal did not re-zoom over the control socket")
        type_x11_text("exit", ctx.process.pid)
        press_return(ctx.process.pid)
        wait_for(lambda: not ctx.tree().get("quickVisible") and not ctx.tree().get("zoomedSurface"),
                 "the zoomed quick terminal did not tear its zoom down when its shell exited")
        owner = ctx.owner_after("zoom-exit")
        assert owner == ctx.session_owner, (
            "typing after a ZOOMED quick shell exited did not reach the session terminal — the stale "
            f"zoom host was left on screen over a hidden deck (marker read {owner!r})")

        # Fifth stranding path: closing the DASHBOARD, whose own host held the keyboard and is destroyed
        # by the close — so the hand-back must resolve the SCRATCH the user can see, not the
        # split-or-primary pane behind it. Escape is `onDashboardKey`, the same `closeDashboard()` the
        # `Exit Dashboard` button reaches. This is the step the marker's `AGTERM_PANE` field exists for:
        # the scratch and the pane behind it share a session id, so nothing else tells them apart.
        control_json(env, "session", "scratch", "on", "--target", ctx.session_id, "--json")
        ctx.wait_scratch(True, "the scratch terminal did not open over the control socket")
        owner = ctx.owner_after("scratch")
        assert owner == ctx.scratch_owner, (
            f"the scratch terminal did not take the keyboard when it opened (marker read {owner!r})")
        # MRU respects the flagged-only scope selected by the footer earlier.
        empty = raw_control_json(env, {"cmd": "dashboard", "args": {"mru": True}})
        assert not empty["ok"] and empty.get("error") == "no recent sessions", empty
        control_json(env, "session", "flag", "on", "--target", ctx.session_id, "--json")
        control_json(env, "dashboard", "--mru", "--json")
        wait_for(lambda: ctx.tree().get("dashboardMembers"),
                 "the dashboard did not open over the control socket")
        press_escape(ctx.process.pid)
        wait_for(lambda: not ctx.tree().get("dashboardMembers"), "Escape did not close the dashboard")
        owner = ctx.owner_after("dashboard-close")
        assert owner == ctx.scratch_owner, (
            "closing the dashboard did not hand the keyboard back to the VISIBLE scratch terminal — it "
            "resolved the split-or-primary pane behind it instead, and that pane is not even on screen "
            f"while the scratch is up (marker read {owner!r})")
        # The OTHER leg of the same close: `agtermctl dashboard --close` re-targets nothing of its own,
        # so `closeDashboard(refocus: false)` falls back to `showActive()`'s own focus leg — which is
        # scratch-aware. Dropping that fallback leaves the control path with no focus widget at all.
        control_json(env, "dashboard", "--mru", "--json")
        wait_for(lambda: ctx.tree().get("dashboardMembers"),
                 "the dashboard did not re-open over the control socket")
        control_json(env, "dashboard", "--close", "--json")
        wait_for(lambda: not ctx.tree().get("dashboardMembers"),
                 "dashboard --close did not close the dashboard over the control socket")
        owner = ctx.owner_after("dashboard-control-close")
        assert owner == ctx.scratch_owner, (
            "closing the dashboard over the control socket did not hand the keyboard back to the VISIBLE "
            f"scratch terminal — the refocus:false leg lost its showActive() fallback (marker {owner!r})")
        control_json(env, "session", "scratch", "off", "--target", ctx.session_id, "--json")
        ctx.wait_scratch(False, "the scratch terminal did not hide over the control socket")

        # Sixth stranding path: committing an inline rename with ENTER destroys the entry that still
        # HOLDS focus (the deferred rebuildAfterRename()), leaving the window with no focus widget.
        # Driven from the palette because Linux binds no rename chord and a sidebar-row double-click is
        # not deliverable here — session rows do not receive pointer events at their own, sane extents on
        # this box, the same defect that fails the pre-existing `context-menu` scenario.
        # The footer click above left the sidebar in `flagged` mode, and an inline rename needs its row
        # both RENDERED (flagged lists only flagged sessions, of which there are none) and MAPPED.
        control_json(env, "sidebar", "mode", "tree", "--json")
        control_json(env, "sidebar", "show", "--json")
        wait_for(lambda: ctx.tree().get("sidebarVisible") and ctx.tree().get("sidebarMode") == "tree",
                 "the sidebar did not return to a visible workspace tree over the control socket")
        # `window_title=None`: this scenario has one window, whose title tracks the session name.
        run_palette_action(ctx.app, ctx.process.pid, None, "Rename Session")
        type_x11_text("chrome-focus-renamed", ctx.process.pid)
        press_return(ctx.process.pid)
        wait_for(lambda: any(session["id"] == ctx.session_id
                             and session.get("name") == "chrome-focus-renamed"
                             for session in ctx.sessions()),
                 "the inline rename never committed, so its focus behaviour cannot be asserted")
        owner = ctx.owner_after("rename-commit")
        assert owner == ctx.session_owner, (
            "typing after an inline rename was committed with Enter did not reach the session terminal "
            f"— the rebuild destroyed the focused entry and left focus nowhere (marker read {owner!r})")

        print("OK: chrome buttons and surface teardown leave the keyboard on a surface the user can see")
    except AssertionError:
        describe_tree(ctx.app)
        raise
    finally:
        stop(ctx.process)


def verify_chrome_focus_sidebar(env):
    """Sidebar REFRESHES: every path that destroys or unmaps the widget the keyboard is parked on owes a
    repair, and an in-place update owes leaving the parked position — and the widget itself — alone."""
    ctx = ChromeFocus(env)
    try:
        ctx.setup()
        # The workspace DISCLOSURE triangle is the seam where `focus-on-click = 0` is the only
        # protection: nothing masks a click that moves the keyboard onto sidebar chrome, and every
        # keystroke the user goes on typing then lands on a button instead of the shell.
        wait_for(ctx.sole_nameless_button,
                 "the sidebar never settled on exactly one nameless push button (the disclosure)")
        assert not ctx.workspace().get("collapsed"), (
            "the workspace did not start expanded, so a disclosure click cannot be asserted")
        mouse_click(ctx.sole_nameless_button, ctx.process.pid, button="left")
        wait_for(lambda: ctx.workspace().get("collapsed"),
                 "clicking the workspace disclosure did not collapse the workspace")
        owner = ctx.owner_after("disclosure")
        assert owner == ctx.session_owner, (
            "typing after a workspace-disclosure click did not reach the session terminal — the click "
            f"moved the keyboard onto the disclosure button (marker read {owner!r})")

        # Same button, the other INPUT PATH, where `focus-on-click = 0` is no protection: `can-focus`
        # stays intact so Tab and screen readers keep working, so a keyboard user can hold focus ON the
        # disclosure and Space it — and whatever the toggle does to the sidebar must leave that user's
        # keyboard where he put it.
        ctx.open_search("to enter the focus chain from")
        ctx.shift_tab_until(
            ctx.disclosure_has_keyboard,
            "Shift+Tab from the search entry never landed keyboard focus on the workspace disclosure, so "
            "the activation below would not be the keyboard path this step is about")

        # A trigger the user never asked for: `scheduleSidebarMetadataRefresh` syncs the sidebar on a
        # DEBOUNCE whenever ANY session reports an OSC title/pwd. That sync updates rows in place and
        # detaches nothing, so the assertion is that the parked position SURVIVES.
        # The park has to be the ADD-SESSION button, not the disclosure, and that is what makes this step
        # discriminate: where a refresh DOES detach the focus widget GTK re-homes focus at the next frame
        # on the FIRST focusable widget, which IS the disclosure — a probe parked there recovers onto its
        # own replacement and cannot tell fixed from broken.
        press_x11_key("Tab", ctx.process.pid)
        wait_for(ctx.add_session_has_keyboard,
                 "Tab from the workspace disclosure did not land on the add-session button, so the parked "
                 "position this step is about was never established")

        # Driven over the control socket, because X11 keys would move the very focus under test. The
        # trigger is the OSC 7 (pwd) half of the seam — `sessionDidReportPwd` and `sessionDidReportTitle`
        # schedule the SAME refresh, but only `cwd` has a stable read-back (an OSC 0 title is overwritten
        # by the next prompt within the poll interval). The sequence is EMITTED by the `printf`, never
        # left to the shell: a bare `cd` reports pwd only under shell integration, which CI's container
        # shell lacks, and the URL carries a real hostname because libghostty drops a bare `file:///usr`.
        # The marker file proves the shell RAN it, the tree's `cwd` proves the app INGESTED it — only
        # then is the refresh armed and the settle below meaningful.
        probe_marker = os.path.join(env["AGTERM_STATE_DIR"], "chrome-focus-osc-probe")
        if os.path.exists(probe_marker):
            os.remove(probe_marker)

        def session_cwd():
            return next((session.get("cwd") for session in ctx.sessions()
                         if session["id"] == ctx.session_id), None)

        assert session_cwd() != "/usr", "the session already sits in the probe directory"
        control_json(
            env, "session", "type", "--target", ctx.session_id,
            "cd /usr && printf '\\033]7;file://%s/usr\\033\\\\' \"$(uname -n)\" && : > "
            + shlex.quote(probe_marker) + "\n",
            "--json",
        )
        wait_for(lambda: os.path.exists(probe_marker),
                 "the pwd probe never ran in the session shell, so no metadata refresh was armed")
        wait_for(lambda: session_cwd() == "/usr",
                 "the session never reported the probe's OSC 7 pwd, so no metadata refresh was armed")
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert ctx.add_session_has_keyboard(), (
            "a background shell's pwd report moved the keyboard off the sidebar button the user had "
            "tabbed to — the debounced metadata refresh destroyed it, and GTK re-homed focus on the "
            "first focusable widget instead of leaving the parked position alone")

        # Hand the keyboard back to the disclosure for the Space assertion. Expanding is a list-box
        # SHOW now, so the disclosure survives its own activation and must KEEP the keyboard — a repair
        # here would steal it from the button the keyboard user is standing on. No marker typing: a
        # Space from the still-focused disclosure would toggle the workspace straight back.
        press_x11_key("shift+Tab", ctx.process.pid)
        wait_for(ctx.disclosure_has_keyboard,
                 "Shift+Tab did not return the keyboard to the workspace disclosure")
        assert ctx.workspace().get("collapsed"), (
            "the workspace is not collapsed here, so a Space on the disclosure cannot be asserted")
        press_x11_key("space", ctx.process.pid)
        wait_for(lambda: not ctx.workspace().get("collapsed"),
                 "Space on the keyboard-focused disclosure did not expand the workspace")
        assert ctx.disclosure_has_keyboard(), (
            "activating the workspace disclosure BY KEYBOARD moved the keyboard off it — an expand "
            "destroys nothing, so nothing owes a repair here")
        # Ctrl+Shift+F reaches no handler while a GtkButton holds focus, so the search toggle below
        # needs the keyboard back in the terminal first.
        mouse_click(lambda: next(iter(collect(ctx.app, role="frame")), None), ctx.process.pid,
                    button="left", x_fraction=0.75)
        wait_for(lambda: not ctx.disclosure_has_keyboard(),
                 "clicking the terminal did not take the keyboard off the workspace disclosure")
        ctx.close_search("after the disclosure walks")
        # Put the workspace back the way this step found it, because the steps below park POSITIONALLY:
        # expanded, a long session row is wider than the sidebar's 240px viewport, and a later rebuild
        # scrolls the sidebar horizontally — AT-SPI then reports its buttons left of the viewport and
        # every click on them lands on nothing. Collapsed, the content cannot overflow.
        control_json(env, "workspace", "collapse", "--target", ctx.workspace()["id"], "--json")
        wait_for(lambda: ctx.workspace().get("collapsed"),
                 "the workspace did not collapse again over the control socket")

        # The search bar's icon buttons: clicking Next must leave the keyboard on the search ENTRY, or
        # the next character of the query is swallowed mid-search (Search.swift). The scrollback the
        # query matches is seeded over the socket, not typed: `close_search`'s hand-back is one of the
        # seams this PR changes, and a regression there must not surface as a setup failure here.
        control_json(env, "session", "type", "--target", ctx.session_id, "echo zzq zzq zzq\n", "--json")
        ctx.open_search("for the search-icon step")
        type_x11_text("zzq", ctx.process.pid)
        counted = wait_for(ctx.match_count, "the search bar never reported a match count for the query")
        mouse_click(lambda: actionable(ctx.app, "Next match (Enter)"), ctx.process.pid, button="left")
        wait_for(lambda: ctx.match_count() not in (None, counted),
                 "clicking Next with a real pointer did not move the search selection")
        ctx.assert_typing_reaches_query(
            "the character typed after a real Next click never reached the search entry — the search "
            "icon button kept keyboard focus")
        press_escape(ctx.process.pid)

        # The first CONTROL-DRIVEN refresh: `workspace.focus` (and its `workspace.filter` sibling) sync
        # the sidebar from a socket command, which fires at ANY time — including while the keyboard is
        # Tab-parked on a sidebar button. Both repaint the header in place, so the three arms below all
        # assert the parked button KEEPS the keyboard. No marker typing in any of them: a Space from the
        # still-focused `+` would create a session instead of naming a surface.
        ctx.open_search("to re-enter the focus chain from")
        ctx.shift_tab_until(
            ctx.add_session_has_keyboard,
            "Shift+Tab from the search entry never parked keyboard focus on the add-session button, so "
            "the control-driven syncs below would not be reaching the keyboard's owner")
        # The read leg is the workspace NODE's `focused` membership, not the top-level `workspaceFilter`:
        # the Linux auto-follow projection rebuilds `ControlTree` without carrying that field, so it reads
        # nil here regardless of filter state — an upstream read-back drift, orthogonal to focus.
        workspace_id = ctx.workspace()["id"]
        control_json(env, "workspace", "focus", "on", "--target", workspace_id, "--json")
        wait_for(lambda: ctx.workspace().get("focused"), "workspace.focus on did not mark the workspace")
        assert ctx.add_session_has_keyboard(), (
            "a control-driven workspace.focus moved the keyboard off the parked add-session button — "
            "the header is repainted in place, so nothing is destroyed and nothing owes a repair")

        # The GUI half of the same seam: the footer filter button. `focus-on-click = 0` keeps the CLICK
        # from moving the keyboard, so `toggleWorkspaceFilter` fires with the keyboard still parked on
        # the add-session button — which its in-place sync must leave holding it. The filter is ON here,
        # so the button reads "Show All Workspaces", and its tooltip flip is the read-back.
        mouse_click(lambda: actionable(ctx.app, "Show All Workspaces"), ctx.process.pid, button="left")
        wait_for(lambda: actionable(ctx.app, "Show Only Focused Workspaces"),
                 "clicking the footer filter button did not suspend the workspace filter")
        assert ctx.add_session_has_keyboard(), (
            "clicking the footer filter button moved the keyboard off the parked add-session button")

        # And the `workspace.filter` control arm — an independent call site, not the `workspace.focus` arm
        # wearing another name, so it gets the same parked-keyboard round trip.
        control_json(env, "workspace", "filter", "on", "--json")
        wait_for(lambda: actionable(ctx.app, "Show All Workspaces"),
                 "workspace.filter on did not re-apply the filter (footer tooltip never flipped back)")
        assert ctx.add_session_has_keyboard(), (
            "a control-driven workspace.filter moved the keyboard off the parked add-session button")

        # A status hook can fire while the user is navigating the sidebar. It updates the target's row
        # in place, so the sidebar owes no repair either: the parked button keeps the keyboard, no row
        # is added or dropped, and the collapsed workspace stays collapsed.
        assert ctx.add_session_has_keyboard(), (
            "the keyboard left the add-session button before the session.status arm could park on it")
        session_count_before = len(ctx.sessions())
        control_json(env, "session", "status", "active", "--target", ctx.session_id, "--json")
        wait_for(lambda: next((session.get("status") for session in ctx.sessions()
                              if session["id"] == ctx.session_id), None) == "active",
                 "session.status active did not update the target session")
        assert ctx.add_session_has_keyboard(), (
            "session.status moved the keyboard off the parked add-session button — an in-place row "
            "update must not touch the widget the keyboard is on")
        assert len(ctx.sessions()) == session_count_before, (
            "session.status changed the session count while updating one row in place")
        assert ctx.workspace().get("collapsed"), (
            "session.status expanded the collapsed workspace")
        control_json(env, "session", "status", "idle", "--target", ctx.session_id, "--json")
        # The add-session button still OWNS the keyboard, and Ctrl+Shift+F reaches no handler from a
        # GtkButton, so the next step's search-based re-park needs the terminal focused first.
        mouse_click(lambda: next(iter(collect(ctx.app, role="frame")), None), ctx.process.pid,
                    button="left", x_fraction=0.75)
        wait_for(lambda: not ctx.add_session_has_keyboard(),
                 "clicking the terminal did not take the keyboard off the add-session button")

        # HIDING the sidebar with the keyboard parked inside it is `applySidebarVisibility()`'s repair
        # leg. The parked button is unmapped, not destroyed, so this is the unmapped-focus disjunct of
        # `refocusIfStranded()` — and nothing masks it: no popover, no toplevel reactivation.
        ctx.repark_on_add_session("for the sidebar hide")
        control_json(env, "sidebar", "hide", "--json")
        wait_for(lambda: not ctx.tree().get("sidebarVisible"),
                 "sidebar hide over the control socket did not hide the sidebar")
        owner = ctx.owner_after("sidebar-hide-parked")
        assert owner == ctx.session_owner, (
            "typing after the sidebar was hidden with the keyboard parked on one of its buttons did not "
            f"reach the session terminal — the hide left focus on an unmapped widget (marker {owner!r})")

        print("OK: every sidebar refresh repairs or preserves the keyboard's owner")
    except AssertionError:
        describe_tree(ctx.app)
        raise
    finally:
        stop(ctx.process)


def verify_chrome_focus_popovers(env):
    """POPOVER seams. `focus-on-click = 0` is useless for these: a GtkPopover takes the keyboard on popup
    regardless and hands it to the popover's PARENT on popdown, so the theft happens on the DISMISSAL.

    Only the dismissals that actually strand the keyboard are covered here. A plain dismissal over the
    deck is MASKED on this harness: a popover's grab deactivates the toplevel and its dismissal
    reactivates it, and `becameFrontmost()` refocuses before `"closed"` is even emitted. What survives
    masking is a dismissal over a surface the deck refocus resolves WRONG (a visible quick terminal) or
    over an owner it cannot resolve at all (a live search entry, which is chrome, not a surface).
    """
    ctx = ChromeFocus(env)
    try:
        ctx.setup()
        # The session picker needs a second session to become sensitive, and the selection is put back so
        # the marker still names the session this scenario asserts against.
        control_json(env, "session", "new", "--json")
        background_session_id = next(
            session["id"] for session in ctx.sessions() if session["id"] != ctx.session_id)
        ctx.select_session(ctx.session_id,
                           "the original session did not become active again over the control socket")

        # A picker dismissed over the QUICK TERMINAL: the masking reactivation answers the dismissal, and
        # it must refocus through `focusActiveSurface()` (quick / zoom / dashboard aware) rather than
        # `showActive()`'s deck-only leg. The quick card is an overlay with a 56px top inset, so the
        # header bar stays clickable while it is up.
        press_x11_key("ctrl+grave", ctx.process.pid)
        wait_for(lambda: ctx.tree().get("quickVisible"),
                 "Ctrl+` did not open the quick terminal over the deck")
        ctx.open_session_picker("over the quick terminal")
        press_escape(ctx.process.pid)
        wait_for(lambda: ctx.picker_row() is None, "Escape did not dismiss the session picker")
        owner = ctx.owner_after("quick-picker")
        assert owner == ctx.quick_owner, (
            "dismissing a popover opened over the VISIBLE quick terminal moved the keyboard to the deck "
            f"session behind it, so typing went into a shell the user cannot see (marker read {owner!r})")

        # ROW ACTIVATION over the quick terminal, on the ATTENTION picker: that leg hands the selection to
        # `handleAutoFollow`, shared with the auto-follow TIMER, which deliberately declines to focus
        # while the quick terminal is visible — so the row handler itself must end in
        # `focusActiveSurface()` or nothing returns the keyboard the popup stole. No reactivation answers
        # a row activation on this WM, so nothing masks it.
        ctx.enable_attention_button()
        ctx.open_attention_picker("over the quick terminal")
        row = wait_for(ctx.attention_row, "the attention picker never presented its row")
        activate(row)
        wait_for(lambda: ctx.picker_row() is None,
                 "activating the attention row did not dismiss the picker")
        owner = ctx.owner_after("attention-row-quick")
        assert owner == ctx.quick_owner, (
            "activating an attention-picker row over the VISIBLE quick terminal left the keyboard off "
            f"the quick card the user can see (marker read {owner!r})")
        control_json(env, "session", "status", "idle", "--target", ctx.session_id, "--json")
        control_json(env, "quick", "hide", "--json")
        wait_for(lambda: not ctx.tree().get("quickVisible"),
                 "quick terminal did not hide over the control socket")

        # A popover opened while the user is typing INTO THE SEARCH ENTRY must hand the keyboard back to
        # the ENTRY on dismissal, not to the shell under the still-visible bar. `focusActiveSurface()`
        # resolves surfaces only, so `popupPopover` records the entry as the pre-popover owner at popup
        # time and `detachPopover` restores it BYPASSING its `heldTheKeyboard` test — this WM's masking
        # re-homes the keyboard onto the deck shell before `"closed"` arrives, so that test reads false.
        # Seed the scrollback the query below has to match. Injected over the socket rather than typed,
        # so it does not depend on where the quick terminal's hide left the keyboard.
        control_json(env, "session", "type", "--target", ctx.session_id, "echo zzq zzq zzq\n", "--json")
        ctx.open_counted_query("for the popover-over-search step")
        ctx.open_session_picker("over the search entry")
        press_escape(ctx.process.pid)
        wait_for(lambda: ctx.picker_row() is None, "Escape did not dismiss the picker over the search")
        ctx.assert_typing_reaches_query(
            "the character typed after dismissing a picker over a live search never reached the search "
            "entry — the dismissal handed the keyboard to the shell instead of back to the query")
        press_escape(ctx.process.pid)
        wait_for(lambda: actionable(ctx.app, "Next match (Enter)") is None,
                 "the search bar did not close after the popover-over-search step")

        # A rejected transfer cannot supersede the captured owner. Splitting a background session asks its
        # newly realized right pane to take focus, but GTK refuses because that deck page is not mapped.
        # The still-open picker must therefore restore the live search entry when it dismisses.
        ctx.open_counted_query("for the rejected-background-transfer step")
        ctx.open_session_picker("before the rejected background transfer")
        control_json(env, "session", "split", "on", "--target", background_session_id, "--json")
        wait_for(
            lambda: any(session["id"] == background_session_id and session.get("split")
                        for session in ctx.sessions()),
            "the background session split did not become active",
        )
        press_escape(ctx.process.pid)
        wait_for(lambda: ctx.picker_row() is None,
                 "Escape did not dismiss the picker after the rejected background transfer")
        ctx.assert_typing_reaches_query(
            "a rejected focus grab on a background split erased the picker capture instead of restoring "
            "the live search entry")
        press_escape(ctx.process.pid)
        wait_for(lambda: actionable(ctx.app, "Next match (Enter)") is None,
                 "the search bar did not close after the rejected-background-transfer step")
        control_json(env, "session", "split", "off", "--target", background_session_id, "--json")

        # A pane shell exiting is an implicit repair, not a newer keyboard-owner decision. Keep the
        # capture while the right pane tears down so the picker's dismissal can restore the live query.
        control_json(env, "session", "split", "on", "--target", ctx.session_id, "--json")
        control_json(env, "session", "focus", "left", "--target", ctx.session_id, "--json")
        ctx.open_counted_query("for the automatic-split-exit step")
        ctx.open_session_picker("before the automatic split exit")
        control_json(env, "session", "type", "exit\n", "--target", ctx.session_id,
                     "--pane", "right", "--json")
        wait_for(
            lambda: any(session["id"] == ctx.session_id and not session.get("hasSplit")
                        for session in ctx.sessions()),
            "the right pane did not exit while the search picker was open",
        )
        press_escape(ctx.process.pid)
        wait_for(lambda: ctx.picker_row() is None,
                 "Escape did not dismiss the picker after the automatic split exit")
        ctx.assert_typing_reaches_query(
            "automatic split-exit focus repair erased the picker capture instead of restoring the query")
        press_escape(ctx.process.pid)
        wait_for(lambda: actionable(ctx.app, "Next match (Enter)") is None,
                 "the search bar did not close after the automatic-split-exit step")

        # A deliberate competing transfer supersedes the search owner captured by the picker. Quick
        # invalidates that capture before its grab, so the picker's ordinary Escape dismissal cannot
        # restore the entry behind the visible Quick card.
        ctx.open_counted_query("for the competing-quick dismissal step")
        ctx.open_session_picker("before the competing Quick transfer")
        control_json(env, "quick", "show", "--json")
        wait_for(lambda: ctx.tree().get("quickVisible"),
                 "quick terminal did not open while the search picker was up")
        press_escape(ctx.process.pid)
        wait_for(lambda: ctx.picker_row() is None,
                 "Escape did not dismiss the picker after Quick took focus")
        owner = ctx.owner_after("search-picker-quick-dismiss")
        assert owner == ctx.quick_owner, (
            "dismissing a picker after Quick deliberately took focus restored the search entry behind "
            f"the visible Quick card (marker read {owner!r})")
        control_json(env, "quick", "hide", "--json")
        wait_for(lambda: not ctx.tree().get("quickVisible"),
                 "quick terminal did not hide after the competing-dismissal step")
        ctx.close_search("after the competing-quick dismissal step")

        # The same ownership rule applies to every deliberate terminal transfer, not only Quick.
        # `session split on` reconciles the new pane layout and explicitly grabs the active surface while
        # the search-opened picker still owns the keyboard. Dismissing that picker must not resurrect the
        # older search-entry owner over the newer terminal focus.
        ctx.open_counted_query("for the competing-split dismissal step")
        ctx.open_session_picker("before the competing split transfer")
        control_json(env, "session", "split", "on", "--target", ctx.session_id, "--json")
        wait_for(
            lambda: any(session["id"] == ctx.session_id and session.get("split")
                        for session in ctx.sessions()),
            "session split did not become active while the search picker was up",
        )
        press_escape(ctx.process.pid)
        wait_for(lambda: ctx.picker_row() is None,
                 "Escape did not dismiss the picker after the split transfer")
        owner = ctx.owner_after("search-picker-split-dismiss")
        assert owner in {ctx.session_owner, ctx.split_owner}, (
            "dismissing a picker after session split deliberately focused the terminal restored the "
            f"older search-entry owner instead (marker read {owner!r})")
        control_json(env, "session", "focus", "left", "--target", ctx.session_id, "--json")
        control_json(env, "session", "split", "off", "--target", ctx.session_id, "--json")
        wait_for(
            lambda: any(session["id"] == ctx.session_id and not session.get("split")
                        for session in ctx.sessions()),
            "session split did not close after the competing-dismissal step",
        )
        ctx.close_search("after the competing-split dismissal step")

        # The row-activation repair consumes the same capture independently of `detachPopover`'s normal
        # dismissal leg. Keep the selected session and search alive, activate its attention row after
        # Quick takes focus, and prove the row handler also leaves the deliberate owner alone.
        ctx.open_counted_query("for the competing-quick row-activation step")
        ctx.open_attention_picker("before the competing Quick row activation")
        control_json(env, "quick", "show", "--json")
        wait_for(lambda: ctx.tree().get("quickVisible"),
                 "quick terminal did not open while the attention picker was up")
        row = wait_for(ctx.attention_row,
                       "the attention picker never presented its row before Quick took focus")
        activate(row)
        wait_for(lambda: ctx.picker_row() is None,
                 "activating the attention row did not dismiss the picker after Quick took focus")
        owner = ctx.owner_after("search-picker-quick-activate")
        assert owner == ctx.quick_owner, (
            "activating a picker row after Quick deliberately took focus restored the search entry "
            f"behind the visible Quick card (marker read {owner!r})")
        control_json(env, "quick", "hide", "--json")
        wait_for(lambda: not ctx.tree().get("quickVisible"),
                 "quick terminal did not hide after the competing-activation step")
        ctx.close_search("after the competing-quick row-activation step")
        control_json(env, "session", "status", "idle", "--target", ctx.session_id, "--json")

        # A REPLACEMENT opener carries that capture across its own `refocus: false` dismissal, because
        # re-reading the entry there answers `false` — but the carry holds only while the OUTGOING popover
        # still owns the keyboard. Here a control command grabs the quick terminal while the picker is up,
        # so the flag is stale: honoring it would hand the keyboard to the ENTRY on the replacement's
        # dismissal, stealing it from the surface the user was moved to — the INVERSE theft.
        ctx.open_counted_query("for the stale-carry step")
        ctx.open_session_picker("for the stale-carry step")
        control_json(env, "quick", "show", "--json")
        wait_for(lambda: ctx.tree().get("quickVisible"),
                 "quick terminal did not open over the control socket while the picker was up")
        # That the grab really left the picker is NOT observable from here — while a popover is up its
        # own grab eats every keystroke (no marker lands anywhere) and the deactivated toplevel reports
        # no a11y FOCUSED state. What establishes it is the differential: with the ownership test removed
        # from `searchEntryCaptureSurvives` this step fails, which it could only do if the test had been
        # answering `false`, i.e. if the keyboard had moved off the picker.
        # Re-fire the OPENING button to replace the picker with a fresh one. `activate()`, not
        # `mouse_click`: a real click on that button is a click-away that GTK answers by dismissing the
        # picker, leaving no REPLACEMENT to test. `picker_row()` resolves the button itself while its
        # popover is up (see `attention_row`) — the header toggle carries no name of its own, so GTK4
        # derives one from its descendants, popover row included.
        activate(wait_for(ctx.picker_row, "the session picker's opening button never resolved"))
        time.sleep(1.0)
        # A REPLACEMENT, not a dismissal: without a second popup nothing reads the carry and the marker
        # below would read `quick_owner` for the wrong reason.
        assert ctx.picker_row() is not None, (
            "re-firing the opening button took the picker down instead of replacing it, so no "
            "replacement opener ran and the assertion below cannot discriminate")
        press_escape(ctx.process.pid)
        wait_for(lambda: ctx.picker_row() is None, "Escape did not dismiss the replacement picker")
        owner = ctx.owner_after("stale-carry")
        assert owner == ctx.quick_owner, (
            "dismissing a picker that REPLACED one opened over a live search restored the search entry, "
            "taking the keyboard off the quick terminal a control command had focused while the first "
            f"picker was up (marker read {owner!r})")
        control_json(env, "quick", "hide", "--json")
        wait_for(lambda: not ctx.tree().get("quickVisible"),
                 "quick terminal did not hide after the stale-carry step")
        ctx.close_search("after the stale-carry step")

        # A control-driven sidebar sync arriving while a picker is OPEN reaches the dismissal INSIDE
        # `syncSidebar()`, which detaches with `refocus: false` (a grab there would re-enter the sync)
        # and repairs at its tail. That tail must ALSO honor `popupPopover`'s search-entry capture,
        # which the `refocus: false` detach consumes without restoring — so the capture is read BEFORE
        # the dismissals and the tail restores the ENTRY first, falling back to the surface repair.
        # `updateAttentionButton` is the dismissal under test: it takes an open attention picker down as
        # soon as the attention set empties.
        ctx.open_counted_query("for the in-sync-over-search step")
        ctx.open_attention_picker("over the search entry")
        control_json(env, "session", "status", "idle", "--target", ctx.session_id, "--json")
        wait_for(lambda: ctx.picker_row() is None,
                 "a control-driven sync did not take down the attention picker opened over the search")
        ctx.assert_typing_reaches_query(
            "the character typed after an in-sync dismissal of a picker opened over a live search "
            "never reached the search entry — the sync's tail repaired the keyboard into the shell "
            "instead of back to the query")
        press_escape(ctx.process.pid)
        wait_for(lambda: actionable(ctx.app, "Next match (Enter)") is None,
                 "the search bar did not close after the in-sync-over-search step")

        # A picker ROW ACTIVATION that KEEPS the selection must honor the capture too: the attention
        # picker names the already-selected session (`attentionSessions` does not filter it out, unlike
        # the recent leg), and `selectSession` ends a live search only on a selection CHANGE — so the bar
        # is still up after activating that row, and the handler (which dismisses with `refocus: false`,
        # consuming the capture) must restore the ENTRY rather than run its unconditional surface grab.
        ctx.open_counted_query("for the same-selection-row step")
        ctx.open_attention_picker("over the search entry for the same-selection-row step")
        row = wait_for(ctx.attention_row,
                       "the attention picker never presented its row over the search entry")
        activate(row)
        wait_for(lambda: ctx.picker_row() is None,
                 "activating the already-selected session's attention row did not dismiss the picker")
        ctx.assert_typing_reaches_query(
            "the character typed after activating the already-selected session's attention row over a "
            "live search never reached the search entry — the row handler repaired the keyboard into the "
            "shell under the still-visible bar")
        press_escape(ctx.process.pid)
        wait_for(lambda: actionable(ctx.app, "Next match (Enter)") is None,
                 "the search bar did not close after the same-selection-row step")
        control_json(env, "session", "status", "idle", "--target", ctx.session_id, "--json")

        print("OK: every popover dismissal leaves the keyboard on the surface or entry that owned it")
    except AssertionError:
        describe_tree(ctx.app)
        raise
    finally:
        stop(ctx.process)


def verify_recent_clear(env):
    """The Linux palette and control socket clear the same app-wide recent-closed store."""
    process, app = launch(env)
    try:
        created = control_json(env, "session", "new", "--json")["result"]["id"]
        control_json(env, "session", "close", "--target", created, "--json")

        palette, search = open_palette(app, process.pid)
        assert search.get_editable_text_iface().set_text_contents("Clear Recent Items")
        wait_for(
            lambda: ["Clear Recent Items"] in palette_row_labels(palette),
            "Clear Recent Items did not appear after closing a session",
        )
        press_return(process.pid, window_title="Command Palette")
        wait_for(
            lambda: not named(app, "Command Palette", role="frame"),
            "the palette did not close after clearing recent items",
        )

        palette, search = open_palette(app, process.pid)
        assert search.get_editable_text_iface().set_text_contents("Clear Recent Items")
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert ["Clear Recent Items"] not in palette_row_labels(palette), (
            "Clear Recent Items remained visible after it cleared the history"
        )
        press_escape(process.pid, window_title="Command Palette")

        created = control_json(env, "session", "new", "--json")["result"]["id"]
        control_json(env, "session", "close", "--target", created, "--json")
        before = control_json(env, "recent", "list", "--json")["result"]["recent"]
        assert len(before) == 1, before
        response = control_json(env, "recent", "clear", "--json")
        assert response["ok"], response
        assert control_json(env, "recent", "list", "--json")["result"].get("recent", []) == []
        print("OK: palette and control clear recently closed items")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_control_picker(env):
    """A prefilled query and selection reach GTK; an empty item list accepts a custom answer."""
    process, app = launch(env)
    try:
        items = [{"id": "alpha", "label": "Alpha"},
                 {"id": "bravo", "label": "Bravo"},
                 {"id": "broom", "label": "Broom"}]
        rejected = raw_control_json(env, {
            "cmd": "pick.open", "args": {"items": items, "selection": "missing"},
        })
        assert not rejected["ok"] and rejected["error"] == "pick select must name an item id"

        opened = raw_control_json(env, {
            "cmd": "pick.open", "args": {"items": items, "query": "br", "selection": "broom"},
        })
        assert opened["ok"], opened
        picker = wait_for(lambda: named(app, "Select", role="frame"), "control picker did not open")
        wait_for(lambda: palette_row_labels(picker) == [["Bravo"], ["Broom"]],
                 "prefilled picker query did not filter to Bravo and Broom")
        press_return(process.pid, window_title="Select")
        picked = raw_control_json(env, {"cmd": "pick.result", "target": opened["result"]["id"]})
        assert picked["result"]["pick"]["result"] == "picked", picked
        assert picked["result"]["pick"]["id"] == "broom", picked
        wait_for(lambda: not named(app, "Select", role="frame"), "answered picker stayed open")

        opened = raw_control_json(env, {
            "cmd": "pick.open", "args": {"items": [{"id": "a", "label": "Alpha", "search": "alias"},
                                                  {"id": "b", "label": "Beta"}], "query": "alias"},
        })
        assert opened["ok"], opened
        picker = wait_for(lambda: named(app, "Select", role="frame"), "alias picker did not open")
        wait_for(lambda: palette_row_labels(picker) == [["Alpha"]], "hidden search failed or leaked into labels")
        press_return(process.pid, window_title="Select")
        wait_for(lambda: not named(app, "Select", role="frame"), "alias picker stayed open")
        picked = raw_control_json(env, {"cmd": "pick.result", "target": opened["result"]["id"]})
        assert picked["result"]["pick"]["id"] == "a", picked

        opened = raw_control_json(env, {
            "cmd": "pick.open", "args": {"items": [], "allowCustom": True, "query": "free answer"},
        })
        assert opened["ok"], opened
        picker = wait_for(lambda: named(app, "Select", role="frame"), "custom picker did not open")
        wait_for(lambda: palette_row_labels(picker) == [['Use "free answer"']],
                 "custom answer row did not appear")
        press_return(process.pid, window_title="Select")
        custom = raw_control_json(env, {"cmd": "pick.result", "target": opened["result"]["id"]})
        assert custom["result"]["pick"]["result"] == "custom", custom
        assert custom["result"]["pick"]["query"] == "free answer", custom
        print("OK: control picker query, selection, validation, and empty-list custom answer")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)


def verify_auto_follow(env, state):
    auto_state = state + "-auto-follow"
    os.makedirs(auto_state)
    auto_env = dict(
        env,
        AGTERM_STATE_DIR=auto_state,
        AGTERM_CONTROL_SOCKET=os.path.join(auto_state, "agterm.sock"),
        AGTERM_APP_ID="io.github.melonamin.agterm.atspi.autofollow",
    )
    with open(os.path.join(auto_state, "settings.json"), "w", encoding="utf-8") as destination:
        json.dump({"autoFollowAttention": "s5"}, destination)

    process, app = launch(auto_env)
    try:
        tree = control_json(auto_env, "tree", "--json")["result"]["tree"]
        blocked_id = tree["workspaces"][0]["sessions"][0]["id"]
        subprocess.run(
            [CTL, "session", "new", "--socket", auto_env["AGTERM_CONTROL_SOCKET"]],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=auto_env,
        )
        def set_status(status):
            subprocess.run(
                [
                    CTL, "session", "status", status, "--target", blocked_id,
                    "--socket", auto_env["AGTERM_CONTROL_SOCKET"],
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=auto_env,
            )

        def auto_followed():
            sessions = control_json(auto_env, "tree", "--json")["result"]["tree"]["workspaces"][0]["sessions"]
            return next((session for session in sessions if session["id"] == blocked_id), {}).get("active")

        wait_for(
            lambda: preferences_window(app),
            "startup Preferences dialog did not open for auto-follow test",
        )
        set_status("blocked")
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert not auto_followed(), "auto-follow changed sessions while Preferences was open"
        press_escape(process.pid)
        wait_for(lambda: not preferences_window(app), "Preferences did not close")
        set_status("idle")
        selected_id = next(session["id"] for session in
                           control_json(auto_env, "tree", "--json")["result"]["tree"]["workspaces"][0]["sessions"]
                           if session.get("active"))
        ask = raw_control_json(auto_env, {
            "cmd": "ask.open", "target": selected_id,
            "args": {"title": "Auto-follow GUI ask", "style": "gui",
                     "buttons": [{"id": "stay", "label": "Stay here"}]},
        })
        assert ask["ok"], ask
        wait_for(lambda: named(app, "Auto-follow GUI ask", role="frame"),
                 "GUI ask did not open for auto-follow test")
        set_status("blocked")
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert not auto_followed(), "auto-follow changed sessions while a GUI ask was open"
        assert raw_control_json(auto_env, {"cmd": "ask.result", "target": ask["result"]["id"]})[
            "result"]["ask"]["result"] == "pending", "auto-follow cancelled the GUI ask"
        assert raw_control_json(auto_env, {"cmd": "ask.cancel", "target": ask["result"]["id"]})["ok"]
        print("OK: GTK/GLib auto-follow pauses for Preferences and GUI asks")
    finally:
        stop(process)


def main():
    for path in (BIN, CTL):
        if not os.path.exists(path):
            print(f"FAIL: required build product is missing: {path}")
            return 2

    scenario = os.environ.get("AGTERM_ATSPI_SCENARIO")
    if scenario is None:
        failures = []
        scenarios = (
            "normal", "upstream-controls", "upstream-v0391", "upstream-v0400", "upstream-v0411", "upstream-v0430", "sidebar-v0400", "links-v0400", "remote-v0391", "html-overlay", "overlay-visual", "live-restart", "live-fish-restart", "live-command-restart",
            "v0430-gui", "v0430-input", "v0430-sidebar", "v0441", "v0472", "v0480", "live-wait-output", "live-control-memory", "live-scratch",
            "v0441-audit-gui", "v0441-audit-live", "v0441-audit-transfers", "v0441-audit-pages", "v0441-audit-capture",
            "startup-environment",
            "dashboard-modal", "context-menu",
            "window-key-dispatch",
            "split-exit", "split-primary-exit", "split-ratio-restore", "window-ownership", "preferences-pages",
            "notification-reveal", "notification-focus", "session-pickers",
            "session-switch-commit", "session-switch-zoom", "session-switch-scroll",
            "session-switch-sessionless", "session-switch-leader", "leader-repeat", "session-switch-entry",
            "session-switch-deactivate", "child-gdk-env",
            "child-gdk-env-inverted",
            "custom-command-failures", "remote-presentation", "control-hooks",
            "surface-lifetimes", "surface-failures", "gl-teardown", "gl-teardown-glx", "gl-teardown-quarantine",
            "gl-teardown-quarantine-close",
            "background-overlay-grid", "background-sessions", "zoom-floating-overlay",
            "sidebar-row-height", "companion-layout", "companion-identity", "ibus-lifecycle",
            "sidebar-narrow-clipping",
            "sidebar-width-floor",
            "sidebar-click-rename", "sidebar-session-drag", "sidebar-workspace-drag",
            "sidebar-incremental",
            "sidebar-multiselect",
            "chrome-focus-buttons", "chrome-focus-sidebar", "chrome-focus-popovers",
            "recent-clear", "control-picker", "control-ask", "ask-visual", "palette-lifecycle", "palette-rename-reactivation", "rename-other-session-exit", "palette-layout-navigation",
            "clipboard-osc52",
            "auto-follow", "hidden-toolbar", "desktop-actions",
            "theme-many-sessions",
        )
        selected = os.environ.get("AGTERM_ATSPI_SCENARIOS")
        selected = selected.split(",") if selected else scenarios
        unknown = set(selected) - set(scenarios)
        if unknown:
            raise ValueError("unknown GTK scenarios: " + ", ".join(sorted(unknown)))
        for child_scenario in selected:
            child_env = dict(os.environ, AGTERM_ATSPI_SCENARIO=child_scenario)
            result = subprocess.run([sys.executable, __file__], env=child_env)
            if result.returncode != 0:
                failures.append((child_scenario, result.returncode))
        if failures:
            print("FAILED: " + ", ".join(f"{name} ({code})" for name, code in failures))
            return failures[0][1]
        print("PASS")
        return 0

    root = tempfile.mkdtemp(prefix="agterm-atspi-")
    home = os.path.join(root, "home")
    state = os.path.join(root, "state")
    os.makedirs(os.path.join(home, ".claude"))
    os.makedirs(os.path.join(home, ".codex"))
    os.makedirs(state)
    socket = os.path.join(state, "agterm.sock")
    env = dict(
        os.environ,
        HOME=home,
        AGTERM_STATE_DIR=state,
        AGTERM_CONTROL_SOCKET=socket,
        AGTERM_RESOURCE_ROOT=RESOURCE_ROOT,
        AGTERM_APP_ID=f"io.github.melonamin.agterm.atspi.{scenario.replace('-', '_')}",
        PATH="/usr/bin:/bin",
    )
    # Running the suite from inside an agterm session would otherwise bake the outer session identity into
    # the app-under-test shells. It could also let a child without an explicit SurfaceEnvironment inherit
    # the real app's control socket. The focus scenarios use these identifiers to determine surface ownership.
    for inherited in (
        "AGTERM_SESSION_ID", "AGTERM_WINDOW_ID", "AGTERM_WORKSPACE_ID", "AGTERM_PANE",
        "AGTERM_PANE_ID", "AGTERM_SOCKET", "AGTERM_ENABLED",
    ):
        env.pop(inherited, None)

    # Keep ordinary scenarios free of ambient renderer overrides. The dedicated inversion scenario installs
    # a deterministic `all` fixture after this scrub and proves both the app's normalization and child restore.
    for gdk_variable in ("GDK_DISABLE", "GDK_DEBUG"):
        env.pop(gdk_variable, None)
    inverted_assignment = None
    if scenario == "child-gdk-env-inverted":
        variable, required, original, normalized = gdk_inversion_fixture(env)
        env[variable] = original
        normalized_tokens = set(normalized.lower().split(","))
        assert "all" in normalized_tokens
        assert not normalized_tokens.intersection(required)
        inverted_assignment = f"agterm: setting {variable}={normalized}"
    if scenario in ("preferences-pages", "auto-follow"):
        # Page inspection and auto-follow need an already-mapped modal while another process owns focus.
        env["AGTERM_ATSPI_OPEN_PREFERENCES"] = "general"
    if scenario == "split-primary-exit":
        # Poison freed memory so a use-after-free on a promoted pane cannot read as still-valid.
        env["MALLOC_PERTURB_"] = "170"
    try:
        Atspi.init()
        if scenario == "normal":
            verify_normal_toolbar(env, state, home)
        elif scenario == "window-key-dispatch":
            verify_window_key_dispatch(env)
        elif scenario == "split-ratio-restore":
            from atspi_split_ratio import verify_split_ratio_restore
            verify_split_ratio_restore(env, state)
        elif scenario == "upstream-controls":
            verify_upstream_control_parity(env)
        elif scenario == "upstream-v0391":
            from atspi_v0391 import verify_v0391
            verify_v0391(env, state)
        elif scenario == "upstream-v0400":
            from atspi_v0400 import verify_v0400
            verify_v0400(env, state)
        elif scenario == "upstream-v0411":
            from atspi_v0411 import verify_v0411
            verify_v0411(env, state)
        elif scenario == "v0480":
            from atspi_v0480 import verify_v0480
            verify_v0480(env, state)
        elif scenario == "v0472":
            from atspi_v0472 import verify_v0472
            verify_v0472(env, state)
        elif scenario == "v0441":
            from atspi_v0441 import verify_v0441
            verify_v0441(env, state)
        elif scenario == "v0441-audit-gui":
            from atspi_v0441_audit import verify_gui
            verify_gui(env, state)
        elif scenario == "v0441-audit-live":
            from atspi_v0441_audit import verify_live
            verify_live(env, state)
        elif scenario == "v0441-audit-transfers":
            from atspi_v0441_transfers import verify_transfers
            verify_transfers(env, state)
        elif scenario == "v0441-audit-pages":
            from atspi_v0441_pages import verify_pages
            verify_pages(env, state)
        elif scenario == "v0441-audit-late-restart":
            from atspi_v0441_late_restart import verify_late_restart
            verify_late_restart(env, state)
        elif scenario == "v0441-audit-capture":
            from atspi_v0441_capture import verify_capture
            verify_capture(env, state)
        elif scenario == "v0441-audit-upgrade":
            from atspi_v0441_upgrade import verify_upgrade
            verify_upgrade(env, state)
        elif scenario == "v0430-input":
            from atspi_v0430_input import verify_input_v0430
            verify_input_v0430(env, state)
        elif scenario == "v0430-sidebar":
            from atspi_v0430_sidebar import verify_sidebar_v0430
            verify_sidebar_v0430(env, state)
        elif scenario == "v0430-gui":
            from atspi_v0430_gui import verify_v0430_gui
            verify_v0430_gui(env, state)
        elif scenario == "upstream-v0430":
            from atspi_v0430 import verify_v0430
            verify_v0430(env, state)
        elif scenario in ("remote-v0430", "v0430-viewers", "v0430-history", "v0441-remote"):
            from atspi_v0430_remote import verify_v0430_remote
            verify_v0430_remote(env, state, acceptance=scenario == "v0430-viewers", history_only=scenario == "v0430-history",
                               v0441_only=scenario == "v0441-remote")
        elif scenario == "sidebar-v0400":
            from atspi_v0400_sidebar import verify_sidebar_v0400
            verify_sidebar_v0400(env, state)
        elif scenario == "links-v0400":
            from atspi_v0400_links import verify_links_v0400
            verify_links_v0400(env, state)
        elif scenario == "companion-layout":
            from atspi_companion_layout import verify_companion_layout
            verify_companion_layout(env, state)
        elif scenario == "ibus-lifecycle":
            from atspi_ibus_lifecycle import verify_ibus_lifecycle
            verify_ibus_lifecycle(env)
        elif scenario == "companion-identity":
            from atspi_companion_identity import verify_companion_identity
            verify_companion_identity(env)
        elif scenario in ("remote-v0391", "remote-gui-catalog"):
            from atspi_v0391_remote import verify_remote_v0391
            verify_remote_v0391(env, state, catalog_only=scenario == "remote-gui-catalog")
        elif scenario == "html-overlay":
            from atspi_html_overlay import verify_html_overlay
            verify_html_overlay(env, state)
            from atspi_html_v0351 import verify_html_v0351
            verify_html_v0351(env, state)
        elif scenario == "overlay-visual":
            from atspi_overlay_visual import verify_overlay_visual
            verify_overlay_visual(env, state)
        elif scenario in ("live-restart", "live-fish-restart", "live-command-restart"):
            from atspi_restart_v0351 import verify_restart_v0351
            if scenario == "live-fish-restart":
                env = dict(env, AGTERM_TEST_LOGIN_SHELL="/usr/bin/fish")
            if scenario == "live-command-restart":
                env = dict(env, AGTERM_TEST_COMMAND_SHELL="/usr/bin/fish")
            verify_restart_v0351(env, state)
        elif scenario == "live-wait-output":
            from atspi_live_wait_output import verify_live_wait_output
            verify_live_wait_output(env, state)
        elif scenario == "live-control-memory":
            from atspi_live_control_memory import verify_live_control_memory
            verify_live_control_memory(env, state)
        elif scenario == "live-scratch":
            from atspi_v0430 import verify_live_scratch
            verify_live_scratch(env, state)
        elif scenario == "startup-environment":
            from atspi_startup_environment import verify_startup_environment
            verify_startup_environment(env, state)
        elif scenario == "control-ask":
            verify_control_ask(env)
        elif scenario == "ask-visual":
            from atspi_ask_visual import verify_ask_visual
            verify_ask_visual(env, state)
        elif scenario == "palette-lifecycle":
            from atspi_palette_lifecycle import verify_palette_lifecycle
            verify_palette_lifecycle(env)
        elif scenario == "palette-rename-reactivation":
            from atspi_palette_rename import verify_palette_rename_reactivation
            verify_palette_rename_reactivation(env)
        elif scenario == "rename-other-session-exit":
            from atspi_palette_rename import verify_rename_survives_other_session_exit
            verify_rename_survives_other_session_exit(env)
        elif scenario == "palette-layout-navigation":
            from atspi_palette_layout import verify_palette_layout_navigation
            verify_palette_layout_navigation(env)
        elif scenario == "clipboard-osc52":
            from atspi_clipboard_osc52 import verify_clipboard_osc52
            verify_clipboard_osc52(env)
        elif scenario == "dashboard-modal":
            verify_dashboard_modal(env)
        elif scenario == "context-menu":
            verify_context_menu(env)
        elif scenario == "split-exit":
            verify_split_exit_sidebar(env)
        elif scenario == "split-primary-exit":
            verify_split_primary_exit(env)
        elif scenario == "window-ownership":
            verify_window_callback_ownership(env)
        elif scenario == "notification-reveal":
            verify_notification_reveal(env)
        elif scenario == "notification-focus":
            verify_notification_focus_policy(env)
        elif scenario == "child-gdk-env":
            verify_child_gdk_environment(env)
        elif scenario == "child-gdk-env-inverted":
            verify_child_gdk_environment(env, inverted_assignment)
        elif scenario == "notification-banner":
            verify_notification_banner_round_trip(env)
        elif scenario == "custom-command-failures":
            verify_custom_command_failures(env)
        elif scenario == "remote-presentation":
            verify_remote_presentation(env)
        elif scenario == "control-hooks":
            verify_control_hooks(env)
        elif scenario == "surface-lifetimes":
            verify_surface_configuration_lifetimes(env)
        elif scenario == "surface-failures":
            verify_surface_failure_diagnostics(env)
        elif scenario == "gl-teardown":
            from atspi_gl_teardown import verify_gl_teardown
            verify_gl_teardown(env, state, scenario)
        elif scenario == "gl-teardown-glx":
            from atspi_gl_teardown import verify_gl_teardown
            verify_gl_teardown(env, state, scenario, require_api="glx")
        elif scenario == "gl-teardown-quarantine":
            from atspi_gl_teardown import verify_gl_teardown_quarantine
            verify_gl_teardown_quarantine(env, state)
        elif scenario == "gl-teardown-quarantine-close":
            from atspi_gl_teardown import verify_gl_teardown_quarantine_close
            verify_gl_teardown_quarantine_close(env, state)
        elif scenario == "background-sessions":
            from atspi_background_sessions import verify_background_sessions
            verify_background_sessions(env, state)
        elif scenario == "background-overlay-grid":
            # Function-local: this harness re-execs itself per scenario, so it runs as `__main__` and
            # the sibling's `from atspi_smoke import …` loads a SECOND copy of this file; a module-scope
            # import would re-enter that copy while it is still initializing.
            from atspi_surface_grid import verify_background_overlay_grid
            verify_background_overlay_grid(env)
        elif scenario == "zoom-floating-overlay":
            from atspi_zoom_floating_overlay import verify_zoom_floating_overlay
            verify_zoom_floating_overlay(env)
        elif scenario == "sidebar-row-height":
            verify_sidebar_row_height_follows_font_size(env)
        elif scenario == "sidebar-narrow-clipping":
            verify_sidebar_narrow_clipping(env)
        elif scenario == "sidebar-width-floor":
            verify_sidebar_width_floor(env)
        elif scenario == "sidebar-click-rename":
            verify_sidebar_click_and_rename(env)
        elif scenario == "sidebar-incremental":
            verify_sidebar_incremental(env)
        elif scenario == "sidebar-session-drag":
            verify_sidebar_session_drag(env)
        elif scenario == "sidebar-workspace-drag":
            verify_sidebar_workspace_drag(env)
        elif scenario == "sidebar-multiselect":
            verify_sidebar_multiselect_collapse(env)
        elif scenario == "preferences-pages":
            verify_preferences_pages(env, home)
        elif scenario == "chrome-focus-buttons":
            verify_chrome_focus_buttons(env)
        elif scenario == "chrome-focus-sidebar":
            verify_chrome_focus_sidebar(env)
        elif scenario == "chrome-focus-popovers":
            verify_chrome_focus_popovers(env)
        elif scenario == "auto-follow":
            verify_auto_follow(env, state)
        elif scenario == "recent-clear":
            verify_recent_clear(env)
        elif scenario == "control-picker":
            verify_control_picker(env)
        elif scenario == "session-pickers":
            verify_session_pickers(env, state)
        elif scenario == "session-switch-commit":
            verify_session_switch_commit(env)
        elif scenario == "session-switch-zoom":
            verify_session_switch_zoom(env)
        elif scenario == "session-switch-scroll":
            verify_session_switch_scroll(env)
        elif scenario == "session-switch-sessionless":
            verify_session_switch_sessionless(env)
        elif scenario == "session-switch-leader":
            verify_session_switch_leader(env)
        elif scenario == "leader-repeat":
            from atspi_leader_v0351 import verify_leader_repeat
            verify_leader_repeat(env)
        elif scenario == "session-switch-entry":
            verify_session_switch_entry(env)
        elif scenario == "session-switch-deactivate":
            verify_session_switch_deactivate(env)
        elif scenario == "hidden-toolbar":
            verify_hidden_toolbar(env, state)
        elif scenario == "desktop-actions":
            from atspi_desktop_actions import verify_desktop_actions
            verify_desktop_actions(env)
        elif scenario == "theme-many-sessions":
            from atspi_theme_many_sessions import verify_theme_many_sessions
            verify_theme_many_sessions(env)
        else:
            raise ValueError(f"unknown AT-SPI scenario: {scenario}")
        print(f"PASS: {scenario}")
        return 0
    except (AssertionError, subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError, ValueError) as error:
        traceback.print_exc()
        print(f"FAIL: {error}")
        return 1
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
