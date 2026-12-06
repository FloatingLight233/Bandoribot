import json
from core.contracts import ActorKey, PersonKey, digest, plain


class IdentityService:
    def __init__(self, store):self.store=store

    def memory_person(self, actor):
        """Stable person id for the four-layer memory model.

        Unlike the legacy separate-mode PersonKey, this does not include the
        conversation key, so persona_person memory can follow a user across chats.
        """
        actor_hash = digest(plain(actor))
        row = self.store.db.execute('SELECT person_id FROM account_links WHERE actor_key=? AND tenant=?',
                                    (actor_hash, actor.tenant_id)).fetchone()
        return row[0] if row else f'{actor.channel_id}:{actor.platform_user_id}'

    def resolve(self, conv, actor, config):
        actor_hash=digest(plain(actor))
        row=self.store.db.execute('SELECT person_id FROM account_links WHERE actor_key=? AND tenant=?',(actor_hash,actor.tenant_id)).fetchone()
        person_id=row[0] if row else f'{actor.channel_id}:{actor.platform_user_id}'
        shared_key=json.dumps([actor.tenant_id,person_id],ensure_ascii=False,separators=(',',':'))
        settings=config['identity']
        overrides={r['scope']:r['mode'] for r in self.store.db.execute(
            'SELECT scope,mode FROM identity_overrides WHERE (scope=? AND scope_key=?) OR (scope=? AND scope_key=?)',
            ('conversation',conv.key,'person',shared_key))}
        mode=(overrides.get('conversation') or settings['conversation_overrides'].get(conv.key)
              or overrides.get('person') or settings['person_overrides'].get(shared_key) or settings['link_mode'])
        person=PersonKey(actor.tenant_id,digest([conv.key,actor.platform_user_id]) if mode=='separate' else person_id)
        return person,mode,shared_key
