"""Exercise history, progress, checked close, and page transfers against an isolated GTK host."""

from pathlib import Path
import subprocess

from atspi_smoke import CTL, launch, press_x11_key, raw_control_json, stop, wait_for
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

    try:
        window = request('window.list')['windows'][0]['id']
        first = request('session.new', name='One')['id']
        second = request('session.new', name='Two')['id']
        assert tree()['canGoBack']
        request('session.go', to='back')
        assert row(first)['active'] and tree()['canGoForward']
        request('session.go', to='forward')
        assert row(second)['active']
        press_x11_key("ctrl+shift+bracketleft", process.pid)
        wait_for(lambda: row(first)["active"], "Back shortcut did not select the previous session")
        press_x11_key("ctrl+shift+bracketright", process.pid)
        wait_for(lambda: row(second)["active"], "Forward shortcut did not return to the second session")
        subprocess.run([CTL, 'sidebar', 'workspace-weight', 'bold'], env=env, check=True, timeout=10)
        assert tree()['sidebarWorkspaceWeight'] == 'bold'
        request('session.progress', second, mode='set', percent=35)
        assert row(second)['progress'] == [{'pane': 'left', 'state': 'set', 'percent': 35}]
        request("session.progress", second, mode="indeterminate")
        wait_for(lambda: row(second).get("progress") == [{"pane": "left", "state": "indeterminate"}],
                 "indeterminate progress retained a percentage")
        request('session.progress', second, mode='clear')
        assert not row(second).get('progress')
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
            document.title = detail.kind + ' ' + detail.paths.join('|');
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
        osc = request('session.new', command=r"""/bin/sh -c 'sleep 0.3; printf "\033]9;4;1;61\007"; sleep 60'""")['id']
        wait_for(lambda: row(osc).get('progress') == [{'pane': 'left', 'state': 'set', 'percent': 61}],
                 'OSC progress was not reported')
        print('OK: history, workspace weight, progress, checked close, Markdown rows, opt-in paste, PDF rendering and OSC progress')
    finally:
        stop(process)
