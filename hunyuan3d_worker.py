"""Optional localhost worker for Hunyuan3D text-to-STL generation.

Run this file with the separate Python environment described in
HUNYUAN3D_SETUP.md. Heavy Hunyuan imports are delayed until a request arrives.
"""
import gc
import importlib
import os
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
_shape_pipeline = None
_background_remover = None

app = FastAPI(title="Local Hunyuan3D Worker")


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
    return {
        "status": "ready",
        "model": MODEL_PATH,
        "subfolder": MODEL_SUBFOLDER,
        "device": DEVICE,
        "text_device": TEXT_DEVICE,
    }


@app.post("/release")
def release_models():
    global _shape_pipeline
    with _GENERATION_LOCK:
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
    return {"released": released}


@app.post("/generate")
def generate(request: GenerateRequest):
    with _GENERATION_LOCK:
        try:
            stl, dimensions = _generate_stl(request.prompt, request.size_mm)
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

    uvicorn.run(
        app,
        host=os.environ.get("HUNYUAN3D_HOST", "127.0.0.1"),
        port=int(os.environ.get("HUNYUAN3D_PORT", "8082")),
    )