"""Exercise GTK snooze, panel ownership and WebKit document reads over the live control socket."""

from pathlib import Path
import time

from atspi_smoke import launch, raw_control_json, sidebar_session_row, stop, wait_for


def verify_v0480(env, state):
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
        second = request('session.new', name='Second')['id']
        request('session.snooze', second, until=time.time() + 60, wake='never')
        assert row(second)['snoozedUntil'] and not row(second)['active']
        wait_for(lambda: sidebar_session_row(app, 'Second') is None, 'snoozed row stayed visible')
        assert 'snoozed' in request('notify', second, title='Test', body='Muted')['text']
        assert row(second)['snoozedUntil']
        request('session.unsnooze', second)
        assert not row(second).get('snoozedUntil')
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
        for cmd in ('session.overlay.page', 'session.reconnect', 'window.remote.reconnect'):
            assert not raw_control_json(env, {'cmd': cmd, 'target': second})['ok'], cmd
    finally:
        stop(process)
