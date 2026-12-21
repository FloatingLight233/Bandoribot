"""Pinned ONNX files shared by automatic retrieval and the model manager."""
import hashlib
import logging
import os
from pathlib import Path
import tempfile
import threading
import time

import httpx

REVISIONS = {
    'multilingual-e5-small': '761b726dd34fb83930e26aab4e9ac3899aa1fa78',
    'bge-small-zh-v1.5': '75c43b069aac4d136ba6bc1122f995fedcfd2781',
}
FILES = {
    'multilingual-e5-small': (
        ('tokenizer.json', 17082730, '0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39'),
        ('onnx/model_int8.onnx', 118054593, '4d24e2bc01a447951524466ef533e52944bf48509e6552810bcee1a2711cb02c')),
    'bge-small-zh-v1.5': (
        ('tokenizer.json', 439125, '48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26'),
        ('onnx/model_int8.onnx', 23903394, 'b9837c19ce154ff0726d398ee77abbc03a7faf0476c6f93016c84e531be7ebb5')),
}
_lock = threading.RLock()
_jobs = {}


def folder(model):
    root = Path(os.getenv('BANDORIBOT_VECTOR_CACHE', 'data/vector-cache'))
    return root / 'models' / model / REVISIONS[model]


def _valid(path, size, digest):
    if not path.is_file() or path.stat().st_size != size:
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == digest


def _fetch(model, root, update, allow_download):
    done = 0
    for name, size, digest in FILES[model]:
        path = root / name
        update(file=name, downloaded=done, state='checking')
        if not _valid(path, size, digest):
            if not allow_download:
                raise ValueError('checksum')
            path.parent.mkdir(parents=True, exist_ok=True)
            url = f'https://huggingface.co/Xenova/{model}/resolve/{REVISIONS[model]}/{name}'
            update(state='downloading')
            with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.part', delete=False) as stream:
                partial = Path(stream.name)
            try:
                with httpx.stream('GET', url, follow_redirects=True, timeout=60) as response:
                    response.raise_for_status()
                    with partial.open('wb') as out:
                        for chunk in response.iter_bytes(256 * 1024):
                            if out.tell() + len(chunk) > size:
                                raise ValueError('size')
                            out.write(chunk)
                            update(downloaded=done + out.tell())
                update(state='checking')
                if not _valid(partial, size, digest):
                    raise ValueError('checksum')
                partial.replace(path)
            finally:
                partial.unlink(missing_ok=True)
        done += size
        update(downloaded=done)


def _run(model, root, job, allow_download):
    def update(**changes):
        with _lock:
            job.update(changes)
    try:
        _fetch(model, root, update, allow_download)
        update(state='ready', file='')
        return
    except PermissionError as exc:
        error = '目录或文件不可写，请检查缓存目录权限及文件占用，或设置 BANDORIBOT_VECTOR_CACHE'
        logging.getLogger(__name__).warning('Embedding cache permission denied: %s', exc.filename)
    except httpx.HTTPStatusError as exc:
        error = f'下载失败，HTTP {exc.response.status_code}'
    except httpx.HTTPError as exc:
        error = f'网络连接失败（{type(exc).__name__}），请检查 Hugging Face 访问及代理'
    except ValueError:
        error = '文件大小或 SHA-256 校验失败，请重试'
    except Exception as exc:
        error = f'下载失败（{type(exc).__name__}），请检查磁盘空间和缓存目录'
    logging.getLogger(__name__).warning('Embedding %s %s: %s', model, job['file'], error)
    update(state='error', error=error, failed_at=time.monotonic())


def status(model, start=False, automatic=False):
    root = folder(model)
    with _lock:
        job = _jobs.get(root)
        try:
            present = all((root / name).is_file() for name, _, _ in FILES[model])
        except OSError:
            present = False
        if job and job['state'] == 'ready' and not present:
            job = None
        if job is None:
            job = dict(state='idle', downloaded=0, total=sum(f[1] for f in FILES[model]),
                       file='', error='', model=model)
            _jobs[root] = job
        retry = job['state'] == 'error' and (not automatic or time.monotonic()-job['failed_at'] >= 300)
        if (start and (retry or job['state'] == 'idle')) or (present and job['state']=='idle'):
            job.update(state='checking', downloaded=0, error='')
            worker = threading.Thread(target=_run, args=(model, root, job, start), daemon=True,
                                      name='embedding-'+model)
            job['worker'] = worker
            worker.start()
        return {k:v for k,v in job.items() if k not in ('failed_at', 'worker')}


def paths(model):
    result = status(model, start=True, automatic=True)
    # Allow the first inference after restart to use a verified local cache.
    # Never wait for a network transfer on the reply path.
    if result['state'] == 'checking' and all((folder(model)/f[0]).is_file() for f in FILES[model]):
        with _lock:
            worker = _jobs[folder(model)]['worker']
        worker.join(timeout=2)
        result = status(model)
    if result['state'] != 'ready':
        raise ModelPending(result['error'] or '模型正在下载或校验')
    return tuple(str(folder(model) / name) for name, _, _ in FILES[model])


class ModelPending(RuntimeError):
    pass
