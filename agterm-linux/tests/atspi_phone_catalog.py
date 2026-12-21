"""Drive the iPhone's all-windows handshake against an isolated Live desktop."""

import json
import socket
import shlex
from pathlib import Path

from atspi_smoke import wait_for


def verify_phone_catalog(env, session, request):
    versions = request(env, "version")["macCatalog"]
    assert versions["live"] and versions["windows"] and versions["statusSince"], versions
    window = request(env, "window.list")["windows"][0]
    identity = window["id"]
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client, client.makefile("rb") as stream:
        client.settimeout(5)
        client.connect(env["AGTERM_CONTROL_SOCKET"])

        def send(message):
            client.sendall(json.dumps(message).encode() + b"\n")

        def receive():
            line = stream.readline()
            assert line, "desktop ended the phone catalog"
            return json.loads(line)

        send({"cmd": "catalog.subscribe"})
        assert receive()["ok"]
        hello = {"version": versions["catalog"], "activity": True}
        send({"kind": "hello", "hello": dict(hello, windows=True)})
        assert receive()["hello"]["versions"] == versions
        assert receive()["windows"] == [{"id": identity, "name": window["name"]}]

        send({"kind": "catalog.window", "window": identity,
              "frame": {"kind": "hello", "hello": dict(hello, pageRows=True)}})
        assert receive()["frame"]["hello"]["epoch"].endswith(".activity")
        snapshot = receive()["frame"]["snapshot"]
        assert any(item["id"] == session for workspace in snapshot["workspaces"] for item in workspace["sessions"])
        request(env, "session.status", session, {"status": "active"})
        for _ in range(20):
            frame = receive()["frame"]
            if frame["kind"] == "session.changed" and frame["session"]["id"] == session:
                if frame["session"].get("status", {}).get("state") == "active":
                    assert frame["session"]["statusSince"] > 0
                    break
        else:
            raise AssertionError("No activity update for the phone")

        def expect_lifecycle(target, lifecycle):
            for _ in range(30):
                frame = receive().get("frame", {})
                if frame.get("kind") in ("session.added", "session.changed") and frame["session"]["id"] == target:
                    if frame["session"].get("lifecycle") == lifecycle:
                        return
            raise AssertionError(f"No {lifecycle} update for {target}")

        # A job can start and end between two daemon inventories.
        held = request(env, "session.new", args={"command": "true", "wait": True})["id"]
        expect_lifecycle(held, "ended")
        request(env, "session.close", held)

        # Also cover a pane already listed as live. A second subscription forces a fresh inventory.
        root = Path(env["AGTERM_STATE_DIR"])
        ready, finish = root / "job-ready", root / "job-finish"
        script = f"touch {shlex.quote(str(ready))}; while ! test -f {shlex.quote(str(finish))}; do sleep .1; done"
        command = "/bin/sh -c " + shlex.quote(script)
        running = request(env, "session.new", args={"command": command, "wait": True})["id"]
        try:
            wait_for(ready.exists, "catalog job never started")
            request(env, "catalog.subscribe")
            expect_lifecycle(running, "live")
        finally:
            finish.touch()
        expect_lifecycle(running, "ended")
        request(env, "session.close", running)
        request(env, "session.select", session)

        def expect_windows(expected):
            for _ in range(20):
                message = receive()
                if message["kind"] == "catalog.windows":
                    actual = {item["id"]: item["name"] for item in message["windows"]}
                    assert actual == expected, message
                    return
            raise AssertionError("No window update on the phone catalog")

        request(env, "window.rename", identity, {"name": "Phone catalog test"})
        expect_windows({identity: "Phone catalog test"})
        second = request(env, "window.new", args={"name": "Another desktop window"})["id"]
        expect_windows({identity: "Phone catalog test", second: "Another desktop window"})
        request(env, "window.close", second)
        expect_windows({identity: "Phone catalog test"})
    request(env, "window.rename", identity, {"name": window["name"]})
    request(env, "session.status", session, {"status": "idle"})
    print("OK: phone catalog lists windows and follows activity and window renames", flush=True)


def verify_android_lead(env, app, session, pane):
    from atspi_smoke import named, raw_control_json

    def device():
        tree = raw_control_json(env, {"cmd": "tree"})["result"]["tree"]
        return next(surface.get("device") for workspace in tree["workspaces"] for row in workspace["sessions"]
                    if row["id"] == session for surface in row["surfaces"] if surface["paneID"] == pane)

    with socket.socket(socket.AF_UNIX) as client, client.makefile("rb") as stream:
        client.settimeout(5)
        client.connect(env["AGTERM_CONTROL_SOCKET"])

        def send(message):
            client.sendall(json.dumps(message).encode() + b"\n")

        send({"cmd": "zmx.present", "target": session})
        assert json.loads(stream.readline())["ok"]
        send({"kind": "hello", "gen": 0, "rev": 0,
              "hello": {"version": 1, "mode": "mirror", "device": "android", "kinds": ["lead.report"]}})
        hello = json.loads(stream.readline())
        assert "lead.report" in hello["hello"]["kinds"], hello
        send({"kind": "lead.report", "gen": hello["gen"], "rev": 0, "lead": {"leaders": [pane]}})
        wait_for(lambda: device() == "android", "origin did not report the Android lead")
        wait_for(lambda: named(app, "In use from Android · Take lead", role="button"), "Android cover missing")
    wait_for(lambda: device() is None, "Android lead survived disconnect")
    print("OK: Android presentation handshake, GTK lead cover and disconnect")
