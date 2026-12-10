from pathlib import Path
import hashlib
import json
import os
import time
from core.contracts import SubjectSnapshot, digest

DEFAULT_MAX_CHARS = 2000


def truncate_profile(text, budget):
    """Trim a subject profile on complete paragraph boundaries.

    The profile is untrusted dynamic context, so it is trimmed before it can
    consume budget meant for persona/history. Returns (text, truncated, reason).
    """
    if budget is None or len(text) <= budget:
        return text, False, ''
    if budget <= 0:
        return '', True, 'profile.paragraph_cap'
    parts = [part for part in text.split('\n\n')]
    kept, used = [], 0
    for part in parts:
        need = len(part) + (2 if kept else 0)
        if used + need > budget:
            break
        kept.append(part)
        used += need
    if not kept:
        # A single oversized paragraph is still cut on a sentence boundary.
        clipped = text[:max(0, budget)]
        boundary = max(clipped.rfind('。'), clipped.rfind('！'), clipped.rfind('？'),
                       clipped.rfind('\n'), clipped.rfind('. '))
        if boundary > budget // 3:
            clipped = clipped[:boundary + 1]
        return clipped, True, 'profile.paragraph_cap'
    return '\n\n'.join(kept), True, 'profile.paragraph_cap'


class SubjectProfiles:
    """Per-chat-subject user.md storage.

    A subject is a normalized identity (tenant + channel + kind + platform
    subject id, plus the group id for group chats). Files are addressed by a
    hash of that id so external ids never become path segments.
    """

    def __init__(self, root, clock=None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.now = clock or time.time

    @staticmethod
    def subject_id(conversation, actor, person_id=None, *, bot_user_id='',
                   group_isolation=True):
        if not actor or not actor.platform_user_id:
            return ''
        if bot_user_id and actor.platform_user_id == bot_user_id:
            return ''
        tenant = conversation.tenant_id or actor.tenant_id
        channel = conversation.channel_id or actor.channel_id
        if conversation.conversation_type == 'group':
            if group_isolation:
                return 'group:' + tenant + ':' + channel + ':' + conversation.conversation_id + ':' + actor.platform_user_id
            return 'person:' + tenant + ':' + (person_id or (channel + ':' + actor.platform_user_id))
        return 'person:' + tenant + ':' + (person_id or (channel + ':' + actor.platform_user_id))

    @staticmethod
    def _path(subject_id):
        return hashlib.sha256(subject_id.encode('utf-8')).hexdigest() + '.json'

    def _read(self, subject_id):
        if not subject_id:
            return None
        path = self.root / self._path(subject_id)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text('utf-8'))
            if not isinstance(data, dict) or data.get('subject_id') != subject_id:
                return None
            if not isinstance(data.get('text'), str) or not isinstance(data.get('version'), int):
                return None
            return data
        except (OSError, ValueError, TypeError):
            return None

    def _resolve(self, subject_id, depth=0):
        data = self._read(subject_id)
        if not data:
            return None, None
        merged = data.get('merged_into') or ''
        if merged:
            if merged == subject_id or depth >= 8:
                return None, data
            target, target_id = self._resolve(merged, depth + 1)
            if target is not None:
                return target, target_id
            return None, data
        if data.get('deleted'):
            return None, data
        return data, subject_id

    def snapshot(self, subject_id):
        data, resolved_id = self._resolve(subject_id) if subject_id else (None, None)
        if data is None:
            return SubjectSnapshot(subject_id=subject_id or '',
                                   subject_hash=digest(subject_id) if subject_id else '')
        return SubjectSnapshot(subject_id=resolved_id, subject_hash=digest(resolved_id),
                               text=data['text'], version=data['version'])

    def get(self, subject_id):
        data, _ = self._resolve(subject_id) if subject_id else (None, None)
        return '' if data is None else data['text']

    def save(self, subject_id, text, *, max_chars=DEFAULT_MAX_CHARS, source='admin'):
        if (not isinstance(subject_id, str) or not subject_id or len(subject_id) > 512
                or not isinstance(text, str) or '\x00' in text):
            raise ValueError('聊天对象档案数据无效')
        if len(text) > max_chars:
            raise ValueError('聊天对象档案超过长度上限')
        previous = self._read(subject_id) or {}
        version = int(previous.get('version', 0)) + 1
        data = {'subject_id': subject_id, 'text': text, 'version': version,
                'updated_at': self.now(), 'source': source, 'deleted': False,
                'merged_into': ''}
        path = self.root / self._path(subject_id)
        temporary = path.with_name(path.name + '.tmp')
        temporary.write_bytes(json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'))
        os.replace(temporary, path)
        return data

    def delete(self, subject_id, *, source='admin'):
        data = self._read(subject_id)
        if not data:
            raise ValueError('未知聊天对象档案')
        data['deleted'] = True
        data['updated_at'] = self.now()
        data['source'] = source
        path = self.root / self._path(subject_id)
        temporary = path.with_name(path.name + '.tmp')
        temporary.write_bytes(json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'))
        os.replace(temporary, path)
        return data

    def merge(self, source_id, target_id, *, max_chars=DEFAULT_MAX_CHARS):
        """Merge one subject into another, keeping an auditable archive entry.

        Existing target text wins over the merged source; a disagreement is
        reported instead of silently choosing one. Source is soft-deleted with a
        pointer so the operation can be inspected and undone manually.
        """
        if source_id == target_id:
            raise ValueError('合并对象相同')
        source = self._read(source_id)
        if not source or source.get('deleted'):
            raise ValueError('未知或已删除的源档案')
        target = self._read(target_id)
        conflict = bool(target and target.get('text') and source.get('text')
                        and target['text'] != source['text'])
        merged_text = (target or {}).get('text') or source.get('text', '')
        result = self.save(target_id, merged_text, max_chars=max_chars, source='merge')
        archive = dict(source)
        archive['deleted'] = True
        archive['merged_into'] = target_id
        archive['updated_at'] = self.now()
        archive['source'] = 'merge'
        path = self.root / self._path(source_id)
        temporary = path.with_name(path.name + '.tmp')
        temporary.write_bytes(json.dumps(archive, ensure_ascii=False, indent=2).encode('utf-8'))
        os.replace(temporary, path)
        return {'target': result, 'conflict': conflict, 'source_text': source.get('text', '')}

    def restore(self, subject_id):
        """Undo a soft delete or merge for one source record."""
        data = self._read(subject_id)
        if not data:
            raise ValueError('未知聊天对象档案')
        data['deleted'] = False
        data['merged_into'] = ''
        data['updated_at'] = self.now()
        data['source'] = 'restore'
        path = self.root / self._path(subject_id)
        temporary = path.with_name(path.name + '.tmp')
        temporary.write_bytes(json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'))
        os.replace(temporary, path)
        return data

    def listing(self):
        result = []
        for path in self.root.glob('*.json'):
            try:
                data = json.loads(path.read_text('utf-8'))
            except (OSError, ValueError, TypeError):
                continue
            if not isinstance(data, dict) or not data.get('subject_id'):
                continue
            result.append({'subject_id': data['subject_id'], 'text': data.get('text', ''),
                           'version': int(data.get('version', 0)),
                           'updated_at': data.get('updated_at', 0),
                           'deleted': bool(data.get('deleted')),
                           'merged_into': data.get('merged_into', '')})
        return sorted(result, key=lambda row: (row['deleted'], row['subject_id']))
