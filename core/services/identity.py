import json
from core.contracts import ActorKey, PersonKey, digest, plain


class IdentityService:
    def __init__(self, store):self.store=store

    def memory_person(self, actor):
        """Stable person id for the four-layer memory model.

        Unlike the legacy separate-mode PersonKey, this does not include the
        conversation key, so user memory can follow a user across chats.
        """
        actor_hash = digest(plain(actor))
        table = self.store._table('account_links')
        row = self.store.db.execute(f'SELECT person_id FROM {table} WHERE actor_key=? AND tenant=?',
                                    (actor_hash, actor.tenant_id)).fetchone()
        return row[0] if row else f'{actor.channel_id}:{actor.platform_user_id}'

    def resolve(self, conv, actor, config):
        actor_hash=digest(plain(actor))
        table = self.store._table('account_links')
        row=self.store.db.execute(f'SELECT person_id FROM {table} WHERE actor_key=? AND tenant=?',(actor_hash,actor.tenant_id)).fetchone()
        person_id=row[0] if row else f'{actor.channel_id}:{actor.platform_user_id}'
        shared_key=json.dumps([actor.tenant_id,person_id],ensure_ascii=False,separators=(',',':'))
        return PersonKey(actor.tenant_id, person_id), 'same', shared_key
