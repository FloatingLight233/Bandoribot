"""Conservative write-side confirmation. Similar topics alone are not evidence."""
from dataclasses import replace
import re
import unicodedata
from core.contracts import memory_owner_key


def fact(text):
    text = unicodedata.normalize('NFKC',text).strip().casefold()
    text = re.sub(r'\s+', ' ', text).rstrip('。! .')
    # Restrict paraphrases to affirmative, single-subject preferences.
    # Avoid substituting inside negations, names, quotations or past-tense facts.
    matched = re.fullmatch(r'(用户|对方|我)?(?:平时)?(?:很)?(?:喜欢|喜爱|爱好)([^，。！？；“”「」]+)',text)
    if matched:
        subject, obj = matched.groups()
        obj = re.sub(r'(音乐节奏游戏|音乐游戏)$','音游',obj)
        return (subject or '', '喜欢',obj)
    return text


def confirmation(old,new):
    if (not old or new.supersedes or old.kind != new.kind or old.audience != new.audience
            or memory_owner_key(old)!=memory_owner_key(new) or fact(old.content)!=fact(new.content)):
        return None
    evidence = tuple(dict.fromkeys((*old.evidence,*new.evidence)))
    if evidence == old.evidence and new.last_confirmed_at<=old.last_confirmed_at:
        return old
    return replace(old,evidence=evidence,last_confirmed_at=max(old.created_at,old.last_confirmed_at,new.created_at,new.last_confirmed_at))
