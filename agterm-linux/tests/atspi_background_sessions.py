import json
import os
import time

from atspi_smoke import control_json, launch, raw_control_json, stop, wait_for, window_list, window_tree


REMOTE_DAEMONS = {"left": "agterm-" + "a" * 32, "right": "agterm-" + "b" * 32}


def fake_origin(env, root, probe):
    session = {
        "id": "7A0C6B0E-6D0C-4F0B-8D6E-0B6B8C1D2E3F", "name": "remote-split",
        "windowID": "w", "windowName": "w", "workspaceID": "s", "workspaceName": "s",
        "cwd": "/", "splitAxis": "vertical",
        "panes": [{"pane": side, "daemon": daemon} for side, daemon in REMOTE_DAEMONS.items()],
    }
    replies = {
        "version": {"headless": True},
        "new": {"id": session["id"]},
        "tree": {"remote": {"endpoint": {"executable": "/opt/zmx", "socketDirectory": "/tmp/zmx"},
                            "sessions": [session]}},
    }
    for name, result in replies.items():
        with open(os.path.join(root, name + ".json"), "w", encoding="utf-8") as target:
            json.dump({"ok": True, "result": result}, target)
    binaries = os.path.join(root, "remote-bin")
    os.makedirs(binaries)
    ssh = os.path.join(binaries, "ssh")
    with open(ssh, "w", encoding="utf-8") as target:
        target.write(
            "#!/bin/sh\n"
            '[ "$1" = "-G" ] && { echo "serveraliveinterval 0"; exit 0; }\n'
            'case "$*" in\n'
            f'  *{REMOTE_DAEMONS['left']}*) exec {probe} {root}/remote-left;;\n'
            f'  *{REMOTE_DAEMONS['right']}*) exec {probe} {root}/remote-right;;\n'
            f'  *version*) cat {root}/version.json;;\n'
            f'  *zmx*tree*) cat {root}/tree.json;;\n'
            f'  *session*new*) cat {root}/new.json;;\n'
            "  *) exit 255;;\n"
            "esac\n"
        )
    os.chmod(ssh, 0o755)
    return dict(env, PATH=binaries + ":" + env["PATH"])


def verify_background_sessions(env, state):
    probe = os.path.join(state, "grid-log.sh")
    with open(probe, "w", encoding="utf-8") as target:
        # A child that starts before the initial size is pushed sees libghostty's default grid for a moment.
        target.write(
            "#!/bin/sh\n"
            "last=\n"
            "while :; do\n"
            "  now=$(stty size)\n"
            '  [ "$now" = "$last" ] || echo "$now" >> "$1"\n'
            "  last=$now\n"
            "  sleep 0.1\n"
            "done\n"
        )
    os.chmod(probe, 0o755)
    env = fake_origin(env, state, probe)

    def grids(name):
        try:
            with open(os.path.join(state, name), encoding="utf-8") as source:
                return [tuple(map(int, line.split())) for line in source.read().splitlines()]
        except FileNotFoundError:
            return []

    process, _ = launch(env)
    try:
        window = next(item["id"] for item in window_list(env) if item["open"])

        def request(verb, target=None, **args):
            response = raw_control_json(env, {"cmd": verb, "target": target, "args": {"window": window, **args}},
                                        timeout=30)
            assert response["ok"], (verb, args, response)
            return response.get("result", {})

        def create(*arguments):
            return control_json(env, "session", "new", *arguments, "--window", window, "--json",
                                timeout=30)["result"]["id"]

        reference = create("--name", "reference", "--command", f"{probe} {state}/reference")
        wait_for(lambda: grids("reference"), "the selected reference session never started")
        folded = request("workspace.new", name="folded", collapsed=True)["id"]
        request("session.select", reference)
        existing = {folded} | {item["id"] for item in window_tree(env, window)["workspaces"]}

        def view():
            tree = window_tree(env, window)
            return {
                "tree": {key: value for key, value in tree.items() if key != "workspaces"},
                "workspaces": [{key: value for key, value in workspace.items() if key != "sessions"}
                               for workspace in tree["workspaces"] if workspace["id"] in existing],
                "active": [session["id"] for workspace in tree["workspaces"]
                           for session in workspace["sessions"] if session["active"]],
            }

        before = view()
        created = {}

        def background(name, *arguments):
            created[name] = create("--no-select", *arguments, "--command", f"{probe} {state}/{name}")
            wait_for(lambda: grids(name), f"the {name} session did not start its command in the background")

        background("plain")
        background("after", "--after", reference)
        background("before", "--before", reference)
        background("in-folded", "--workspace", folded)
        background("new-workspace", "--workspace-name", "made here", "--create-workspace")

        shell = create("--no-select", "--name", "shell")
        typed = os.path.join(state, "typed")
        control_json(env, "session", "type", f"touch {typed}\n", "--target", shell, "--window", window, "--json")
        wait_for(lambda: os.path.exists(typed), "text typed straight after the create did not reach the shell")

        focus = os.path.join(state, "focus")
        create("--no-select", "--command",
               f"/bin/sh -c 'stty raw -echo; printf \"\\033[?1004h\"; dd bs=3 count=1 of={focus}'")

        def focus_report():
            try:
                with open(focus, "rb") as source:
                    return source.read()
            except FileNotFoundError:
                return b""

        wait_for(focus_report, "the background session got no focus report")
        assert focus_report() == b"\x1b[O", f"a hidden terminal was told it has focus: {focus_report()}"

        created["remote"] = request("session.remote.new", host="origin.test", noSelect=True)["id"]
        for side in ("left", "right"):
            wait_for(lambda side=side: grids("remote-" + side), f"the attached session's {side} pane did not start")

        assert view() == before, f"creating background sessions changed the view:\n{before}\n{view()}"

        def assert_grids_kept(session, *names):
            started = {name: grids(name) for name in names}
            request("session.select", session)
            wait_for(lambda: any(item["id"] == session and item["active"]
                                 for workspace in window_tree(env, window)["workspaces"]
                                 for item in workspace["sessions"]), f"{names} was not selected")
            wait_for(lambda: any(grids(name) != started[name] for name in names), "", timeout=1.5, required=False)
            for name in names:
                shown = grids(name)
                print(f"{name}: {shown}")
                assert shown == started[name], f"{name} ran at {started[name][-1]}, but showing it gave {shown[-1]}"

        time.sleep(1)
        for name, session in created.items():
            assert_grids_kept(session, *(("remote-left", "remote-right") if name == "remote" else (name,)))

        # A window that has only just opened may not have been laid out yet.
        window = request("window.new", window=None)["id"]
        created["new-window"] = request("session.new", noSelect=True, command=f"{probe} {state}/new-window")["id"]
        wait_for(lambda: grids("new-window"), "a background session in a new window did not start")
        time.sleep(1)
        assert_grids_kept(created["new-window"], "new-window")
        print("OK: background sessions start at once, at the size they are shown at")
    finally:
        stop(process)
