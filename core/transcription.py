"""One lazy, isolated CPU worker per export, shared by all of its sessions."""
import hashlib
import os
import sqlite3
import sys
import threading
import time
import wave

from .paths import is_link
from .plugins import CATALOG, verify_files

UNAVAILABLE = '语音转文字插件加载失败，请重新导入官方插件包，或关闭转写后导出。'


def _worker(connection, root, spec):
    # Do not let diagnostics from the native decoder reach the desktop console.
    if sys.stderr is not None:
        with open(os.devnull, 'w') as sink:
            os.dup2(sink.fileno(), 2)
    with connection:
        try:
            verify_files(root, spec)
            path = root/'worker.py'
            source = path.read_bytes()
            if hashlib.sha256(source).hexdigest() != spec['files']['worker.py'][1]:
                return
            # Ignore any local bytecode cache. Only the pinned, verified source is loaded.
            module = {'__name__': 'moect_sensevoice', '__file__': str(path)}
            exec(compile(source, str(path), 'exec'), module)
            while True:
                wav = connection.recv_bytes().decode('utf-8')
                if not wav:
                    return
                try:
                    text = module['transcribe'](wav)
                except (ValueError, EOFError, wave.Error, FileNotFoundError):
                    text = ''
                connection.send_bytes(text.encode('utf-8'))
        except (EOFError, OSError, ValueError, RuntimeError, ImportError):
            return


class Transcriber:
    def __init__(self, root, storage, scope, check, spec=None):
        self.root, self.check = root, check
        self.lock = threading.Lock()
        self.process = self.pipe = self.db = None
        self.failed = False
        self.spec = spec or CATALOG['sensevoice']
        self.cache_key = hashlib.sha256(self.spec['sha256'].encode('ascii'))
        self.cache = storage/'transcript-cache'/hashlib.sha256((scope or '').encode()).hexdigest()[:24]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._close_cache()
        if self.pipe is not None:
            try:
                self.pipe.send_bytes(b'')
            except OSError:
                pass
            self.pipe.close()
        if self.process is not None:
            self.process.join(timeout=0.5)
            if self.process.is_alive():
                self.process.terminate()
                self.process.join(timeout=2)
            if not self.process.is_alive():
                self.process.close()

    def _recognize(self, wav):
        if self.process is None:
            import multiprocessing
            context = multiprocessing.get_context('spawn')
            self.pipe, child = context.Pipe()
            with child:
                process = context.Process(target=_worker, args=(child, self.root, self.spec), daemon=True)
                process.start()
                self.process = process
        self.pipe.send_bytes(str(wav.resolve()).encode('utf-8'))
        deadline = time.monotonic() + 90
        while not self.pipe.poll(0.15):
            self.check()
            if time.monotonic() > deadline or not self.process.is_alive():
                raise TimeoutError()
        return self.pipe.recv_bytes(65536).decode('utf-8').strip()

    def _open_cache(self):
        path = self.cache/'transcripts.sqlite'
        if self.cache.resolve() != self.cache or (os.path.lexists(path) and is_link(path)):
            raise OSError()
        self.cache.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=0, check_same_thread=False, isolation_level=None)
        self.db.execute('CREATE TABLE IF NOT EXISTS transcript (id BLOB PRIMARY KEY, text TEXT) WITHOUT ROWID')

    def _close_cache(self):
        if self.db is not None:
            self.db.close()
            self.db = None
        self.cache = None

    def __call__(self, blob, wav):
        # No job may run duplicate inferences or load extra copies in batch threads.
        with self.lock:
            self.check()
            if self.failed:
                raise RuntimeError(UNAVAILABLE)
            if self.cache is not None:
                key = self.cache_key.copy()
                key.update(blob)
                key = key.digest()
                try:
                    if self.db is None:
                        self._open_cache()
                    row = self.db.execute('SELECT text FROM transcript WHERE id=?', (key,)).fetchone()
                    if row and isinstance(row[0], str) and row[0]:
                        return row[0]
                except (OSError, sqlite3.Error):
                    # A busy, read-only or damaged optional cache must not stall every clip.
                    self._close_cache()
            try:
                text = self._recognize(wav)
            except (EOFError, OSError, RuntimeError) as exc:
                self.failed = True
                raise RuntimeError(UNAVAILABLE) from exc
            self.check()
            if not any(ch.isalnum() for ch in text):
                return ''
            if self.db is not None:
                try:
                    self.db.execute('INSERT OR REPLACE INTO transcript VALUES (?, ?)', (key, text))
                except sqlite3.Error:
                    self._close_cache()
            return text
