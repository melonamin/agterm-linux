"""Exercise GTK snooze, panel ownership and WebKit document reads over the live control socket."""

from pathlib import Path
import shlex
import subprocess
import time

from atspi_smoke import (ABSOLUTE_DYS, CTL, REPO, actionable, activate, collect, control_json, editable_descendant,
                         launch, named, palette_row_labels, poll, press_return, press_x11_key, raw_control_json,
                         right_click, sidebar_session_row, stop, wait_for)
from x11_capture import capture


def verify_v0480(env, state):
    marker = Path(state) / 'pane-command'
    config = Path(state) / 'config'
    config.mkdir(exist_ok=True)
    (config / 'keymap.conf').write_text(
        'map ctrl+alt+u go_to_snoozed\n'
        f'command "Report pane" echo "$AGT_PANE $AGT_PANE_ID" > {shlex.quote(str(marker))}\n')
    process, app = launch(env)

    def request(cmd, target=None, **args):
        reply = raw_control_json(env, {'cmd': cmd, 'target': target, 'args': args})
        assert reply['ok'], (cmd, reply)
        return reply.get('result', {})

    def tree():
        return request('tree')['tree']

    def row(identity):
        return next(item for group in tree()['workspaces'] for item in group['sessions'] if item['id'] == identity)

    try:
        first = request('session.new', name='First')['id']
        request('session.status', first, status='completed', autoReset=True)
        assert row(first)['status'] == 'completed'
        second = request('session.new', name='Second')['id']
        assert row(first).get('status', 'idle') == 'idle', row(first)
        request('session.split', second, mode='on')
        for kind in ('left', 'right'):
            pane = next(item['paneID'] for item in row(second)['surfaces'] if item['kind'] == kind)
            request('keymap.run.pane', second, name='Report pane', paneID=pane)
            wait_for(lambda: marker.exists() and marker.read_text().strip() == f'{kind} {pane}',
                     f'command missed {kind} pane')
            marker.unlink()
        rejected = raw_control_json(env, {'cmd': 'keymap.run.pane', 'target': second,
                                          'args': {'name': 'Report pane', 'paneID': 'stale'}})
        assert not rejected['ok'], rejected
        print('OK: auto-reset on new selection and split pane command addressing')
        for dy in ABSOLUTE_DYS:
            right_click(lambda: sidebar_session_row(app, 'Second'), process.pid, dy=dy)
            if poll(lambda: actionable(app, 'Snooze for'), timeout=1):
                break
        activate(wait_for(lambda: actionable(app, 'Snooze for'), 'missing snooze menu'))
        activate(wait_for(lambda: actionable(app, '1 Hour'), 'missing snooze preset'))
        wait_for(lambda: row(second).get('snoozedUntil'), 'menu did not park session')
        press_x11_key('ctrl+alt+u', process.pid)

        def parked_button():
            return next((button for button in collect(app, role='button')
                         if named(button, 'Second', role='label')), None)

        activate(wait_for(parked_button, 'Go to Snoozed missing parked session'))
        wait_for(lambda: row(second)['active'] and not row(second).get('snoozedUntil'), 'picker failed to wake session')
        request('session.snooze', second, until=time.time() + 60, wake='never')
        assert row(second)['snoozedUntil'] and not row(second)['active']
        wait_for(lambda: sidebar_session_row(app, 'Second') is None, 'snoozed row stayed visible')
        assert 'snoozed' in request('notify', second, title='Test', body='Muted')['text']
        assert row(second)['snoozedUntil']
        request('session.unsnooze', second)
        assert not row(second).get('snoozedUntil')
        for mode in ('while-blocked', 'on-blocked'):
            control_json(env, 'session', 'snooze', '--target', second, '--for', '4h', '--wake', mode, '--json')
            wait_for(lambda: sidebar_session_row(app, 'Second') is None, 'CLI snooze left session visible')
            request('session.status', second, status='blocked')
            wait_for(lambda: sidebar_session_row(app, 'Second'), f'{mode} did not reveal blocked session')
            assert bool(row(second).get('snoozedUntil')) == (mode == 'while-blocked'), row(second)
            request('session.status', second, status='idle')
            if mode == 'while-blocked':
                wait_for(lambda: sidebar_session_row(app, 'Second') is None, 'row stayed visible after unblock')
                control_json(env, 'session', 'unsnooze', '--target', second, '--json')
        print('OK: quiet, temporary and permanent snooze wake modes')
        request('session.snooze', second, until=time.time() + 1)
        wait_for(lambda: not row(second).get('snoozedUntil'), 'GLib did not expire the snooze')
        wait_for(lambda: sidebar_session_row(app, 'Second'), 'expired row stayed hidden')
        request('session.select', first, noReveal=True)
        page = Path(state) / 'panel.html'
        page.write_text('<title>Panel</title><script>agterm.request("session.rename",{args:{name:"From panel"}})</script>')
        request('sidebar.panel.open', html=str(page), javascript=True, height=140)
        assert tree()['sidebarPanel']['height'] == 140
        wait_for(lambda: row(first)['name'] == 'From panel', 'panel bridge missed the selected session')
        request('sidebar.panel.collapse')
        assert tree()['sidebarPanel']['collapsed']
        request('sidebar.panel.expand')
        request('session.select', second)
        request('sidebar.panel.reload')
        wait_for(lambda: row(second)['name'] == 'From panel', 'panel reused a stale session')
        request('sidebar.panel.close')
        assert not tree().get('sidebarPanel')
        original = next(item['id'] for item in request('window.list')['windows'] if item['open'])
        other = request('window.new')['id']
        front = request('session.new', window=other, name='Front')['id']
        request('session.flag', front, window=other, mode='on')
        request('session.flag', second, window=original, mode='on')
        page.write_text('<script>agterm.request("session.flag",{args:{mode:"clear"}})</script>')
        request('sidebar.panel.open', html=str(page), javascript=True, window=original)

        def flagged(window, identity):
            snapshot = request('tree', window=window)['tree']
            return next(item['flagged'] for group in snapshot['workspaces'] for item in group['sessions']
                        if item['id'] == identity)

        wait_for(lambda: not flagged(original, second), 'background panel did not clear its own window')
        assert flagged(other, front), 'background panel cleared flags in the frontmost window'
        request('sidebar.panel.close', window=original)
        page.write_text('<title>Shared panel</title>')
        control_json(env, 'sidebar', 'panel', 'open', '--html', str(page), '--all-windows', '--json')
        for window in (original, other):
            assert request('tree', window=window)['tree']['sidebarPanel']
        request('sidebar.panel.collapse', window=original)
        assert not request('tree', window=other)['tree']['sidebarPanel'].get('collapsed')
        request('window.close', original)
        request('window.select', original)
        assert request('tree', window=original)['tree']['sidebarPanel']['collapsed']
        request('sidebar.panel.close', window=original)
        assert request('tree', window=other)['tree']['sidebarPanel']
        request('window.close', other)
        print('OK: all-window panel, independent collapse and window restore')
        page.write_text('<title>Reader</title><body><form name="body"></form><b>Rendered</b><i hidden>Hidden</i></body>')
        request('session.overlay.open', second, html=str(page))
        wait_for(lambda: raw_control_json(env, {'cmd': 'session.overlay.page', 'target': second})['ok'], 'page not readable')
        doc = request('session.overlay.page', second)['document']
        assert doc['title'] == 'Reader' and doc['page'] == str(page) and 'Hidden' in doc['html'], doc
        assert request('session.overlay.page', second, visibleText=True)['document']['text'].strip() == 'Rendered'
        request('session.overlay.close', second)
        linked = page.with_name('linked.html')
        linked.write_text('<title>Linked</title><body>Destination</body>')
        page.write_text('<script>location.replace("linked.html")</script>')
        request('session.overlay.open', second, html=str(page), cwd=str(page.parent), javascript=True, navigation=True)
        wait_for(lambda: raw_control_json(env, {'cmd': 'session.overlay.page', 'target': second})
                 .get('result', {}).get('document', {}).get('title') == 'Linked', 'navigation did not finish')
        assert request('session.overlay.page', second)['document']['page'] == str(linked)
        request('session.overlay.close', second)
        request('session.select', first)
        request('session.rename', first, name='Output source')
        request('session.type', first, text='printf "finderneedle\\n"\r')
        wait_for(lambda: 'finderneedle' in request('session.text', first)['text'], 'missing search fixture')
        request('session.select', second)
        recipe = Path(REPO) / 'cookbook/session-finder/session-finder.sh'
        finder = subprocess.Popen(['sh', str(recipe)], env=dict(env, AGTERMCTL=CTL, AGT_SOCKET=env['AGTERM_CONTROL_SOCKET']))
        try:
            picker = wait_for(lambda: named(app, 'Select', role='frame'), 'session-finder picker did not open')
            search = wait_for(lambda: editable_descendant(picker), 'missing finder search field')
            assert search.get_editable_text_iface().set_text_contents('finderneedle')

            def matched():
                labels = palette_row_labels(picker)
                return len(labels) == 1 and 'Output source' in labels[0] and 'finderneedle' not in str(labels)

            wait_for(matched, 'recipe did not match hidden pane output')
            press_return(process.pid, window_title='Select')
            assert finder.wait(timeout=10) == 0
            assert row(first)['active']
        finally:
            if finder.poll() is None:
                finder.terminate()
                finder.wait(timeout=5)
        print('OK: session-finder selected the session by hidden scrollback')
        for cmd in ('session.overlay.page', 'session.reconnect', 'window.remote.reconnect'):
            assert not raw_control_json(env, {'cmd': cmd, 'target': second})['ok'], cmd
        page.write_text('<title>Painted</title><body style="background:#f0f"></body>')
        request('sidebar.panel.open', html=str(page), height=140)

        def painted():
            return capture().get_pixels().count(bytes((255, 0, 255))) > 10000

        wait_for(painted, 'panel page was not drawn')
        stop(process)
        process, _ = launch(env)
        wait_for(painted, 'restored panel page was not drawn')
        print('OK: panel page drawn after a restart')
    finally:
        stop(process)
