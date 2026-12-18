"""Local pronunciation overrides for translated speech only."""
from collections import Counter
import re


class VoiceTerms:
    def __init__(self, raw):
        self.names = {}
        aliases = []
        for item in re.split(r'[,，;；\n]+', raw):
            name, sep, target = item.partition('翻译为')
            if name.strip():
                aliases.extend(x.strip() for x in name.split('、') if x.strip())
            if sep:
                if target.strip():
                    self.names.update(dict.fromkeys(aliases, target.strip()))
                aliases.clear()
        self.pattern = (re.compile('|'.join(map(re.escape, sorted(self.names, key=len, reverse=True))))
                        if self.names else None)
        self.hint = ('仅在译文中逐字保留正文中的人名、昵称和专名，每次出现都保留，不音译、不省略、不附读音或解释。'
                     if self.names else '')

    def apply(self, text):
        if not self.pattern or not isinstance(text, str):
            return text
        return self.pattern.sub(lambda m: self.names[m[0]], text)

    def missing(self, original, translated):
        if not self.pattern:
            return False
        expected = Counter(self.names[m[0]] for m in self.pattern.finditer(original))
        return any(translated.count(name) < count for name, count in expected.items())

    def protect(self, text):
        tokens = {}
        def token(match):
            key = f'__NAME{len(tokens)}__'
            while key in text or key in tokens:
                key = '_' + key
            tokens[key] = self.names[match[0]]
            return key
        return (self.pattern.sub(token, text) if self.pattern else text), tokens
