"""Local image samples shared by account exports."""
import heapq
import os
import time
from pathlib import Path

from .paths import is_link
from wx4.media import SIG_V2


def recent_image_samples(data, cancel=lambda: None, limit=40, seconds=8):
    if limit <= 0 or seconds <= 0:
        return []
    account = Path(data.account_dir()).resolve()
    started = time.monotonic()
    deadline = started + seconds
    discovery_deadline = started + seconds / 2
    attach = account / 'msg/attach'
    ranked = []
    recent = []
    visited = 0
    seen = set()

    def sample_directory(base, until, max_files=50000):
        nonlocal visited
        batch_end = min(50000, visited + max_files)
        cancel()
        if visited >= batch_end or time.monotonic() >= until or not base.is_dir() or is_link(base):
            return
        for directory, dirs, files in os.walk(base, followlinks=False):
            cancel()
            if visited >= batch_end or time.monotonic() >= until:
                return
            dirs[:] = [name for name in dirs if not is_link(Path(directory) / name)]
            for name in files:
                cancel()
                if visited >= batch_end or time.monotonic() >= until:
                    return
                visited += 1
                path = Path(directory) / name
                if path in seen:
                    continue
                seen.add(path)
                if is_link(path) or not path.resolve().is_relative_to(account):
                    continue
                try:
                    stat = path.stat()
                    if not 31 <= stat.st_size <= 128 * 1024 * 1024:
                        continue
                    sample = (stat.st_mtime, str(path))
                    if len(recent) == limit and sample <= recent[0]:
                        continue
                    with path.open('rb') as source:
                        if source.read(6) != SIG_V2:
                            continue
                    # Publish each verified sample immediately: a later timeout
                    # must not discard files already checked in this directory.
                    if len(recent) < limit:
                        heapq.heappush(recent, sample)
                    else:
                        heapq.heapreplace(recent, sample)
                except OSError:
                    continue

    def children(parent):
        cancel()
        if time.monotonic() >= discovery_deadline or not parent.is_dir() or is_link(parent):
            return
        try:
            for path in parent.iterdir():
                cancel()
                if time.monotonic() >= discovery_deadline:
                    return
                if not is_link(path) and path.is_dir() and path.resolve().is_relative_to(account):
                    yield path
        except OSError:
            return

    def add_directory(directory):
        if not directory.is_dir() or is_link(directory) or not directory.resolve().is_relative_to(account):
            return
        if not recent:
            # Empty/non-V2 directories must not disable early sampling in later
            # directories. Each short batch still shares the discovery deadline.
            until = min(discovery_deadline, time.monotonic() + min(0.25, seconds / 8))
            sample_directory(directory, until, max_files=limit)
        try:
            ranked.append((directory.stat().st_mtime, str(directory)))
        except OSError:
            pass

    # Directory discovery only prioritizes traversal; reserve half the total
    # budget for file reads even when directory metadata is slow.
    for session in children(attach):
        if time.monotonic() >= discovery_deadline:
            break
        for month in children(session):
            if time.monotonic() >= discovery_deadline:
                break
            add_directory(month / 'Img')
    for month in children(account / 'cache'):
        if time.monotonic() >= discovery_deadline:
            break
        add_directory(month / 'Sns')
    for bucket in ('data', 'mid', 'thumb'):
        if time.monotonic() >= discovery_deadline:
            break
        add_directory(account / 'business/favorite' / bucket)

    # Overwrites need not update directory times. Keep comparing actual file
    # times across directories after the heap reaches its sample limit.
    bases = [Path(path) for _, path in sorted(ranked, reverse=True)]
    bases.append(attach)  # Retain bounded fallback for older/unusual layouts.
    for base in bases:
        cancel()
        if visited >= 50000 or time.monotonic() >= deadline:
            break
        sample_directory(base, deadline)
    return [Path(row[1]) for row in sorted(recent, reverse=True)]
