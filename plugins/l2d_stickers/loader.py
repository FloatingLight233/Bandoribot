"""Keep dynamically loaded plugin entries in sync with the cached renderer."""
import importlib
from pathlib import Path
from threading import Lock

from plugins.l2d_stickers import render

_lock = Lock()


def renderer():
    # The host reloads entry files independently of Python's package cache.
    with _lock:
        modified = Path(render.__file__).stat().st_mtime_ns
        if getattr(render, 'SOURCE_MTIME', None) != modified or not hasattr(render, 'timing_config'):
            importlib.reload(render)
        return render
