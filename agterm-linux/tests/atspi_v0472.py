"""Exercise history, progress, checked close, and page transfers against an isolated GTK host."""

import json
from pathlib import Path
import subprocess
import sys
import time

from atspi_smoke import Atspi, CTL, launch, mouse_click, named, press_x11_key, raw_control_json, stop, wait_for
from atspi_v0441 import ClipboardOwner


def simple_pdf():
    data = b'%PDF-1.4\n'
    offsets = [b'0000000000 65535 f \n']
    for index, body in enumerate((
            b'<< /Type /Catalog /Pages 2 0 R >>',
            b'<< /Type /Pages /Count 1 /Kids [3 0 R] >>',
            b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Resources <<>> /Contents 4 0 R >>',
            b'<< /Length 26 >>\nstream\n1 0 0 rg 0 0 300 300 re f\nendstream'), 1):
        offsets.append(b'%010d 00000 n \n' % len(data))
        data += b'%d 0 obj\n%s\nendobj\n' % (index, body)
    start = len(data)
    data += b'xref\n0 5\n' + b''.join(offsets)
    return data + b'trailer\n<< /Root 1 0 R /Size 5 >>\nstartxref\n%d\n%%%%EOF\n' % start


def verify_v0472(env, state):
    root = Path(state)
    config = root / 'config'
    config.mkdir(exist_ok=True)
    (config / 'remotes.conf').write_text('one.invalid First machine\ntwo.invalid Second machine\n')
    verify_recovery(env, root)
    process, app = launch(env)

    def request(cmd, target=None, **args):
        reply = raw_control_json(env, {'cmd': cmd, 'target': target, 'args': args})
        assert reply['ok'], reply
        return reply.get('result', {})

    def tree():
        return request('tree')['tree']

    def row(identity):
        return next(item for group in tree()['workspaces'] for item in group['sessions'] if item['id'] == identity)

    def page(identity):
        return row(identity).get('htmlOverlays', [{}])[0]

    def dashboard_enabled(enabled):
        button = named(app, "Dashboard (Ctrl+Shift+M)", role="button")
        return button is not None and button.get_state_set().contains(Atspi.StateType.SENSITIVE) == enabled

    try:
        window = request('window.list')['windows'][0]['id']
        first = request('session.new', name='One')['id']
        second = request('session.new', name='Two')['id']
        assert not tree()['canGoBack'], "scripted creates added session visits"
        press_x11_key("ctrl+alt+shift+r", process.pid)
        wait_for(lambda: named(app, 'First machine', role='label'), 'first remote attention shortcut lost during host resolution')
        press_x11_key("Escape", process.pid, window_title='Select')
        wait_for(lambda: not named(app, 'Select', role='frame'), 'remote picker did not close')
        request('session.select', first)
        press_x11_key("ctrl+Page_Down", process.pid)
        wait_for(lambda: row(second)['active'] and tree()['canGoBack'], 'keyboard visit did not populate history')
        request('session.go', to='back')
        assert row(first)['active'] and tree()['canGoForward']
        scripted = request('session.new', name='Scripted')['id']
        assert tree()['canGoForward'], "scripted create truncated Forward"
        request('session.go', to='forward')
        assert row(second)['active']
        refused = raw_control_json(env, {'cmd': 'session.go', 'args': {'to': 'forward'}})
        assert not refused['ok'] and 'no session to go forward to' in refused['error'], refused
        press_x11_key("ctrl+shift+bracketleft", process.pid)
        wait_for(lambda: row(first)["active"], "Back shortcut did not select the previous session")
        request('session.select', scripted)
        press_x11_key("ctrl+shift+bracketright", process.pid)
        wait_for(lambda: row(second)["active"], "Forward shortcut did not return to the second session")
        request('sidebar.mode', mode='flagged')
        wait_for(lambda: dashboard_enabled(False), 'Dashboard stayed enabled with no flagged sessions')
        request('session.flag', second, mode='on')
        wait_for(lambda: dashboard_enabled(True), 'Dashboard stayed disabled after flagging a terminal')
        request('sidebar.mode', mode='tree')
        subprocess.run([CTL, 'sidebar', 'workspace-weight', 'bold'], env=env, check=True, timeout=10)
        assert tree()['sidebarWorkspaceWeight'] == 'bold'
        request('session.progress', second, mode='set', percent=35)
        assert row(second)['progress'] == [{'pane': 'left', 'state': 'set', 'percent': 35}]
        wait_for(lambda: named(app, '35% Two', role='frame'), 'window title omitted progress')
        request("session.progress", second, mode="indeterminate")
        wait_for(lambda: row(second).get("progress") == [{"pane": "left", "state": "indeterminate"}],
                 "indeterminate progress retained a percentage")
        request('session.progress', second, mode='clear')
        assert not row(second).get('progress')
        wait_for(lambda: named(app, 'Two', role='frame'), 'window title retained cleared progress')
        child = request('session.companion.new', first, name='Child')['id']
        refused = raw_control_json(env, {'cmd': 'session.close.checked', 'target': first,
                                         'args': {'window': window, 'expectCompanions': []}})
        assert not refused['ok'] and row(child)['parent'] == first
        request('session.close.checked', first, window=window, expectCompanions=[child])
        assert not any(item['id'] in (child, first) for group in tree()['workspaces'] for item in group['sessions'])

        markdown = root / 'guide.md'
        markdown.write_text('# Guide\n\n[Next](next.md)\n')
        (root / 'next.md').write_text('# Next\n')
        for command in ('session.page', 'session.companion.page'):
            identity = request(command, second, markdownFile=str(markdown), navigation=True, follow=True)['id']
            wait_for(lambda: page(identity).get('state') == 'loaded', 'Markdown row did not load')
            assert page(identity)['navigation'] and page(identity)['markdown'] == str(markdown)
        request('session.select', second)
        html = root / 'files.html'
        html.write_text("""<script>
          window.addEventListener('agterm:files', ({detail}) => {
            document.title = detail.kind === 'drop' ? JSON.stringify({...detail, w: innerWidth, h: innerHeight})
                                                   : detail.kind + ' ' + detail.paths.join('|');
          });
        </script>""")
        request('session.overlay.open', second, html=str(html), javascript=True, acceptFiles=True)
        wait_for(lambda: page(second).get('state') == 'loaded', 'accepting page did not load')
        clipboard = ClipboardOwner(env, root, 'text/uri-list', (markdown.as_uri() + '\r\n').encode())
        try:
            press_x11_key('ctrl+v', process.pid)
            wait_for(lambda: page(second).get('title') == 'paste ' + str(markdown), 'page did not receive the raw path')
        finally:
            clipboard.close()
        verify_page_drop(env, process.pid, markdown, lambda: page(second))
        request('session.overlay.close', second)
        pdf = root / 'sample.pdf'
        pdf.write_bytes(b'not a PDF')
        invalid = raw_control_json(env, {'cmd': 'session.overlay.open', 'target': second, 'args': {'pdf': str(pdf)}})
        assert not invalid['ok'], invalid
        pdf.write_bytes(simple_pdf())
        request('session.overlay.open', second, pdf=str(pdf))
        wait_for(lambda: page(second).get('state') in ('loaded', 'failed'), 'PDF did not finish loading')
        assert page(second).get('state') == 'loaded' and page(second).get('pdf') == str(pdf), page(second)
        from x11_capture import capture
        wait_for(lambda: capture().get_pixels().count(bytes((255, 0, 0))) > 10000, "PDF red rectangle did not render", timeout=10)
        request('session.overlay.close', second)
        cursor = request("events.read")["events"]

        def cleared(identity, reason):
            batch = request("events.read", run=cursor["run"], after=str(cursor["next"]), kinds=["progress"])
            return any(event.get("session") == identity and event["payload"].get("reason") == reason
                       for event in batch["events"]["items"])

        osc = request('session.new', command=r"""/bin/sh -c 'sleep 0.3; printf "\033]9;4;1;61\007"; sleep 2'""", wait=True)['id']
        wait_for(lambda: row(osc).get('progress') == [{'pane': 'left', 'state': 'set', 'percent': 61}],
                 'OSC progress was not reported')
        wait_for(lambda: cleared(osc, "exited"), "held command did not clear progress on exit")
        refused = raw_control_json(env, {'cmd': 'session.progress', 'target': osc, 'args': {'mode': 'set', 'percent': 50}})
        assert not refused['ok'] and 'no running terminal' in refused['error'], refused
        request('session.progress', second, mode='set', percent=12)
        (config / 'ghostty.conf').write_text('progress-style = false\n')
        request('config.reload')
        assert cleared(second, 'disabled') and not row(second).get('progress')
        print('OK: history, workspace weight, progress, checked close, Markdown rows, opt-in paste, PDF rendering and OSC progress')
    finally:
        stop(process)


def verify_recovery(env, root):
    settings = root / 'settings.json'
    broken = '{"restoreMode":"future"}'
    settings.write_text(broken)
    process, app = launch(env)
    try:
        failed = raw_control_json(env, {'cmd': 'theme.set', 'args': {'name': 'Catppuccin Latte'}})
        assert not failed['ok'] and 'restore mode' in failed['error'], failed
        assert settings.read_text() == broken
        press_x11_key("ctrl+comma", process.pid)
        wait_for(lambda: named(app, 'Restore sessions'), 'missing recovery picker')
        mouse_click(lambda: named(app, 'Restore sessions'), process.pid, button='left')
        wait_for(lambda: named(app, 'Fresh shells'), 'could not choose Fresh shells')
        subprocess.run(['xdotool', 'key', 'Home', 'Return'], check=True)
        wait_for(lambda: (root / 'settings.json.bak').exists(), 'explicit recovery did not make a backup')
        assert (root / 'settings.json.bak').read_text() == broken
        wait_for(lambda: json.loads(settings.read_text()).get('restoreMode') == 'none', 'Fresh shells was not saved')
        wait_for(lambda: named(app, 'Scroll speed'), 'Preferences did not reopen after recovery')
    finally:
        stop(process)


def verify_page_drop(env, pid, path, page):
    """Exercise GTK's drag negotiation from a different process, including CSS coordinates."""
    script = """import gi, sys
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Gdk, GLib
Gtk.init()
window = Gtk.Window(title='agterm file transfer test')
window.set_default_size(140, 110)
window.set_child(Gtk.Label(label='Drag file'))
source = Gtk.DragSource()
source.set_actions(Gdk.DragAction.COPY)
source.set_content(Gdk.ContentProvider.new_for_bytes('text/uri-list', GLib.Bytes.new(sys.argv[1].encode())))
window.add_controller(source)
window.present()
GLib.MainLoop().run()
"""

    def xdo(*args):
        return subprocess.check_output(['xdotool', *map(str, args)], text=True, timeout=8).strip()

    target = xdo('search', '--onlyvisible', '--pid', pid).splitlines()[-1]
    geom = dict(line.split('=') for line in xdo('getwindowgeometry', '--shell', target).splitlines())
    x = int(geom['X']) + int(geom['WIDTH']) * 0.65
    y = int(geom['Y']) + int(geom['HEIGHT']) * 0.55
    owner = subprocess.Popen([sys.executable, '-c', script, path.as_uri() + '\r\n'], env=env)
    try:
        widget = xdo('search', '--sync', '--onlyvisible', '--pid', owner.pid).splitlines()[-1]
        xdo('windowmove', widget, 0, 0)
        time.sleep(0.5)
        xdo('mousemove', '--window', widget, 70, 70, 'mousedown', 1)
        try:
            for n in range(1, 26):
                xdo('mousemove', 70 + int((x - 70) * n / 25), 70 + int((y - 70) * n / 25))
                time.sleep(0.04)
            time.sleep(0.3)
        finally:
            xdo('mouseup', 1)
        wait_for(lambda: page().get('title', '').startswith('{'), 'page never received the file drop')
        detail = json.loads(page()['title'])
        assert detail['kind'] == 'drop' and detail['paths'] == [str(path)], detail
        assert 0 < detail['x'] < detail['w'] and 0 < detail['y'] < detail['h'], detail
    finally:
        owner.terminate()
        owner.wait(timeout=5)
