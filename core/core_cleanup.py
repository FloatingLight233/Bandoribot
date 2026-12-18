"""Delete only owned core files, with rollback and restart recovery."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import sqlite3

from core.contracts import digest
from core.launch import _validate_id


def safe_path(root, path):
    """Reject redirected ancestors and trees before moving or removing anything."""
    root, path = Path(root).resolve(), Path(path)
    path.relative_to(root)
    for item in (path, *path.parents):
        if item == root:
            break
        if item.is_symlink() or (hasattr(item, 'is_junction') and item.is_junction()):
            raise ValueError('核心文件路径包含链接，无法安全删除')
    if not path.resolve().is_relative_to(root):
        raise ValueError('核心文件不在工作区内')
    if path.is_dir():
        for parent, dirs, files in os.walk(path, followlinks=False):
            for name in dirs + files:
                item = Path(parent) / name
                if item.is_symlink() or (hasattr(item, 'is_junction') and item.is_junction()):
                    raise ValueError('核心目录包含链接，无法安全删除')
    return path


def database_path(root, cid):
    return root / 'data' / ('chatbot.sqlite3' if cid == 'default' else f'cores/{cid}.sqlite3')


def turn_ids(root, cid):
    path = safe_path(root, database_path(root, cid))
    if not path.exists():
        return set()
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
    try:
        return {row[0] for row in db.execute('SELECT turn_id FROM turns')}
    finally:
        db.close()


class CoreFiles:
    def __init__(self, root, launchers, cid, name):
        self.root, self.launchers = Path(root).resolve(), launchers
        self.cid, self.name = _validate_id(cid), name
        self.staging = self.root / 'data' / ('.core-delete-' + cid)

    def allowed(self, path):
        rel = path.relative_to(self.root).as_posix()
        db = database_path(self.root, self.cid).relative_to(self.root).as_posix()
        return (rel == self.launchers.filename(self.name)
                or rel in (f'data/cores/{self.cid}',
                           f'data/gptsovits_voice/cores/{self.cid}',
                           f'data/luvpet/cores/{self.cid}')
                or rel == db or rel in (db + '-wal', db + '-shm', db + '-journal')
                or re.fullmatch(re.escape(db) + r'\.pre-(?:m2|memory-v3|memory-v4)-[0-9]+\.bak', rel)
                or re.fullmatch(r'data/trace/[0-9a-f]{64}\.json', rel))

    def prepare(self, other_ids):
        self.launchers.preflight(self.cid, self.name)
        paths = [self.root / self.launchers.filename(self.name),
                 self.root / 'data' / 'cores' / self.cid,
                 self.root / 'data' / 'gptsovits_voice' / 'cores' / self.cid,
                 self.root / 'data' / 'luvpet' / 'cores' / self.cid]
        db = database_path(self.root, self.cid)
        paths += [db, *(Path(str(db) + s) for s in ('-wal', '-shm', '-journal'))]
        paths += [p for p in db.parent.glob(db.name + '.pre-*.bak') if self.allowed(p)]
        owned_turns = turn_ids(self.root, self.cid)
        for other in other_ids:
            owned_turns -= turn_ids(self.root, other)
        paths += [self.root / 'data' / 'trace' / (digest(tid) + '.json') for tid in owned_turns]
        paths = [safe_path(self.root, p) for p in paths if os.path.lexists(p)]
        safe_path(self.root, self.staging)
        self.staging.mkdir()  # Existing journal must be recovered first.
        record = {'id': self.cid, 'name': self.name,
                  'paths': [p.relative_to(self.root).as_posix() for p in paths]}
        from core.launch import _publish
        try:
            _publish(self.staging / 'manifest.json', json.dumps(record).encode())
        except BaseException:
            self.staging.rmdir()
            raise
        try:
            for index, path in enumerate(paths):
                path.rename(self.staging / str(index))
        except BaseException:
            self.finish(restore=True)
            raise

    def finish(self, *, restore=False):
        safe_path(self.root, self.staging)
        manifest = self.staging / 'manifest.json'
        record = json.loads(manifest.read_bytes())
        if record['id'] != self.cid or record['name'] != self.name:
            raise ValueError('核心清理记录不匹配')
        paths = [self.root / p for p in record['paths']]
        for path in paths:
            if not self.allowed(path):
                raise ValueError('核心清理路径不属于私有文件')
            safe_path(self.root, path)
        for index, path in enumerate(paths):
            staged = self.staging / str(index)
            if not os.path.lexists(staged):
                continue
            if restore:
                if os.path.lexists(path):
                    raise ValueError('核心清理恢复遇到文件冲突')
                staged.rename(path)
            elif staged.is_dir():
                shutil.rmtree(staged)
            else:
                staged.unlink()
        manifest.unlink()
        self.staging.rmdir()


def recover_core_files(root, launchers, cores):
    warnings = []
    for path in (root / 'data').glob('.core-delete-*'):
        try:
            safe_path(root, path)
            if not any(path.iterdir()):
                path.rmdir()
                continue
            record = json.loads((path / 'manifest.json').read_bytes())
            files = CoreFiles(root, launchers, record['id'], record['name'])
            if files.staging != path:
                raise ValueError('核心清理目录不匹配')
            files.finish(restore=files.cid in cores)
        except (OSError, ValueError, KeyError, TypeError):
            warnings.append('核心私有文件清理未完成，请检查 ' + path.name)
    return warnings
