"""Offline annual reports use only the bundled renderer and a snapshot of displayed statistics."""
import base64
import hashlib
from html import escape
import json

from .exporting import safe_name
from .themes import theme_archive


_COMMON = ('year', 'mode', 'total', 'sent', 'received', 'unknown', 'characters', 'night',
           'first', 'last', 'activeDays', 'days', 'streak', 'peak', 'months', 'hours',
           'weekdays', 'heatmap', 'types', 'words', 'emojis')


def snapshot(report):
    """Freeze the current page without retaining navigational account IDs or chat content."""
    data = {key: report[key] for key in _COMMON}
    data.update(retained=report.get('retained', 0), partialShards=report.get('partialShards', 0))
    aliases = {}

    def name(row):
        uid, display = row['username'], row['name']
        # An unnamed group can fall back to its numeric ID or a list of member IDs.
        if (isinstance(display, str) and display.strip() not in ('', uid, uid.removesuffix('@chatroom'))
                and not any(marker in display for marker in ('wxid_', 'local-msg:', '@chatroom'))):
            return display
        return aliases.setdefault(uid, f'会话 {len(aliases) + 1}')

    def item(row):
        if not row:
            return None
        values = {k: row[k] for k in ('count', 'days', 'seconds', 'before', 'after') if k in row}
        return dict(values, name=name(row))

    display = ''
    if report['mode'] == 'pair':
        display = name(report['topFriends'][0])
        data['pair'] = report['pair']
    else:
        data.update(friends=report['friends'], groups=report['groups'])
        for field in ('topFriends', 'topGroups', 'monthlyFriends', 'fastFriends'):
            data[field] = [item(row) for row in report[field]]
        data['bonds'] = {k: item(row) for k, row in report['bonds'].items()}
    year = report['year']
    stem = safe_name(f'{year}年双人年报 - {display}') if display else f'{year}年个人年报'
    # Raw-text HTML elements end at </script> even inside a quoted JSON value.
    return stem, json.dumps(dict(report=data, display=display, fileStem=stem),
                            separators=(',', ':'), allow_nan=False).replace('<', r'\u003c')


_STYLE = """<style>
:root {
  --scrollbar-thumb:color-mix(in srgb,var(--primary) 50%,var(--background));
  font-family:system-ui,"PingFang SC","Microsoft YaHei",sans-serif;
}
body {margin:0; background:var(--background); color:var(--foreground)}
#annual {height:100vh; height:100dvh; overflow:hidden}
</style>"""

_BOOT = """
const view = document.getElementById('annual').attachShadow({mode:'open'})
view.append(document.getElementById('view').content)
const offline = JSON.parse(document.getElementById('data').textContent)
mountReport(view.querySelector('main'), {offline, signal:new AbortController().signal})
"""


def render(folder, title, data, theme=None):
    """Keep exported pages standalone. Only the exact application code may run."""
    try:
        script = (folder/'report.js').read_text(encoding='utf-8') + _BOOT
        css = (folder/'report.css').read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        raise ValueError('无法读取内置年报模板，请检查软件文件是否完整。') from None
    if not css.strip() or 'function mountReport(' not in script or '</script' in script.lower() or '</style' in css.lower():
        raise ValueError('内置年报模板不完整，请检查软件文件。')
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode('ascii')
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-{digest}'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
<title>{escape(title)} · Moect</title>
{theme_archive(_STYLE, theme)}
</head>
<body>
<noscript>请在支持 JavaScript 的浏览器中打开年报。</noscript>
<div id="annual"></div>
<template id="view"><style>{css}</style><main></main></template>
<script type="application/json" id="data">{data}</script>
<script type="module">{script}</script>
</body>
</html>
""".encode()
