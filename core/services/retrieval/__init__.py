"""Scoped retrieval. Callers must filter eligibility before submitting documents."""
import threading
import logging
import math
import re
from collections import Counter, OrderedDict


STATUS = OrderedDict()
_STATUS_LOCK = threading.Lock()


def record(scope, mode, count, failure=''):
    with _STATUS_LOCK:
        STATUS[scope] = dict(mode=mode,count=count,fallback=failure)
        STATUS.move_to_end(scope)
        if len(STATUS)>256:
            STATUS.popitem(last=False)


def terms(text):
    words = re.findall(r'[a-z0-9_]+|[^\W_a-z0-9]+', text.casefold())
    return Counter(w[i:i+2] for w in words for i in range(max(1,len(w)-1)))


def score(query, documents, algorithm='bm25', embedding=None, scope='', previous='', options=None):
    options = options or {}
    k1, b = options.get('k1', 1.2), options.get('b', .75)
    if not documents or not query.strip():
        return {}
    q = query.strip().casefold()
    follow = len(q) <= 12 and re.search(r'她|他|它|这|那|然后|为什么|后来|继续|どう|それ|^(why|and|then)\b', q)
    turns = previous.strip().splitlines()[-2:] if follow else []
    context = next((x[-320:] for x in reversed(turns) if not re.fullmatch(
        r'(?:她|他|它|这|那|然后|后来|为什么|继续|嗯|好)[呢吗呀啊吧？?！!]*',x.strip())), '')
    chunks = [x.strip() for x in re.split(r'[，。！？,;!?\n]', q) if x.strip()]
    chunks = chunks or [q]
    docs = {i:terms(v) for i,v in documents.items()}
    df = Counter(t for ts in docs.values() for t in ts)
    avg = max(1,sum(t.total() for t in docs.values())/len(docs))
    def rank(keys, ts):
        common = keys.keys() & ts.keys()
        if algorithm == 'bigram':
            return len(common)/max(1,len(keys))
        length_penalty = k1*(1-b+b*ts.total()/avg)
        value = sum(math.log1p((len(docs)-df[t]+.5)/(df[t]+.5)) *
                    ts[t]*(1+k1)/(ts[t]+length_penalty) for t in common)
        return 1-math.exp(-value)
    query_terms = terms(q)
    segments = [terms(part) for part in chunks]
    previous_terms = terms(context)
    lexical = {}
    exact = set()
    for i,ts in docs.items():
        content = documents[i].casefold()
        if len(q)<=12 and q in content:
            exact.add(i)
        lexical[i] = max(max(rank(x,ts) for x in segments), .85*rank(previous_terms,ts) if context else 0)
        if context and (context in content or
                        (len(context)<=2 and any(t in content for t in context if t not in '吗呢啊呀？'))):
            exact.add(i)
        if len(q)>24 and any(len(t)>=2 and df[t]<=max(1,len(docs)//5) for t in query_terms.keys() & ts.keys()):
            lexical[i] = max(.35,lexical[i])
    result = lexical
    failure = ''
    if algorithm in ('embedding','hybrid') and embedding:
        try:
            from .vectors import similarities
            semantic = similarities(context+' '+q,documents,embedding,scope)
            # E5 cosine scores cluster near the top of the range. Retain a
            # narrow band around the best match instead of comparing to grams.
            floor = max(0.,max(semantic.values())-.035)
            if embedding['model']=='multilingual-e5-small':
                floor = max(.78,floor)
            best = set(sorted(semantic,key=semantic.get,reverse=True)[:options.get('vector_limit', 8)])
            semantic = {i:(max(0.,v) if v>=floor and i in best else 0.) for i,v in semantic.items()}
            if algorithm=='embedding':
                result = semantic
            else:
                result = dict.fromkeys(docs,0.)
                weight = options.get('vector_weight', .5)
                for scores, factor in ((semantic, weight), (lexical, 1-weight)):
                    for n,i in enumerate(sorted(scores,key=scores.get,reverse=True)):
                        if scores[i]>0:
                            result[i] += factor*scores[i]*10/(10+n)
        except Exception as exc:
            from .downloads import ModelPending
            failure = str(exc) if isinstance(exc, ModelPending) else type(exc).__name__
            logging.getLogger(__name__).warning('Embedding unavailable (%s), using BM25',failure)
    for i in exact:
        result[i] = 1.
    record(scope,'bm25' if failure else algorithm,len(docs),failure)
    return result
