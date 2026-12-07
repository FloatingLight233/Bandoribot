"""Bundled GPT-SoVITS API wrapper for the gptsovits_voice plugin.

This file is executed by the GSV installation's own Python runtime, with the
GSV root as the working directory.  It imports the installed ``api_v2`` module
and adds a per-request model-switching ``/xcbot/tts`` route in memory.  It does
not modify the GSV source tree; the config it writes is the plugin-owned copy
passed with ``-c``.
"""

import asyncio
from contextlib import ExitStack
from copy import deepcopy
import logging
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory


LOGGER = logging.getLogger("uvicorn.error")
MODEL_ROUTES = {"/set_gpt_weights", "/set_sovits_weights"}
PIPELINE_ROUTES = MODEL_ROUTES | {"/tts", "/xcbot/tts", "/set_refer_audio"}


class ModelSelection:
    def __init__(self, pipeline, root):
        self.pipeline = pipeline
        self.root = root.resolve()
        self.active_pair = self.configured_pair()
        self.empty_prompt_cache = deepcopy(pipeline.prompt_cache)

    def configured_pair(self):
        configs = self.pipeline.configs
        return tuple((self.root / name).resolve()
                     for name in (configs.t2s_weights_path, configs.vits_weights_path))

    def resolve_weight(self, name, suffix, directory):
        path = (self.root / name.strip()).resolve(strict=True)
        relative = path.relative_to(self.root)
        parent = relative.parts[0].casefold() if relative.parts else ""
        expected = directory.casefold()
        in_weights = len(relative.parts) >= 2 and (parent == expected or parent.startswith(expected + "_"))
        in_pretrained = path.is_relative_to(self.root / "GPT_SoVITS" / "pretrained_models")
        if path.suffix.lower() != suffix or not path.is_file() or not (in_weights or in_pretrained):
            raise ValueError("Unsupported model file location or extension")
        return path

    def clear_prompt_cache(self):
        self.pipeline.prompt_cache = deepcopy(self.empty_prompt_cache)

    def _load_pair(self, pair):
        gpt, sovits = pair
        # SoVITS sets the version used when GPT prepares its semantic embeddings.
        self.pipeline.init_vits_weights(str(sovits))
        self.pipeline.init_t2s_weights(str(gpt))

    def switch(self, pair):
        if pair == self.active_pair:
            return
        previous = self.active_pair
        configs = self.pipeline.configs
        config_path = configs.configs_path
        destination = (self.root / config_path).resolve()
        # Each upstream loader saves its own config. Publish the YAML only after both succeed.
        with TemporaryDirectory(prefix="xcbot-weights-", dir=destination.parent) as temp_dir:
            staged = Path(temp_dir) / destination.name
            configs.configs_path = str(staged)
            self.active_pair = None
            try:
                self._load_pair(pair)
                self.clear_prompt_cache()
                staged.replace(destination)
                self.active_pair = pair
            except Exception:
                if previous is not None:
                    try:
                        self._load_pair(previous)
                        self.clear_prompt_cache()
                        self.active_pair = previous
                    except Exception:
                        LOGGER.exception("Could not restore previous GPT-SoVITS weights")
                raise
            finally:
                configs.configs_path = config_path


def install_model_api(api, root):
    from fastapi.responses import JSONResponse

    selection = ModelSelection(api.tts_pipeline, root)
    lock = asyncio.Lock()

    def error(status, code, message):
        return JSONResponse({"message": message}, status_code=status,
                            headers={"X-XcBot-Model-Error": code})

    class PipelineLock:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            path = scope.get("path", "").rstrip("/")
            if scope["type"] != "http" or path not in PIPELINE_ROUTES:
                await self.app(scope, receive, send)
                return
            async with lock:
                if selection.active_pair is None and path != "/xcbot/tts":
                    response = error(503, "unavailable", "Load a valid weight pair or restart the API")
                    await response(scope, receive, send)
                    return
                if path in MODEL_ROUTES and scope["method"] == "GET":
                    async def track_weights(event):
                        if event["type"] == "http.response.start":
                            pair = selection.configured_pair()
                            if event["status"] == 200:
                                selection.active_pair = pair
                                selection.clear_prompt_cache()
                            elif pair != selection.active_pair:
                                selection.active_pair = None
                        await send(event)

                    await self.app(scope, receive, track_weights)
                else:
                    # ASGI returns after the response body, including the end of a native stream.
                    await self.app(scope, receive, send)

    class ModelRequest(api.TTS_Request):
        gpt_weights_path: str
        sovits_weights_path: str

    @api.APP.post("/xcbot/tts")
    async def tts_with_models(request: ModelRequest):
        if request.streaming_mode != 0:
            return error(400, "invalid-request", "Model selection requires non-streaming synthesis")
        try:
            pair = (selection.resolve_weight(request.gpt_weights_path, ".ckpt", "GPT_weights"),
                    selection.resolve_weight(request.sovits_weights_path, ".pth", "SoVITS_weights"))
        except (OSError, ValueError, RuntimeError):
            return error(400, "invalid-path", "Model paths must point to installed .ckpt and .pth files")
        try:
            selection.switch(pair)
        except Exception:
            LOGGER.exception("Could not load selected GPT-SoVITS weights")
            if selection.active_pair is None:
                return error(503, "unavailable", "Could not load or restore model weights")
            return error(500, "load-failed", "Could not load selected model weights")
        return await api.tts_handle(request.model_dump(exclude={"gpt_weights_path", "sovits_weights_path"}))

    api.APP.add_middleware(PipelineLock)


def main():
    # Run from the GPT-SoVITS installation directory so model paths resolve there.
    sys.path.insert(0, str(Path.cwd()))
    import api_v2
    import uvicorn

    install_model_api(api_v2, Path.cwd())
    # A wildcard socket already includes loopback; binding both conflicts.
    addresses = (api_v2.host,) if api_v2.host == "0.0.0.0" else tuple(dict.fromkeys(("127.0.0.1", api_v2.host)))
    with ExitStack() as stack:
        listeners = []
        for address in addresses:
            listener = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
            listener.bind((address, api_v2.port))
            listeners.append(listener)
        server = uvicorn.Server(uvicorn.Config(api_v2.APP))
        server.run(sockets=listeners)


if __name__ == "__main__":
    main()
