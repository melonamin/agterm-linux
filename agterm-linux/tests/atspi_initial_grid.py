import json
import os

from atspi_smoke import launch, persisted_window, raw_control_json, stop, wait_for, window_list
from atspi_surface_grid import pty_grid

PROBE = """#!/bin/sh
grid="${AGTERM_STATE_DIR:?}/grids/${AGTERM_SESSION_ID:-none}.${AGTERM_PANE:-quick}.$$"
stty size > "$grid.first"
while stty size > "$grid.writing" && mv "$grid.writing" "$grid.now"; do
  sleep 0.2
done
"""


def verify_initial_grid(env, state):
    grids = os.path.join(state, "grids")
    os.makedirs(grids)
    probe = os.path.join(state, "grid-shell")
    with open(probe, "w", encoding="utf-8") as target:
        target.write(PROBE)
    os.chmod(probe, 0o755)
    with open(os.path.join(state, "settings.json"), "w", encoding="utf-8") as target:
        json.dump({"restoreMode": "none"}, target)
    # libghostty ignores SHELL unless it looks started from a terminal.
    env = dict(env, SHELL=probe, TERM_PROGRAM="agterm")

    def request(command, target=None, /, **args):
        response = raw_control_json(env, {"cmd": command, "target": target, "args": args})
        assert response["ok"], response
        return response.get("result", {})

    def children(prefix):
        return sorted(name.removesuffix(".first") for name in os.listdir(grids)
                      if name.startswith(prefix) and name.endswith(".first"))

    def settled(prefix, what, seen=(), resizes=False):
        child = wait_for(lambda: next((name for name in children(prefix) if name not in seen), None),
                         f"{what} never started its shell")
        path = os.path.join(grids, child)
        readings = []

        def still():
            readings.append(pty_grid(path + ".now"))
            return readings[-1] if len(readings) > 15 and len(set(readings[-15:])) == 1 else None

        grid = wait_for(still, f"{what} never settled: {readings[-15:]}")
        first = pty_grid(path + ".first")
        print(f"{what}: started {first}, settled {grid}")
        assert resizes or first == grid, f"{what} started on a {first} grid and settled at {grid}"
        return grid, path

    process = None
    try:
        process, _ = launch(env)
        window = next(item["id"] for item in window_list(env) if item["open"])
        opened, path = settled("", "the window's first pane", resizes=True)
        request("window.resize", window, width=1000, height=700)
        wait_for(lambda: pty_grid(path + ".now") not in (None, opened), "resizing the window did not change the grid")
        zoomed = request("session.new", name="Zoomed")["id"]
        full, path = settled(zoomed + ".", "a session", resizes=True)
        for _ in range(4):
            request("font.inc", zoomed)
        wait_for(lambda: pty_grid(path + ".now")[1] < full[1], "zooming in did not narrow the grid")

        behind = request("session.new", name="Behind")["id"]
        wait_for(lambda: children(behind + ".left"), "the split left behind never started its shell")
        request("session.split", behind, mode="on", axis="vertical")
        wait_for(lambda: children(behind + ".right"), "the split left behind never started its second shell")
        request("session.resize", behind, ratio=0.30)

        split = request("session.new", name="Split")["id"]
        wait_for(lambda: children(split + ".left"), "the session to split never started its shell")
        request("session.split", split, mode="on", axis="vertical")
        half, _ = settled(split + ".right", "a new split", resizes=True)
        assert half[1] < full[1] * 0.6, f"the new split is {half}, the whole pane {full}"
        request("session.resize", split, ratio=0.30)

        def persisted():
            snapshot, rows = persisted_window(state, window)
            return (snapshot.get("selectedSessionID") == split and rows.get(split, {}).get("splitRatio") == 0.30
                    and rows.get(behind, {}).get("splitRatio") == 0.30 and rows.get(zoomed, {}).get("fontSize"))

        wait_for(persisted, "the split ratio and the font size were not persisted before restart")
        stop(process)
        process = None
        seen = children("")
        process, _ = launch(env)
        left, _ = settled(split + ".left", "the restored left pane", seen)
        right, _ = settled(split + ".right", "the restored right pane", seen)
        assert left[1] < half[1] < right[1], f"the saved ratio was not restored: {left} and {right}"

        request("session.select", behind)
        behind_left, _ = settled(behind + ".left", "the left pane of a split opened later", seen)
        behind_right, _ = settled(behind + ".right", "the right pane of a split opened later", seen)
        assert (behind_left, behind_right) == (left, right), f"{behind_left} and {behind_right}, not {left} and {right}"

        request("session.select", zoomed)
        grid, path = settled(zoomed + ".", "the restored zoomed session", seen)
        assert grid[0] < full[0] and grid[1] < full[1], f"the zoom was not restored: {grid}, unzoomed {full}"
        request("font.reset", zoomed)
        wait_for(lambda: pty_grid(path + ".now") == full, f"resetting the font size did not return to {full}")

        request("session.scratch", zoomed, mode="on")
        request("window.resize", window, width=1200, height=800)
        resized, _ = settled(zoomed + ".scratch", "the scratch terminal", seen, resizes=True)
        covered = os.path.join(state, "covered-grid")
        request("session.overlay.open", zoomed, pane="left", command=f"stty size > {covered}; exec sleep 600")
        started = wait_for(lambda: pty_grid(covered), "the program over the covered pane never started")
        assert started == resized, f"the program over the covered pane started on {started}, not {resized}"
        print("OK: every restored child started on the grid it settled at")
    finally:
        if process is not None:
            stop(process)
