"""Optional localhost worker for Hunyuan3D text-to-STL generation.

Run this file with the separate Python environment described in
HUNYUAN3D_SETUP.md. Heavy Hunyuan imports are delayed until a request arrives.
"""
import gc
import importlib
import multiprocessing
import os
import sys
import threading

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

MODEL_PATH = os.environ.get("HUNYUAN3D_MODEL_PATH", "tencent/Hunyuan3D-2mini")
MODEL_SUBFOLDER = os.environ.get(
    "HUNYUAN3D_MODEL_SUBFOLDER", "hunyuan3d-dit-v2-mini-turbo")
DEVICE = os.environ.get("HUNYUAN3D_DEVICE", "cuda")
TEXT_DEVICE = os.environ.get("HUNYUAN3D_TEXT_DEVICE", "cuda")
INFERENCE_STEPS = int(os.environ.get("HUNYUAN3D_STEPS", "5"))
OCTREE_RESOLUTION = int(os.environ.get("HUNYUAN3D_OCTREE_RESOLUTION", "128"))
_GENERATION_LOCK = threading.Lock()
# Set HUNYUAN3D_ISOLATE=0 to run in this process instead of a separate one.
ISOLATE = os.environ.get("HUNYUAN3D_ISOLATE", "1") != "0"
GENERATION_TIMEOUT = int(os.environ.get("HUNYUAN3D_TIMEOUT_SECONDS", "1500"))
_shape_pipeline = None
_background_remover = None

app = FastAPI(title="Local Hunyuan3D Worker")

# import name -> pip name. Checked without importing, so it is quick and uses no GPU.
REQUIRED = {
    "torch": "torch", "transformers": "transformers==4.48.3", "diffusers": "diffusers==0.32.2",
    "sentencepiece": "sentencepiece", "google.protobuf": "protobuf", "accelerate": "accelerate",
    "safetensors": "safetensors", "trimesh": "trimesh", "rembg": "rembg", "onnxruntime": "onnxruntime",
    "hy3dgen": "D:\\Hunyuan3D-2 (pip install the local folder)",
}


def missing_packages() -> list[str]:
    import importlib.util
    missing = []
    for module, pip_name in REQUIRED.items():
        try:
            found = importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            missing.append(pip_name)
    return missing


def _missing_message(missing: list[str]) -> str:
    pip = [m for m in missing if not m.startswith("D:") and m != "torch"]
    steps = []
    if "torch" in missing:
        steps.append("install PyTorch first with the cu128 command in HUNYUAN3D_SETUP.md")
    if pip:
        steps.append(f'"{sys.executable}" -m pip install ' + " ".join(pip))
    if any(m.startswith("D:") for m in missing):
        steps.append(f'"{sys.executable}" -m pip install D:\\Hunyuan3D-2')
    return ("The Hunyuan environment is missing packages. Run: " + "  then  ".join(steps))


class GenerateRequest(BaseModel):
    prompt: str = Field(min_length=8, max_length=500)
    size_mm: float = Field(default=100.0, gt=0, le=500)


def _load_shape_pipeline(torch):
    global _shape_pipeline
    if _shape_pipeline is None:
        if DEVICE.startswith("cuda"):
            if not torch.cuda.is_available():
                raise RuntimeError("CUDA isn't available in the Hunyuan worker environment.")
            free_bytes, _ = torch.cuda.mem_get_info(DEVICE)
            if free_bytes < 6.5 * 1024**3:
                raise RuntimeError(
                    "Hunyuan3D needs at least 6.5 GiB free VRAM. Close other GPU-heavy apps and try again."
                )
        shape_module = importlib.import_module("hy3dgen.shapegen")
        _shape_pipeline = shape_module.Hunyuan3DDiTFlowMatchingPipeline.from_pretrained(
            MODEL_PATH,
            subfolder=MODEL_SUBFOLDER,
            use_safetensors=True,
            device=DEVICE,
        )
    return _shape_pipeline


def _make_reference_image(prompt: str, torch):
    if TEXT_DEVICE.startswith("cuda"):
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA isn't available for the Hunyuan text-to-image stage.")
        free_bytes, _ = torch.cuda.mem_get_info(TEXT_DEVICE)
        if free_bytes < 7.5 * 1024**3:
            raise RuntimeError(
                "Hunyuan text-to-image needs about 7.5 GiB free VRAM. Close GPU-heavy apps and try again."
            )
    image_module = importlib.import_module("hy3dgen.text2image")
    pipeline = image_module.HunyuanDiTPipeline(device=TEXT_DEVICE)
    try:
        return pipeline(prompt)
    finally:
        del pipeline
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.synchronize()
            torch.cuda.empty_cache()


def _generate_stl(prompt: str, size_mm: float) -> tuple[bytes, tuple[float, float, float]]:
    global _background_remover
    torch = importlib.import_module("torch")
    if DEVICE.startswith("cuda") and not torch.cuda.is_available():
        raise RuntimeError("CUDA isn't available in the Hunyuan worker environment.")

    image = _make_reference_image(prompt, torch)
    if _background_remover is None:
        rembg_module = importlib.import_module("hy3dgen.rembg")
        _background_remover = rembg_module.BackgroundRemover()
    image = _background_remover(image.convert("RGB"))

    pipeline = _load_shape_pipeline(torch)
    outputs = pipeline(
        image=image,
        num_inference_steps=INFERENCE_STEPS,
        guidance_scale=5.0,
        octree_resolution=OCTREE_RESOLUTION,
        output_type="mesh",
    )
    pipelines_module = importlib.import_module("hy3dgen.shapegen.pipelines")
    mesh = pipelines_module.export_to_trimesh(outputs)[0]
    largest_extent = float(max(mesh.extents))
    if largest_extent <= 0:
        raise RuntimeError("Hunyuan returned an empty mesh.")

    mesh.apply_scale(size_mm / largest_extent)
    bounds = mesh.bounds
    center_x = (bounds[0][0] + bounds[1][0]) / 2
    center_z = (bounds[0][2] + bounds[1][2]) / 2
    mesh.apply_translation((-center_x, -bounds[0][1], -center_z))
    dimensions = tuple(float(round(value, 3)) for value in mesh.extents)
    stl = mesh.export(file_type="stl")
    if not isinstance(stl, bytes):
        raise RuntimeError("Hunyuan did not export a binary STL.")
    if DEVICE.startswith("cuda"):
        torch.cuda.empty_cache()
    return stl, dimensions


@app.get("/health")
def health():
    missing = missing_packages()
    return {
        "status": "missing_packages" if missing else "ready",
        "missing": missing,
        "model": MODEL_PATH,
        "subfolder": MODEL_SUBFOLDER,
        "device": DEVICE,
        "text_device": TEXT_DEVICE,
        "python": sys.executable,
        "isolated": ISOLATE,
    }


def _release_locked() -> bool:
    """Drop the shape model and free GPU memory. Call while holding the lock."""
    global _shape_pipeline
    released = _shape_pipeline is not None
    _shape_pipeline = None
    gc.collect()
    try:
        torch = importlib.import_module("torch")
        if torch.cuda.is_available():
            torch.cuda.synchronize()
            torch.cuda.empty_cache()
    except Exception:
        pass
    return released


@app.post("/release")
def release_models():
    with _GENERATION_LOCK:
        return {"released": _release_locked()}


def _child(conn, prompt: str, size_mm: float) -> None:
    """Runs in its own process, so every byte of GPU memory returns when it exits."""
    try:
        stl, dimensions = _generate_stl(prompt, size_mm)
        conn.send(("ok", stl, dimensions))
    except BaseException as exc:
        text = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, ImportError):
            text += f" [Python used: {sys.executable}]"
        conn.send(("error", text))
    finally:
        conn.close()


def _generate_isolated(prompt: str, size_mm: float):
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=_child, args=(sender, prompt, size_mm), daemon=True)
    process.start()
    sender.close()
    message = None
    try:
        if receiver.poll(GENERATION_TIMEOUT):
            try:
                message = receiver.recv()
            except EOFError:
                message = None
        else:
            raise RuntimeError(f"Generation took longer than {GENERATION_TIMEOUT} seconds and was stopped.")
    finally:
        receiver.close()
        if message is not None:
            process.join(30)          # finished normally; let it exit and free the GPU
        if process.is_alive():        # timed out or stuck: stop it now
            process.kill()
            process.join(10)
    if message is None:
        raise RuntimeError("The generation process stopped unexpectedly. "
                           "Check this window for an out-of-memory error.")
    if message[0] != "ok":
        raise RuntimeError(message[1])
    return message[1], message[2]


def _generate_in_process(prompt: str, size_mm: float):
    try:
        return _generate_stl(prompt, size_mm)
    except ImportError as exc:
        raise RuntimeError(f"{exc} [Python used: {sys.executable}]") from exc
    finally:
        _release_locked()


@app.post("/generate")
def generate(request: GenerateRequest):
    missing = missing_packages()
    if missing:
        raise HTTPException(503, _missing_message(missing))
    with _GENERATION_LOCK:
        try:
            run = _generate_isolated if ISOLATE else _generate_in_process
            stl, dimensions = run(request.prompt, request.size_mm)
        except Exception as exc:
            raise HTTPException(503, f"Local Hunyuan generation failed: {exc}") from exc

    return Response(
        content=stl,
        media_type="model/stl",
        headers={
            "Content-Disposition": 'attachment; filename="hunyuan3d.stl"',
            "X-Model-Dimensions-Mm": ",".join(f"{value:.3f}" for value in dimensions),
        },
    )


if __name__ == "__main__":
    import uvicorn

    _missing = missing_packages()
    if _missing:
        print("WARNING:", _missing_message(_missing))

    uvicorn.run(
        app,
        host=os.environ.get("HUNYUAN3D_HOST", "127.0.0.1"),
        port=int(os.environ.get("HUNYUAN3D_PORT", "8082")),
    )