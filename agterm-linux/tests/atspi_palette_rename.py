"""An inline rename keeps the keyboard until the user ends it."""

import os
import signal
import subprocess
import time

from atspi_smoke import (NEGATIVE_SETTLE_SECONDS, Atspi, collect, control_json, describe_tree, editable_descendant,
                         focus_accessible_window, keyboard_owner, launch, named, open_palette, palette_row_labels, press_return,
                         run_palette_action, stop, type_x11_text, wait_for, window_list, window_tree)


def rename_entry(frame):
    for row in collect(frame, role="list item"):
        entry = editable_descendant(row)
        if entry:
            return entry
    return None


def frame_active(frame):
    return frame.get_state_set().contains(Atspi.StateType.ACTIVE)


def session_name(env, window_id, session_id):
    for workspace in window_tree(env, window_id)["workspaces"]:
        for session in workspace["sessions"]:
            if session["id"] == session_id:
                return session.get("name")
    return None


def has_split(env, window_id, session_id):
    return any(session["id"] == session_id and session.get("hasSplit")
               for workspace in window_tree(env, window_id)["workspaces"] for session in workspace["sessions"])


def verify_palette_rename_reactivation(env):
    wm_pid = int(os.environ["AGTERM_UI_WM_PID"])
    process, app = launch(env)
    wm_paused = False
    try:
        window_id = wait_for(
            lambda: next((item["id"] for item in window_list(env) if item["open"]), None),
            "the window was not registered",
        )
        session_id = window_tree(env, window_id)["workspaces"][0]["sessions"][0]["id"]
        control_json(env, "session", "rename", "rename-primary", "--target", session_id, "--json")
        frame = wait_for(lambda: named(app, "rename-primary", role="frame"),
                         "the window did not expose its session title")
        palette, search = open_palette(app, process.pid, "rename-primary")
        assert search.get_editable_text_iface().set_text_contents("Rename Session")
        wait_for(lambda: any(labels[:1] == ["Rename Session"] for labels in palette_row_labels(palette))
                 and not named(palette, "About agterm"),
                 "Rename Session did not become the selected palette result")
        focus_accessible_window(palette, process.pid)
        # Off every window, so the X server's own focus revert cannot activate the agterm window early.
        subprocess.run(["xdotool", "mousemove", "1439", "899"], check=True)
        time.sleep(0.5)

        # A Wayland compositor can activate the window only after the rename entry took the keyboard.
        # Pausing the window manager gives X11 the same order: its focus fallback waits until it resumes.
        os.kill(wm_pid, signal.SIGSTOP)
        wm_paused = True
        subprocess.run(["xdotool", "key", "--clearmodifiers", "Return"], check=True)
        wait_for(lambda: not named(app, "Command Palette", role="frame"),
                 "the command palette did not close after Rename Session")
        wait_for(lambda: rename_entry(frame), "the palette action did not open the inline rename entry")
        assert not frame_active(frame), (
            "the window became active before the window manager resumed, so the late activation is not tested")
        os.kill(wm_pid, signal.SIGCONT)
        wm_paused = False
        wait_for(lambda: frame_active(frame), "the window did not become active again")
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        assert rename_entry(frame), (
            "the late activation closed the palette's inline rename: becameFrontmost() moved the keyboard "
            "to the terminal and the entry's focus-leave commit kept the old name")

        type_x11_text("rename-done", process.pid, window_title="rename-primary")
        press_return(process.pid, window_title="rename-primary")
        wait_for(lambda: session_name(env, window_id, session_id) == "rename-done",
                 "the inline rename did not commit the typed name")
        print("OK: a palette rename survives the window's late activation and commits the typed name")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        if wm_paused:
            os.kill(wm_pid, signal.SIGCONT)
        stop(process)


def verify_rename_survives_other_session_exit(env):
    process, app = launch(env)
    try:
        window_id = wait_for(
            lambda: next((item["id"] for item in window_list(env) if item["open"]), None),
            "the window was not registered",
        )
        first = window_tree(env, window_id)["workspaces"][0]["sessions"][0]["id"]
        control_json(env, "session", "rename", "exit-keep", "--target", first, "--json")
        other = control_json(env, "session", "new", "--name", "exit-other", "--json")["result"]["id"]
        successor = control_json(env, "session", "new", "--name", "exit-next", "--no-select", "--json")["result"]["id"]
        time.sleep(2)
        control_json(env, "session", "select", "--target", first, "--json")
        frame = wait_for(lambda: named(app, "exit-keep", role="frame"), "the window title did not follow exit-keep")
        run_palette_action(app, process.pid, None, "Rename Session")
        wait_for(lambda: rename_entry(frame), "the palette did not open the inline rename entry")
        control_json(env, "session", "type", "exit\n", "--target", other, "--json")
        wait_for(lambda: session_name(env, window_id, other) is None, "the other session's shell did not exit")
        time.sleep(NEGATIVE_SETTLE_SECONDS)
        entry = rename_entry(frame)
        assert entry, "a shell exiting in another session closed the open rename"

        type_x11_text("exit-renamed", process.pid, window_title="exit-keep")
        press_return(process.pid, window_title="exit-keep")
        wait_for(lambda: session_name(env, window_id, first) == "exit-renamed",
                 "the inline rename did not commit the typed name")

        name = "exit-renamed"
        for pane in ("right", "left"):
            control_json(env, "session", "split", "on", "--target", first, "--json")
            wait_for(lambda: has_split(env, window_id, first), "the selected session did not split")
            time.sleep(2)
            run_palette_action(app, process.pid, None, "Rename Session")
            wait_for(lambda: rename_entry(frame), "the palette did not open the inline rename entry")
            control_json(env, "session", "type", "exit\n", "--target", first, "--pane", pane, "--json")
            wait_for(lambda: not has_split(env, window_id, first), f"the {pane} pane's shell did not exit")
            time.sleep(NEGATIVE_SETTLE_SECONDS)
            assert rename_entry(frame), f"the selected session's {pane} pane exiting closed the open rename"
            title, name = name, f"exit-{pane}-renamed"
            type_x11_text(name, process.pid, window_title=title)
            press_return(process.pid, window_title=title)
            wait_for(lambda: session_name(env, window_id, first) == name,
                     f"the rename did not commit after the {pane} pane exited")
            owner = keyboard_owner(os.path.join(env["AGTERM_STATE_DIR"], f"rename-{pane}-owner"), process.pid)
            assert owner and owner.startswith(f"owner={first}/"), (
                f"committing the rename did not hand the keyboard to the surviving pane (marker read {owner!r})")

        control_json(env, "session", "type", "exit\n", "--target", first, "--json")
        wait_for(lambda: session_name(env, window_id, first) is None, "the selected session's shell did not exit")
        owner = keyboard_owner(os.path.join(env["AGTERM_STATE_DIR"], "rename-exit-owner"), process.pid)
        assert owner and owner.startswith(f"owner={successor}/"), (
            f"the selected session's exit left the keyboard off the session that replaced it (marker read {owner!r})")
        print("OK: a shell exiting in another session leaves the open rename alone, and the selected one's exit "
              "still hands the keyboard on")
    except AssertionError:
        describe_tree(app)
        raise
    finally:
        stop(process)
