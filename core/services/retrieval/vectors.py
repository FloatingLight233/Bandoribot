"""Optional lazy CPU embeddings with bounded per-scope content cache."""
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import os
import sqlite3
import threading
import math
from .downloads import paths, REVISIONS

LOCK = threading.RLock()
QUERY_CACHE = {}

MODELS = {'multilingual-e5-small':('mean','query: ','passage: '),
          'bge-small-zh-v1.5':('cls','为这个句子生成表示以用于检索相关文章：','')}


@lru_cache(maxsize=2)
def session(model, directory, threads, length, fingerprint):
    from tokenizers import Tokenizer
    import onnxruntime as ort
    if model in MODELS:
        tokenizer, graph = paths(model)
    else:
        tokenizer,graph = (str(Path(directory)/n) for n in ('tokenizer.json','model.onnx'))
    tok = Tokenizer.from_file(tokenizer)
    tok.enable_truncation(max_length=length)
    tok.enable_padding(pad_id=tok.token_to_id('<pad>') or 0)
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    return tok,ort.InferenceSession(graph,options,providers=['CPUExecutionProvider'])


def encode(texts,cfg,rev):
    if cfg['provider']=='remote':
        import httpx
        key = os.environ.get(cfg['key_env'])
        if key:
            from core.observability import register_secrets
            register_secrets([key])
        headers = {'Authorization':'Bearer '+key} if key else {}
        response = httpx.post(cfg['endpoint'].rstrip('/')+'/embeddings',headers=headers,
                              json={'model':cfg['model'],'input':texts},timeout=15)
        response.raise_for_status()
        rows = sorted(response.json()['data'],key=lambda r:r['index'])
        if [r['index'] for r in rows]!=list(range(len(texts))):
            raise ValueError('Incomplete embeddings')
        return [r['embedding'] for r in rows]
    import numpy as np
    model = cfg['model']
    tok,engine = session(model,cfg['directory'],cfg['threads'],cfg['max_length'],rev)
    batch = tok.encode_batch(texts)
    values = {name:np.asarray([getattr(row,attr) for row in batch],dtype=np.int64)
              for name,attr in [('input_ids','ids'),('attention_mask','attention_mask'),('token_type_ids','type_ids')]}
    vectors = engine.run(None,{i.name:values[i.name] for i in engine.get_inputs()})[0]
    if vectors.ndim==3:
        mask = values['attention_mask'][...,None]
        pooling = MODELS[model][0] if model in MODELS else cfg['pooling']
        vectors = vectors[:,0] if pooling=='cls' else (vectors*mask).sum(1)/mask.sum(1).clip(min=1)
    if vectors.ndim!=2 or len(vectors)!=len(texts):
        raise ValueError('Invalid ONNX output')
    return vectors.tolist()


def similarities(query,docs,settings,scope):
    cfg = dict(settings)
    model = cfg['model']
    rev = ''
    if cfg['provider']=='local':
        if model in MODELS:
            rev = revision(model)
        else:
            rev = str([(Path(cfg['directory'])/n).stat().st_mtime_ns for n in ('tokenizer.json','model.onnx')])
    _,qp,dp = MODELS.get(model,('',cfg['query_prefix'],cfg['document_prefix']))
    fingerprint = json.dumps([scope,cfg,rev],sort_keys=True)
    texts = [qp+query.strip(),*(dp+text for text in docs.values())]
    keys = [hashlib.sha256((fingerprint+'\0'+t).encode()).hexdigest() for t in texts]
    import array
    from contextlib import closing
    root = Path(os.getenv('BANDORIBOT_VECTOR_CACHE','data/vector-cache'))
    root.mkdir(parents=True,exist_ok=True)
    import time
    with LOCK, closing(sqlite3.connect(root/'vectors.sqlite')) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS vectors(k TEXT PRIMARY KEY,v BLOB)')
        vectors = {}
        # Share one encoding across persona and memory for the same turn.
        query_key = hashlib.sha256(json.dumps([scope.rsplit(':',1)[0],cfg,rev,texts[0]],sort_keys=True).encode()).digest()
        now = time.monotonic()
        for key in list(QUERY_CACHE):
            if QUERY_CACHE[key][0]+15<now:
                del QUERY_CACHE[key]
        if query_key in QUERY_CACHE:
            vectors[keys[0]] = QUERY_CACHE[query_key][1]
        db.execute('CREATE TABLE IF NOT EXISTS entries(scope TEXT,k TEXT PRIMARY KEY)')
        db.execute('CREATE INDEX IF NOT EXISTS vector_scope ON entries(scope)')
        # Reconcile a filtered snapshot. Deleted or expired documents must
        # not remain retrievable under the old content key.
        existing = {row[0] for row in db.execute('SELECT k FROM entries WHERE scope=?',(scope,))}
        active = set(keys[1:])
        for stale in existing-active:
            db.execute('DELETE FROM vectors WHERE k=?',(stale,))
            db.execute('DELETE FROM entries WHERE k=?',(stale,))
        for k in active-existing:
            db.execute('INSERT OR REPLACE INTO entries VALUES(?,?)',(scope,k))
        for k,blob in db.execute('SELECT v.k,v.v FROM vectors v JOIN entries e ON e.k=v.k WHERE e.scope=?',(scope,)):
            vectors[k] = array.array('f',blob)
        missing = list({k:t for k,t in zip(keys,texts) if k not in vectors}.items())
        for start in range(0,len(missing),16):
            batch = missing[start:start+16]
            for (k,_),v in zip(batch,encode([t for _,t in batch],cfg,rev),strict=True):
                norm = math.sqrt(sum(x*x for x in v))
                if not norm or not math.isfinite(norm):
                    raise ValueError('Invalid vector')
                vectors[k] = array.array('f',(x/norm for x in v) if cfg['normalize'] else v)
                if k!=keys[0]:
                    db.execute('INSERT OR REPLACE INTO vectors VALUES(?,?)',(k,vectors[k].tobytes()))
        dimensions = {len(vectors[k]) for k in keys}
        if len(dimensions)!=1:
            raise ValueError('Embedding dimensions disagree')
        if len(QUERY_CACHE)>=128:
            QUERY_CACHE.pop(next(iter(QUERY_CACHE)))
        QUERY_CACHE[query_key] = (time.monotonic(),vectors[keys[0]])
        db.execute('DELETE FROM vectors WHERE rowid IN (SELECT rowid FROM vectors ORDER BY rowid DESC LIMIT -1 OFFSET 50000)')
    q = vectors[keys[0]]
    def cosine(v):
        dot = sum(x*y for x,y in zip(q,v,strict=True))
        if not cfg['normalize']:
            dot /= math.sqrt(sum(x*x for x in q)*sum(x*x for x in v))
        return min(1.,max(0.,dot))
    return {i:cosine(vectors[k]) for i,k in zip(docs,keys[1:])}


def revision(model):
    return REVISIONS[model]
