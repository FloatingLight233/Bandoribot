"""Standalone FastAPI inference endpoint for Irodori-TTS.

Run from repository root with: python api/api.py
"""
from __future__ import annotations

import gc
import os
import sys
import time
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from uuid import uuid4
from threading import Lock
from typing import Literal

HERE = Path(__file__).resolve().parent
ROOT = Path(os.getenv("IRODORI_ROOT", HERE.parent / "Irodori-TTS-main")).resolve()
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE.parents[1] / 'data/irodori_tts/codec-deps'))
os.environ.setdefault("HF_HUB_OFFLINE", "1")

import torch
import uvicorn
from accelerate import init_empty_weights
from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from irodori_tts.checkpoint import load_checkpoint, load_tokenizer, read_v5_model_config
from irodori_tts.codec import DACVAECodec
from irodori_tts.devices import move_module, resolve_runtime_device
from irodori_tts.inference_runtime import InferenceRuntime, RuntimeKey, SamplingRequest, save_wav
from irodori_tts.model import TextToLatentRFDiT


class GraphModel(TextToLatentRFDiT):
    """CUDA Graph wrapper; its mutable capture state is per loaded model."""
    captures = None
    replays = 0

    def _timestep_condition(self, t, delta_t, dtype):
        if self.captures is None or delta_t is not None or self.delta_cond_module is not None:
            return super()._timestep_condition(t, delta_t, dtype)
        half = self.cfg.timestep_embed_dim // 2
        base = torch.full((), 10000.0, device=t.device, dtype=torch.float32)
        freq = 1000.0 * torch.exp(-base.log() * torch.arange(half, device=t.device) / half)
        emb = torch.cat([(t[:, None].float() * freq[None, :]).cos(),
                         (t[:, None].float() * freq[None, :]).sin()], dim=-1).to(t.dtype)
        return self.cond_module(emb.to(dtype))[:, None, :]

    def velocity(self, x_t, t, conditions, latent_mask, delta_t=None, context_kv=None):
        forward = super().velocity
        if self.captures is None or delta_t is not None or self.training:
            return forward(x_t, t, conditions, latent_mask, delta_t, context_kv)
        key = (id(conditions), id(latent_mask), id(context_kv), x_t.shape, t.shape)
        state = self.captures.setdefault(key, {"inputs": (conditions, latent_mask, context_kv), "count": 0})
        if "graph" not in state:
            current, stream = torch.cuda.current_stream(x_t.device), self.capture_stream
            stream.wait_stream(current)
            with torch.cuda.stream(stream):
                if state["count"] < 2:
                    state["count"] += 1
                    out = forward(x_t, t, conditions, latent_mask, context_kv=context_kv)
                    current.wait_stream(stream); out.record_stream(current)
                    return out
                x, tau = x_t.clone(), t.clone()
                graph = torch.cuda.CUDAGraph()
                with torch.cuda.graph(graph, stream=stream):
                    out = forward(x, tau, conditions, latent_mask, context_kv=context_kv)
                state.update(graph=graph, x=x, tau=tau, out=out)
            current.wait_stream(stream)
        state["x"].copy_(x_t); state["tau"].copy_(t); state["graph"].replay()
        self.replays += 1
        return state["out"].clone()


def load_runtime(config):
    device = resolve_runtime_device(config.device)
    if device.type == "cuda" and not torch.cuda.is_available():
        raise ValueError("CUDA requested but unavailable")
    model_dtype = torch.bfloat16 if config.model_precision == "bf16" else torch.float32
    codec_dtype = torch.bfloat16 if config.codec_precision == "bf16" else torch.float32
    checkpoint = Path(config.checkpoint).expanduser().resolve()
    codec_path = Path(config.codec_path).expanduser().resolve()
    if not checkpoint.is_file():
        raise FileNotFoundError(f"Checkpoint does not exist: {checkpoint}")
    if not codec_path.exists():
        raise FileNotFoundError(f"Codec weights/repository do not exist: {codec_path}")
    ckpt = load_checkpoint(str(checkpoint))
    if config.fast_load:
        target = str(device)
        for name, tensor in ckpt.state.items():
            dtype = model_dtype if tensor.is_floating_point() else tensor.dtype
            ckpt.state[name] = tensor.to(device=target, dtype=dtype)
        del tensor
    with init_empty_weights(include_buffers=False) if config.fast_load else nullcontext():
        model = GraphModel(read_v5_model_config(ckpt.model_config),
                           pretrained_backbone_config=ckpt.text_encoder_config,
                           load_pretrained_backbone_weights=False)
    model.load_state_dict(ckpt.state, assign=True)
    train_cfg = ckpt.train_config
    del ckpt
    move_module(model, device=device, dtype=model_dtype)
    model.eval(); gc.collect()
    tokenizer = load_tokenizer(str(checkpoint), model.cfg)
    codec = DACVAECodec.load(repo_id=str(codec_path), device=str(device), dtype=codec_dtype,
                            deterministic_encode=True, deterministic_decode=True)
    if model.cfg.latent_dim != codec.latent_dim:
        raise ValueError("Checkpoint and codec latent dimensions differ")
    key = RuntimeKey(checkpoint=str(checkpoint), model_device=str(device), codec_repo=str(codec_path),
                     model_precision=config.model_precision, codec_device=str(device),
                     codec_precision=config.codec_precision)
    runtime = InferenceRuntime(key=key, model_cfg=model.cfg, train_cfg=train_cfg,
                               model=model, tokenizer=tokenizer, codec=codec)
    return runtime, model


class LoadConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    checkpoint: str = os.getenv("IRODORI_CHECKPOINT", str(ROOT / "models/Irodori-TTS-v5-Small/model.safetensors"))
    codec_path: str = os.getenv("IRODORI_CODEC", str(ROOT / "models/Semantic-DACVAE-Japanese-32dim/weights.pth"))
    device: Literal["cuda", "cpu"] = os.getenv("IRODORI_DEVICE", "cuda")
    model_precision: Literal["bf16", "fp32"] = "bf16"
    codec_precision: Literal["bf16", "fp32"] = "fp32"
    fast_load: bool = True


class Speech(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=1000)
    checkpoint: str | None = None
    codec_path: str | None = None
    device: Literal["cuda", "cpu"] | None = None
    model_precision: Literal["bf16", "fp32"] | None = None
    codec_precision: Literal["bf16", "fp32"] | None = None
    fast_load: bool | None = None
    cuda_graph: bool = False
    lora_path: str | None = None
    use_lora: bool = True
    voice_caption: str | None = Field(None, max_length=500)
    reference_wav: str | None = None
    style_caption: str | None = Field(None, max_length=500)
    seed: int = Field(42, ge=0, le=2**31 - 1)
    num_steps: int = Field(24, ge=1, le=100)
    seconds: float | None = Field(None, gt=0, le=60)


@asynccontextmanager
async def lifespan(app):
    app.state.lock = Lock()
    app.state.config = LoadConfig()
    app.state.runtime = app.state.model = None
    yield
    if app.state.runtime is not None:
        app.state.runtime.unload()

app = FastAPI(title="Irodori TTS API", version="1.0", lifespan=lifespan)


def ensure_loaded(config):
    if config.device == "cuda" and not torch.cuda.is_available():
        raise HTTPException(400, "CUDA is unavailable; select device='cpu'")
    current = app.state.config
    if (app.state.runtime is None or config != current):
        if app.state.runtime is not None:
            app.state.runtime.unload()
            app.state.runtime = app.state.model = None
        try:
            app.state.runtime, app.state.model = load_runtime(config)
            app.state.config = config
        except (ValueError, FileNotFoundError, OSError) as exc:
            app.state.runtime = app.state.model = None
            raise HTTPException(400, str(exc)) from exc

@app.get("/health")
def health():
    c = app.state.config
    return {"instance": os.getenv("IRODORI_INSTANCE"), "status": "ok", "loaded": app.state.runtime is not None,
            "device": c.device, "checkpoint": c.checkpoint,
            "fast_load": c.fast_load, "cuda_graph_default": False}

@app.post("/load")
def load(config: LoadConfig):
    with app.state.lock:
        ensure_loaded(config)
        return health()

@app.post("/unload")
def unload():
    with app.state.lock:
        if app.state.runtime is not None:
            app.state.runtime.unload()
        app.state.runtime = app.state.model = None
        return health()

@app.post("/tts", response_class=Response)
@app.post("/v1/audio/speech", response_class=Response)
def speech(body: Speech):
    with app.state.lock:
        old = app.state.config
        values = old.model_dump()
        for field in ("checkpoint", "codec_path", "device", "model_precision", "codec_precision", "fast_load"):
            value = getattr(body, field)
            if value is not None:
                values[field] = value
        try:
            config = LoadConfig(**values)
            ensure_loaded(config)
            model = app.state.model
            use_graph = body.cuda_graph and config.device == "cuda" and body.num_steps >= 8
            if use_graph:
                model.replays = 0; model.capture_stream = torch.cuda.Stream(); model.captures = {}
            req = SamplingRequest(text=body.text, voice_caption=body.voice_caption,
                                  style_caption=body.style_caption, seed=body.seed,
                                  num_steps=body.num_steps, seconds=body.seconds,
                                  ref_wav=body.reference_wav,
                                  lora_adapter=body.lora_path if body.use_lora else None)
            start = time.perf_counter()
            result = app.state.runtime.synthesize(req)
            if config.device == "cuda": torch.cuda.synchronize()
            elapsed = time.perf_counter() - start
            replays = model.replays
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(422, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(503, f"Inference failed: {exc}") from exc
        finally:
            if app.state.model is not None:
                app.state.model.captures = None
                app.state.model.capture_stream = None
    runtime_dir = Path(os.getenv("IRODORI_TEMP", HERE / ".runtime"))
    runtime_dir.mkdir(parents=True, exist_ok=True)
    path = runtime_dir / f"audio-{uuid4().hex}.wav"
    try:
        save_wav(path, result.audio, result.sample_rate)
        payload = path.read_bytes()
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    return Response(payload, media_type="audio/wav", headers={
        "X-Graph-Replays": str(replays), "X-Synthesis-Seconds": f"{elapsed:.4f}",
        "X-Sample-Rate": str(result.sample_rate), "X-Seed": str(result.used_seed)})

if __name__ == "__main__":
    uvicorn.run(app, host=os.getenv("IRODORI_HOST", "0.0.0.0"),
                port=int(os.getenv("IRODORI_PORT", "8765")), workers=1)

