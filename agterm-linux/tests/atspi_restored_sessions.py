import contextlib
import json
import os
import signal
import subprocess
import time

from atspi_smoke import ROOT, launch, raw_control_json, stop, wait_for


def verify_restored_sessions(env, state):
    fixture = os.path.join(state, "login-shell.so")
    subprocess.run(["cc", "-shared", "-fPIC", "-o", fixture,
                    os.path.join(ROOT, "tests/login_shell_zsh_fixture.c"), "-ldl"], check=True)
    with open(os.path.join(state, "settings.json"), "w", encoding="utf-8") as file:
        json.dump({"restoreMode": "live"}, file)
    env = dict(env, LD_PRELOAD=fixture)

    def request(cmd, target=None, **args):
        response = raw_control_json(env, {"cmd": cmd, "target": target, "args": args})
        assert response["ok"], response
        return response.get("result", {})

    def started(identity, pane):
        return raw_control_json(env, {"cmd": "session.text", "target": identity, "args": {"pane": pane}})["ok"]

    def leader_pids(identity):
        return {entry["daemon"]: entry["leaderPID"] for entry in request("zmx.list")["zmx"]["entries"]
                if entry.get("sessionID", "").lower() == identity.lower() and entry.get("leaderPID")}

    def terminal_sizes(pids):
        sizes = {}
        for daemon, pid in pids.items():
            terminal = os.open(f"/proc/{pid}/fd/0", os.O_RDONLY | os.O_NOCTTY)
            try:
                sizes[daemon] = tuple(os.get_terminal_size(terminal))
            finally:
                os.close(terminal)
        return sizes

    def settled_sizes(identity):
        pids = leader_pids(identity)
        sizes = terminal_sizes(pids)
        for _ in range(8):
            time.sleep(0.1)
            if terminal_sizes(pids) != sizes:
                return None
        return sizes

    process, _ = launch(env)
    inventory = None
    try:
        ended = request("session.new", name="Ended", command="sleep 3600")["id"]
        pid, = wait_for(lambda: leader_pids(ended), "the program to end never started").values()
        plain = request("session.new", name="Plain")["id"]
        split = request("session.new", name="Split")["id"]
        request("session.split", split, mode="on", axis="vertical")
        request("session.resize", split, ratio=0.3)
        running = ((plain, "left"), (split, "left"), (split, "right"))
        for identity, pane in running:
            wait_for(lambda: started(identity, pane), f"a {pane} pane never started before the restart")

        def uneven_sizes():
            sizes = settled_sizes(split)
            widths = sorted(columns for columns, _ in (sizes or {}).values())
            return sizes if len(widths) == 2 and widths[0] < widths[1] * 0.6 else None

        wait_for(uneven_sizes, "the split never reached its ratio before the restart")
        request("session.new", name="Front")

        inventory = request("zmx.list")["zmx"]
        stop(process)
        os.kill(pid, signal.SIGKILL)
        process, _ = launch(env)
        for identity, pane in running:
            wait_for(lambda: started(identity, pane), f"a running {pane} pane was not reattached on its own")
        unopened = wait_for(uneven_sizes, "the unopened split was not reattached at its saved ratio")
        assert not started(ended, "left"), "a session whose program had ended was started without being opened"
        request("session.select", split)
        opened = wait_for(lambda: settled_sizes(split), "the opened split never settled")
        assert opened == unopened, f"opening the split resized it from {unopened} to {opened}"
        print("OK: only sessions that kept running start without being opened")
    finally:
        with contextlib.suppress(AssertionError, OSError):
            inventory = request("zmx.list")["zmx"]
        stop(process)
        if inventory and (endpoint := inventory.get("endpoint")):
            cleanup_env = dict(env, ZMX_DIR=endpoint["socketDirectory"])
            cleanup_env.pop("ZMX_SESSION", None)
            for entry in inventory["entries"]:
                subprocess.run([endpoint["executable"], "kill", entry["daemon"], "--force"],
                               env=cleanup_env, capture_output=True, timeout=5)
