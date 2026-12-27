"""One retention policy and scheduler per workspace."""
import asyncio
from contextlib import closing
from datetime import datetime
import json
import logging
import re
import sqlite3
import time
from uuid import uuid4

from core.core_cleanup import safe_path
from core.services.media import MEDIA_LOCK

DEFAULTS = dict(at='04:00', trace=7, details=14, tools=30, chat=0, interval=1,
                media=30, success=180, failed=3, temp=1)
HASH = re.compile(r'[0-9a-f]{64}')
LOG = logging.getLogger(__name__)


def validate(policy):
    if (not isinstance(policy, dict) or policy.keys() != DEFAULTS.keys()
            or not isinstance(policy['at'], str)
            or not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', policy['at'])
            or any(type(v) is not int or not (1 if k == 'interval' else 0) <= v <= 36500
                   for k, v in policy.items() if k != 'at')):
        raise ValueError('请填写有效时间和 0–36500 的整数天数')
    return policy


def maintain_db(path, cutoff, refs):
    with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if path.name == 'shared.sqlite3':
            sources = ['memories']
        else:
            with db:
                if 'details' in cutoff:
                    db.execute("UPDATE turns SET trace='[]' WHERE created_at<? AND trace!='[]'", (cutoff['details'],))
                    db.execute("UPDATE jobs SET trace='[]' WHERE created_at<? AND trace!='[]'", (cutoff['details'],))
                if 'tools' in cutoff:
                    db.execute('DELETE FROM tool_history WHERE turn_id IN (SELECT turn_id FROM turns WHERE created_at<?)', (cutoff['tools'],))
                if 'chat' in cutoff:
                    db.execute('DELETE FROM message_metadata WHERE message_id IN (SELECT id FROM messages WHERE created_at<?)', (cutoff['chat'],))
                    db.execute('DELETE FROM messages WHERE created_at<?', (cutoff['chat'],))
            sources = ['message_metadata', 'jobs']
            sources.extend(t for t in ('tool_tasks', 'memories', 'tool_history') if t in tables)
        if 'media' in cutoff:
            for table in sources:
                for payload, in db.execute(f'SELECT payload FROM {table} WHERE length(payload)>=64'):
                    refs.update(HASH.findall(payload))


def sweep(root, policy):
    now = time.time()
    cutoff = {k: now - days * 86400 for k, days in validate(policy).items() if k not in ('at', 'interval') and days}
    data = root / 'data'
    refs = set()
    # Include stopped and unregistered databases. Never infer orphanhood on scan failure.
    safe_path(root, data / 'cores' / '.probe')
    databases = [data / 'chatbot.sqlite3', data / 'shared.sqlite3']
    cores = data / 'cores'
    if cores.exists():
        databases.extend(p for p in cores.iterdir() if p.suffix == '.sqlite3')
    errors = 0
    for db in databases:
        try:
            safe_path(root, db)
            if db.exists():
                maintain_db(db, cutoff, refs)
        except (OSError, ValueError, TypeError, sqlite3.Error):
            LOG.exception('数据库清理失败，跳过共享媒体原件')
            cutoff.pop('media', None)
            errors += 1
    for folder in ('trace', 'media'):
        directory = data / folder
        safe_path(root, directory / '.probe')
        if not directory.exists():
            continue
        for path in directory.iterdir():
            key, suffix = path.name[:64], path.name[64:]
            if not HASH.fullmatch(key) or path.is_symlink() or not path.is_file():
                continue
            try:
                if folder == 'trace':
                    if suffix == '.json' and path.stat().st_mtime < cutoff.get('trace', 0):
                        path.unlink()
                elif suffix == '.parse.json':
                    if path.stat().st_mtime >= max(cutoff.get('success', 0), cutoff.get('failed', 0)):
                        continue
                    with MEDIA_LOCK:
                        result = json.loads(path.read_text('utf8'))
                        status = result.get('status') if isinstance(result, dict) else None
                        if status in ('success', 'failed') and path.stat().st_mtime < cutoff.get(status, 0):
                            path.unlink()
                elif re.fullmatch(r'\.parse\.[a-f0-9]{32}\.tmp', suffix):
                    if path.stat().st_mtime < cutoff.get('temp', 0):
                        path.unlink()
                elif suffix in ('.bin', '.json') and key not in refs and 'media' in cutoff:
                    with MEDIA_LOCK:
                        pair = [directory / (key + ext) for ext in ('.bin', '.json')]
                        if any(p.is_symlink() for p in pair):
                            continue
                        files = [p for p in pair if p.is_file()]
                        if all(p.stat().st_mtime < cutoff['media'] for p in files):
                            for p in files:
                                p.unlink()
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                errors += 1
                LOG.warning('清理文件失败 %s', path.name)
    return errors


def due(previous, now, at):
    h, m = map(int, at.split(':'))
    return previous < now.replace(hour=h, minute=m, second=0, microsecond=0) <= now


class Retention:
    def __init__(self, root):
        self.root = root
        self.path = root / 'data' / 'retention.json'
        self.changed = asyncio.Event()
        self.policy = None
        self.status = ''
        try:
            safe_path(root, self.path)
            self.policy = validate(json.loads(self.path.read_text('utf8'))) if self.path.exists() else DEFAULTS.copy()
        except (ValueError, OSError):
            self.status = '配置异常，清理已暂停，请重新保存'

    def save(self, policy):
        validate(policy)
        safe_path(self.root, self.path)
        self.path.parent.mkdir(exist_ok=True)
        tmp = self.path.with_suffix('.' + uuid4().hex + '.tmp')
        try:
            tmp.write_text(json.dumps(policy, indent=2), encoding='utf8')
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)
        if self.policy is None:
            self.status = ''
        self.policy = policy
        self.changed.set()

    async def run(self, *, startup=False):
        if self.policy is None:
            return
        try:
            policy = self.policy.copy()
            today = datetime.now().date()
            if not startup and (today - self.last_chat).days < policy['interval']:
                policy['chat'] = 0
            errors = await asyncio.to_thread(sweep, self.root, policy)
            if policy['chat'] and not errors:
                self.last_chat = today
            self.status = datetime.now().strftime('%Y-%m-%d %H:%M') + (' 清理完成' if not errors else f' 有 {errors} 项清理失败，请查看日志')
        except Exception:
            LOG.exception('本地数据清理失败')
            self.status = '清理失败，请查看日志'

    async def lifecycle(self, app):
        self.last_chat = datetime.min.date()
        await self.run(startup=True)
        stop = asyncio.Event()

        async def daily():
            previous = datetime.now()
            while not stop.is_set():
                self.changed.clear()
                try:
                    await asyncio.wait_for(self.changed.wait(), 20)
                except TimeoutError:
                    now = datetime.now()
                    if self.policy and due(previous, now, self.policy['at']):
                        await self.run()
                    previous = now
                else:
                    previous = datetime.now()

        task = asyncio.create_task(daily())
        try:
            yield
        finally:
            stop.set()
            self.changed.set()
            await task
