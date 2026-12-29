"""One short-lived local notification. Only the desktop user can start a refresh."""
import hashlib
import json
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .storage import file_stamp
from .config_file import locked_file
from .paths import atomic_write_bytes, is_link


NOTICE = '.mcp-refresh.json'


def _target(library):
    return hashlib.sha256(json.dumps([library['root'], library.get('wxid') or '']).encode()).hexdigest()


def pending(root, library):
    if not library or not library.get('account_dir') or library.get('demo'):
        return None
    path = root/NOTICE
    try:
        if path.stat().st_size > 512 or is_link(path):
            return None
        data = json.loads(path.read_bytes())
        if (isinstance(data, dict) and data.get('target') == _target(library)
                and 0 < data['expires'] - time.time() <= 180):
            return uuid.UUID(data['id']).hex
    except (KeyError, ValueError, TypeError, AttributeError, OSError, RecursionError):
        pass
    return None


@contextmanager
def request(root, library, timeout):
    """Serialize requests and leave no actionable command, even on cancellation."""
    try:
        with locked_file(root/'.config.lock', ''):
            raise ValueError('请先打开 Moect 桌面窗口，再请求刷新。')
    except BlockingIOError:
        pass
    with locked_file(root/'.mcp-refresh.lock', '已有刷新请求，请等待当前请求完成。'):
        path = root/NOTICE
        notice = dict(id=uuid.uuid4().hex, expires=time.time()+timeout, target=_target(library))
        atomic_write_bytes(path, json.dumps(notice).encode())
        try:
            yield
        finally:
            path.unlink(missing_ok=True)


def _connection(settings):
    return next(((task.get('id'), task.get('status')) for task in reversed(settings.get('tasks', []))
                 if isinstance(task, dict) and task.get('kind') == 'connect'), (None, None))


async def wait_for_publication(config, library, timeout, snapshot):
    """Watch for a new desktop publication, not just an unrelated settings change."""
    import asyncio
    deadline = time.monotonic() + timeout
    with request(config.parent, library, timeout):
        stamp = None
        initial = None
        while time.monotonic() < deadline:
            current = file_stamp(config)
            if current != stamp:
                stamp = current
                settings = json.loads(config.read_text(encoding='utf-8-sig'))
                if not isinstance(settings, dict) or not isinstance(settings.get('library'), dict):
                    raise ValueError('当前账号已退出，刷新请求已取消。')
                saved = settings['library']
                if (saved.get('root') != library['root'] or not saved.get('account_dir')
                        or (saved.get('wxid') or '') != library['wxid']):
                    new = snapshot(config)
                    if new['source'] != 'desktop' or new['account_scope'] != library['account_scope']:
                        raise ValueError('账号或数据来源已切换，刷新请求已取消。')
                    # Storage migration keeps the publication's directory name.
                    if Path(new['root']).name != Path(library['root']).name:
                        return new
                    raise ValueError('快照位置已变化，请稍后重新请求刷新。')
                job = _connection(settings)
                if initial is None:
                    initial = job
                elif job != initial and job[1] in ('failed','cancelled'):
                    raise ValueError('桌面端未完成刷新，请在 Moect 中查看任务记录。')
            await asyncio.sleep(0.35)
    raise ValueError('等待新快照超时。请在 Moect 会话页点击刷新，完成后重新查询。')
