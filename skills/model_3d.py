"""Generate bounded parametric STL models for local printing."""
import json
import math
import os
import re
import shutil
import struct
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

NAME = "3D models"
EXAMPLES = [
    "create a 3D cube with 20 mm sides",
    "create a 3D sphere with 30 mm diameter",
    "create a 3D cylinder with 20 mm diameter and 40 mm height",
    "create a simple wheel with a center hole and four bolt holes",
    "create a 3D hammer",
    "create a detailed 3D model of a dragon",
    "download the latest 3D model",
    "open the latest model in Bambu Studio",
]

BASE = Path(__file__).resolve().parent.parent
MODELS_DIR = BASE / "generated_models"
CURRENT_FILE = MODELS_DIR / "current.json"
_LOCK = threading.Lock()
_PENDING_SHAPE = None
_PENDING_UNTIL = None
_CREATE_REQUEST = re.compile(r"\b(?:create|make|generate|build)\b", re.I)
_MODEL_REQUEST = re.compile(r"\b(?:create|make|generate|build)\b.*\b(?:3d|3-d|three[- ]dimensional)\b", re.I)
_MILLIMETER = r"(?:mm|millimeters?|millimetres?)"
_MM_VALUE = re.compile(rf"(\d+(?:\.\d+)?)\s*{_MILLIMETER}\b", re.I)
_SUPPORTED = ("cube", "box", "sphere", "cylinder", "cone", "pyramid", "wheel", "hammer")
_SAVED_SHAPES = _SUPPORTED + ("hunyuan",)
_COMPLEX_REQUEST = re.compile(
    r"\b(?:complex|detailed|realistic|intricate|ornate|sculpted|organic|high[- ]detail)\b",
    re.I,
)

Point = tuple[float, float, float]
Triangle = tuple[Point, Point, Point]

_UNIT_BOX = [
    (-0.5, -0.5, -0.5), (0.5, -0.5, -0.5),
    (0.5, 0.5, -0.5), (-0.5, 0.5, -0.5),
    (-0.5, -0.5, 0.5), (0.5, -0.5, 0.5),
    (0.5, 0.5, 0.5), (-0.5, 0.5, 0.5),
]
_BOX_FACES = [
    (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
    (0, 1, 5), (0, 5, 4), (3, 7, 6), (3, 6, 2),
    (0, 4, 7), (0, 7, 3), (1, 2, 6), (1, 6, 5),
]


def _dimension_label(value: float) -> str:
    return str(int(value)) if value.is_integer() else f"{value:g}"


def _validate_dimensions(dimensions: tuple[float, ...]) -> None:
    if any(not math.isfinite(value) or not 0.1 <= value <= 1000 for value in dimensions):
        raise ValueError("Model dimensions must be between 0.1 mm and 1000 mm.")


def _box_triangles(dimensions: tuple[float, float, float], center: Point = (0, 0, 0)) -> list[Triangle]:
    vertices = [
        (center[0] + x * dimensions[0], center[1] + y * dimensions[1], center[2] + z * dimensions[2])
        for x, y, z in _UNIT_BOX
    ]
    return [tuple(vertices[index] for index in face) for face in _BOX_FACES]


def _sphere_triangles(diameter: float, segments: int = 32, rings: int = 16) -> list[Triangle]:
    radius = diameter / 2
    ring_points = []
    for ring in range(1, rings):
        latitude = -math.pi / 2 + math.pi * ring / rings
        ring_points.append([
            (radius * math.cos(latitude) * math.cos(2 * math.pi * segment / segments),
             radius * math.sin(latitude),
             radius * math.cos(latitude) * math.sin(2 * math.pi * segment / segments))
            for segment in range(segments)
        ])

    south = (0.0, -radius, 0.0)
    north = (0.0, radius, 0.0)
    triangles = []
    for segment in range(segments):
        next_segment = (segment + 1) % segments
        triangles.append((south, ring_points[0][segment], ring_points[0][next_segment]))
        triangles.append((ring_points[-1][segment], north, ring_points[-1][next_segment]))
    for ring in range(len(ring_points) - 1):
        lower, upper = ring_points[ring], ring_points[ring + 1]
        for segment in range(segments):
            next_segment = (segment + 1) % segments
            triangles.append((lower[segment], upper[segment], upper[next_segment]))
            triangles.append((lower[segment], upper[next_segment], lower[next_segment]))
    return triangles


def _round_mesh(diameter: float, height: float, cone: bool = False, segments: int = 32) -> list[Triangle]:
    radius = diameter / 2
    bottom_y, top_y = -height / 2, height / 2
    bottom = [(radius * math.cos(2 * math.pi * i / segments), bottom_y,
               radius * math.sin(2 * math.pi * i / segments)) for i in range(segments)]
    center_bottom = (0.0, bottom_y, 0.0)
    triangles = []
    if cone:
        tip = (0.0, top_y, 0.0)
        for i in range(segments):
            nxt = (i + 1) % segments
            triangles.append((bottom[i], tip, bottom[nxt]))
            triangles.append((center_bottom, bottom[i], bottom[nxt]))
        return triangles

    top = [(x, top_y, z) for x, _, z in bottom]
    center_top = (0.0, top_y, 0.0)
    for i in range(segments):
        nxt = (i + 1) % segments
        triangles.append((bottom[i], top[i], top[nxt]))
        triangles.append((bottom[i], top[nxt], bottom[nxt]))
        triangles.append((center_bottom, bottom[i], bottom[nxt]))
        triangles.append((center_top, top[nxt], top[i]))
    return triangles


def _voxel_surface(occupied: set[tuple[int, int, int]], origin: Point,
                   steps: tuple[float, float, float]) -> list[Triangle]:
    triangles = []
    for x, y, z in occupied:
        x0, x1 = origin[0] + x * steps[0], origin[0] + (x + 1) * steps[0]
        y0, y1 = origin[1] + y * steps[1], origin[1] + (y + 1) * steps[1]
        z0, z1 = origin[2] + z * steps[2], origin[2] + (z + 1) * steps[2]
        sides = (
            ((-1, 0, 0), ((x0, y0, z0), (x0, y0, z1), (x0, y1, z1), (x0, y1, z0))),
            ((1, 0, 0), ((x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1))),
            ((0, -1, 0), ((x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1))),
            ((0, 1, 0), ((x0, y1, z0), (x0, y1, z1), (x1, y1, z1), (x1, y1, z0))),
            ((0, 0, -1), ((x0, y0, z0), (x0, y1, z0), (x1, y1, z0), (x1, y0, z0))),
            ((0, 0, 1), ((x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1))),
        )
        for direction, quad in sides:
            neighbor = (x + direction[0], y + direction[1], z + direction[2])
            if neighbor in occupied:
                continue
            triangles.append((quad[0], quad[1], quad[2]))
            triangles.append((quad[0], quad[2], quad[3]))
    return triangles


def _wheel_triangles(diameter: float, width: float, center_bore: float,
                     hole_count: int, hole_diameter: float,
                     bolt_circle_diameter: float, resolution: float = 1.0) -> list[Triangle]:
    radius = diameter / 2
    bore_radius = center_bore / 2
    hole_radius = hole_diameter / 2
    bolt_radius = bolt_circle_diameter / 2
    cells_xy = max(1, math.ceil(diameter / resolution))
    cells_z = max(1, math.ceil(width / resolution))
    step_xy = diameter / cells_xy
    step_z = width / cells_z
    origin = (-radius, -radius, -width / 2)
    hole_centers = [
        (bolt_radius * math.cos(2 * math.pi * index / hole_count),
         bolt_radius * math.sin(2 * math.pi * index / hole_count))
        for index in range(hole_count)
    ]
    occupied = set()
    for x_index in range(cells_xy):
        x = origin[0] + (x_index + 0.5) * step_xy
        for y_index in range(cells_xy):
            y = origin[1] + (y_index + 0.5) * step_xy
            radial_squared = x * x + y * y
            if radial_squared >= radius * radius or radial_squared <= bore_radius * bore_radius:
                continue
            if any((x - hole_x) ** 2 + (y - hole_y) ** 2 <= hole_radius * hole_radius
                   for hole_x, hole_y in hole_centers):
                continue
            for z_index in range(cells_z):
                occupied.add((x_index, y_index, z_index))
    return _voxel_surface(occupied, origin, (step_xy, step_xy, step_z))


def _hammer_triangles(step: int = 2) -> list[Triangle]:
    origin = (-62, -164, -12)
    dimensions = (74, 89, 12)
    boxes = [
        (-54, 54, -14, 14, -12, 12),
        (-62, -54, -10, 10, -10, 10),
        (-8, 8, -164, -14, -8, 8),
        (-10, 10, -164, -148, -10, 10),
        (54, 86, -10, -4, -8, 8),
        (54, 86, 4, 10, -8, 8),
    ]
    occupied = set()
    for xmin, xmax, ymin, ymax, zmin, zmax in boxes:
        starts = ((xmin - origin[0]) // step, (ymin - origin[1]) // step, (zmin - origin[2]) // step)
        ends = ((xmax - origin[0]) // step, (ymax - origin[1]) // step, (zmax - origin[2]) // step)
        for x in range(starts[0], ends[0]):
            for y in range(starts[1], ends[1]):
                for z in range(starts[2], ends[2]):
                    occupied.add((x, y, z))

    return _voxel_surface(occupied, origin, (step, step, step))


def _binary_stl(name: str, triangles: list[Triangle]) -> bytes:
    header = f"Hubby {name} in millimeters".encode("ascii", errors="replace")[:80].ljust(80, b"\0")
    data = bytearray()
    for points in triangles:
        first = tuple(points[1][axis] - points[0][axis] for axis in range(3))
        second = tuple(points[2][axis] - points[0][axis] for axis in range(3))
        normal = (
            first[1] * second[2] - first[2] * second[1],
            first[2] * second[0] - first[0] * second[2],
            first[0] * second[1] - first[1] * second[0],
        )
        length = math.sqrt(sum(component * component for component in normal)) or 1
        normal = tuple(component / length for component in normal)
        data.extend(struct.pack("<12fH", *normal, *points[0], *points[1], *points[2], 0))
    return header + struct.pack("<I", len(triangles)) + data


def generate_model(shape: str, dimensions: tuple[float, ...]) -> dict:
    if shape not in _SUPPORTED:
        raise ValueError("That shape isn't supported yet.")
    if shape in ("cube", "sphere") and len(dimensions) == 1:
        dimensions = (dimensions[0],) * 3
    _validate_dimensions(dimensions)

    if shape == "cube":
        side = dimensions[0]
        triangles = _box_triangles((side, side, side))
        name = f"{_dimension_label(side)} mm cube"
    elif shape == "box":
        triangles = _box_triangles(dimensions)
        name = f"Box {_dimension_label(dimensions[0])} x {_dimension_label(dimensions[1])} x {_dimension_label(dimensions[2])} mm"
    elif shape == "sphere":
        diameter = dimensions[0]
        triangles = _sphere_triangles(diameter)
        name = f"{_dimension_label(diameter)} mm sphere"
    elif shape == "cylinder":
        diameter, height = dimensions
        triangles = _round_mesh(diameter, height)
        name = f"Cylinder {_dimension_label(diameter)} mm diameter x {_dimension_label(height)} mm high"
    elif shape == "cone":
        diameter, height = dimensions
        triangles = _round_mesh(diameter, height, cone=True)
        name = f"Cone {_dimension_label(diameter)} mm base x {_dimension_label(height)} mm high"
    elif shape == "pyramid":
        base, height = dimensions
        corners = [(-base / 2, -height / 2, -base / 2), (base / 2, -height / 2, -base / 2),
                   (base / 2, -height / 2, base / 2), (-base / 2, -height / 2, base / 2)]
        apex = (0.0, height / 2, 0.0)
        triangles = [(corners[0], corners[1], corners[2]), (corners[0], corners[2], corners[3])]
        triangles.extend((corners[i], apex, corners[(i + 1) % 4]) for i in range(4))
        name = f"Pyramid {_dimension_label(base)} mm base x {_dimension_label(height)} mm high"
    elif shape == "wheel":
        diameter, width, bore, hole_count, hole_diameter, bolt_circle = dimensions
        if not hole_count.is_integer() or not 3 <= hole_count <= 12:
            raise ValueError("A wheel needs between 3 and 12 bolt holes.")
        if bore >= diameter or bolt_circle <= bore + hole_diameter:
            raise ValueError("Wheel holes must fit inside the wheel without overlapping.")
        if bolt_circle + hole_diameter >= diameter:
            raise ValueError("The bolt holes must fit inside the wheel rim.")
        triangles = _wheel_triangles(diameter, width, bore, int(hole_count), hole_diameter, bolt_circle)
        name = (
            f"Wheel {_dimension_label(diameter)} mm OD x {_dimension_label(width)} mm wide, "
            f"{_dimension_label(bore)} mm bore, {int(hole_count)} x "
            f"{_dimension_label(hole_diameter)} mm bolt holes"
        )
    else:
        dimensions = (148.0, 178.0, 24.0)
        triangles = _hammer_triangles()
        name = "Simplified hammer"

    display_dimensions = dimensions
    if shape in ("cylinder", "cone", "pyramid"):
        display_dimensions = (dimensions[0], dimensions[1], dimensions[0])
    elif shape == "wheel":
        display_dimensions = (dimensions[0], dimensions[0], dimensions[1])
    model_id = f"{shape}-{uuid.uuid4().hex}"
    dimension_tag = "_".join(_dimension_label(value).replace(".", "_") for value in dimensions)
    filename = f"{shape}_{dimension_tag}_{model_id[-8:]}.stl"
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    (MODELS_DIR / filename).write_bytes(_binary_stl(name, triangles))
    model = {
        "id": model_id,
        "name": name,
        "shape": shape,
        "dimensions_mm": list(display_dimensions),
        "filename": filename,
        "created_at": datetime.now().isoformat(timespec="microseconds"),
    }
    with _LOCK:
        temporary = CURRENT_FILE.with_suffix(".tmp")
        temporary.write_text(json.dumps(model, indent=2), encoding="utf-8")
        temporary.replace(CURRENT_FILE)
    return model


def current_model() -> dict | None:
    try:
        model = json.loads(CURRENT_FILE.read_text(encoding="utf-8"))
        if model.get("shape") not in _SAVED_SHAPES or not re.fullmatch(r"[a-z]+_[\w.-]+\.stl", model.get("filename", "")):
            return None
        if not (MODELS_DIR / model["filename"]).is_file():
            return None
        return model
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _hunyuan_prompt(text: str) -> str:
    prompt = re.sub(
        r"^\s*(?:please\s+)?(?:create|make|generate|build)\s+(?:me\s+)?",
        "", text, flags=re.I,
    )
    prompt = re.sub(r"^\s*(?:a\s+)?(?:3d|3-d|three[- ]dimensional)\s+(?:model\s+)?(?:of\s+)?",
                    "", prompt, flags=re.I)
    return " ".join(prompt.split())[:400]


def _hunyuan_size(text: str) -> float:
    labeled = re.search(
        rf"\b(?:overall\s+)?(?:height|length|long|width|wide|diameter|size)\s*"
        rf"(?:of|is|at|=)?\s*(\d+(?:\.\d+)?)\s*{_MILLIMETER}\b",
        text, re.I,
    )
    match = labeled or _MM_VALUE.search(text)
    return min(500.0, max(10.0, float(match.group(1)))) if match else 100.0


def _ollama_json(path: str, payload: dict | None = None, timeout: int = 300) -> dict:
    url = f"http://127.0.0.1:11434{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = Request(url, data=data, headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _unload_ollama_models() -> list[str]:
    try:
        models = _ollama_json("/api/ps", timeout=5).get("models", [])
    except (URLError, TimeoutError, OSError, ValueError):
        return []

    names = [model.get("name") or model.get("model") for model in models]
    names = [name for name in names if name]
    unloaded = []
    for name in names:
        try:
            _ollama_json("/api/generate", {
                "model": name,
                "prompt": "",
                "stream": False,
                "keep_alive": 0,
            })
            unloaded.append(name)
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            raise RuntimeError(f"Couldn't unload Ollama model {name}: {exc}") from exc
    return unloaded


def _free_vram_mib() -> int | None:
    """Free GPU memory in MiB, or None if nvidia-smi isn't available."""
    tool = shutil.which("nvidia-smi")
    if not tool:
        return None
    try:
        out = subprocess.run([tool, "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout
        return max(int(line.strip()) for line in out.splitlines() if line.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _wait_for_vram(needed_mib: int = 8000, seconds: int = 45) -> int | None:
    """Unloading is not instant. Wait until enough GPU memory is actually free."""
    deadline = time.monotonic() + seconds
    free = _free_vram_mib()
    while free is not None and free < needed_mib and time.monotonic() < deadline:
        time.sleep(1.5)
        free = _free_vram_mib()
    return free


def _release_hunyuan(endpoint: str) -> None:
    release_url = endpoint.rsplit("/", 1)[0] + "/release"
    try:
        with urlopen(Request(release_url, data=b"{}", headers={
            "Content-Type": "application/json",
        }), timeout=30):
            pass
    except (URLError, TimeoutError, OSError):
        pass


def _restore_ollama_models(names: list[str]) -> None:
    for name in names:
        try:
            _ollama_json("/api/generate", {
                "model": name,
                "prompt": "",
                "stream": False,
                "keep_alive": "5m",
                "options": {"num_predict": 1},
            }, timeout=600)
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            print(f"Ollama model {name} will load on the next request: {exc}")


def _create_hunyuan_model(text: str) -> str:
    prompt = _hunyuan_prompt(text)
    if len(prompt) < 8:
        return "Give me a few more details about the complex model you want, Boss."

    endpoint = os.environ.get("HUNYUAN3D_WORKER_URL", "http://127.0.0.1:8082/generate")
    if urlparse(endpoint).hostname not in {"127.0.0.1", "localhost", "::1"}:
        return "The Hunyuan worker must use a localhost URL so generation stays on this device."
    payload = json.dumps({"prompt": prompt, "size_mm": _hunyuan_size(text)}).encode("utf-8")
    request = Request(endpoint, data=payload, headers={"Content-Type": "application/json"})
    unloaded_models = []
    try:
        unloaded_models = _unload_ollama_models()
        free = _wait_for_vram()
        if free is not None and free < 8000:
            return (f"Only {free / 1024:.1f} GB of GPU memory is free, and Hunyuan needs about 8. "
                    "Close other GPU apps, such as games, browsers with video, or Fooocus, then try again.")
        with urlopen(request, timeout=1800) as response:
            stl = response.read()
            dimension_header = response.headers.get("X-Model-Dimensions-Mm", "")
    except HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("detail", "Generation failed")
        except Exception:
            detail = "Generation failed"
        return f"Local Hunyuan generation failed: {detail}"
    except (URLError, TimeoutError) as exc:
        return (
            "The local Hunyuan3D worker is offline or timed out. Start it using "
            "HUNYUAN3D_SETUP.md. No cloud service was used."
        )
    except RuntimeError as exc:
        return f"I couldn't free GPU memory for Hunyuan3D: {exc}"
    finally:
        _release_hunyuan(endpoint)
        _restore_ollama_models(unloaded_models)

    if len(stl) < 84:
        return "The local Hunyuan worker returned an invalid STL file."
    face_count = struct.unpack_from("<I", stl, 80)[0]
    if face_count < 4 or len(stl) != 84 + face_count * 50:
        return "The local Hunyuan worker returned an incomplete STL file."
    try:
        dimensions = tuple(float(value) for value in dimension_header.split(","))
        if len(dimensions) != 3 or any(not math.isfinite(value) or value <= 0 for value in dimensions):
            raise ValueError
    except ValueError:
        dimensions = (_hunyuan_size(text),) * 3

    model_id = f"hunyuan-{uuid.uuid4().hex}"
    filename = f"hunyuan_{model_id[-8:]}.stl"
    model = {
        "id": model_id,
        "name": f"Hunyuan3D: {prompt[:65]}",
        "shape": "hunyuan",
        "dimensions_mm": list(dimensions),
        "filename": filename,
        "created_at": datetime.now().isoformat(timespec="microseconds"),
    }
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        (MODELS_DIR / filename).write_bytes(stl)
        temporary = CURRENT_FILE.with_suffix(".tmp")
        temporary.write_text(json.dumps(model, indent=2), encoding="utf-8")
        temporary.replace(CURRENT_FILE)
    return (
        "Hunyuan3D finished the local model and put its preview on the dashboard. "
        "You can download the STL or open it in Bambu Studio."
    )


def _requested_shape(text: str) -> str | None:
    if re.search(r"\bhammer\b", text, re.I):
        return "hammer"
    if re.search(r"\b(?:cube|cubic)\b", text, re.I):
        return "cube"
    if re.search(r"\b(?:box|cuboid|rectangular prism)\b", text, re.I):
        return "box"
    if re.search(r"\b(?:sphere|ball)\b", text, re.I):
        return "sphere"
    if re.search(r"\bcylinder\b", text, re.I):
        return "cylinder"
    if re.search(r"\bcone\b", text, re.I):
        return "cone"
    if re.search(r"\bpyramid\b", text, re.I):
        return "pyramid"
    if re.search(r"\bwheel\b", text, re.I):
        return "wheel"
    return None


def _dimension_after_label(text: str, labels: str) -> float | None:
    before = re.search(rf"(\d+(?:\.\d+)?)\s*{_MILLIMETER}?\s*(?:{labels})\b", text, re.I)
    after = re.search(rf"\b(?:{labels})\s*(?:of|=|:)?\s*(\d+(?:\.\d+)?)\s*{_MILLIMETER}\b", text, re.I)
    match = before or after
    return float(match.group(1)) if match else None


def _requested_dimensions(shape: str, text: str) -> tuple[float, ...] | None:
    values = [float(match.group(1)) for match in _MM_VALUE.finditer(text)]
    if shape in ("cube", "sphere"):
        return (values[0],) if values else None
    if shape == "box":
        triple = re.search(
            r"(\d+(?:\.\d+)?)\s*(?:mm\s*)?(?:x|by|×)\s*"
            r"(\d+(?:\.\d+)?)\s*(?:mm\s*)?(?:x|by|×)\s*"
            r"(\d+(?:\.\d+)?)\s*mm\b",
            text, re.I,
        )
        if triple:
            return tuple(float(value) for value in triple.groups())
        return tuple(values[:3]) if len(values) >= 3 else None
    if shape in ("cylinder", "cone"):
        diameter = _dimension_after_label(text, r"(?:diameter|dia|base diameter)")
        height = _dimension_after_label(text, r"(?:height|high|tall)")
        if diameter is None and values:
            diameter = values[0]
        if height is None and len(values) > 1:
            height = values[1]
        return (diameter, height) if diameter is not None and height is not None else None
    if shape == "pyramid":
        base = _dimension_after_label(text, r"(?:base|base width|base size)")
        height = _dimension_after_label(text, r"(?:height|high|tall)")
        if base is None and values:
            base = values[0]
        if height is None and len(values) > 1:
            height = values[1]
        return (base, height) if base is not None and height is not None else None
    if shape == "wheel":
        diameter = _dimension_after_label(text, r"(?:outer|outside|overall|wheel) diameter")
        if diameter is None:
            diameter = _dimension_after_label(text, r"diameter")
        if diameter is None and values:
            diameter = values[0]
        width = _dimension_after_label(text, r"(?:width|wide|thickness|thick)")
        bore = _dimension_after_label(text, r"(?:center(?: bore| hole)|bore)")
        hole_diameter = _dimension_after_label(text, r"(?:bolt )?hole diameter")
        if hole_diameter is None:
            hole_diameter = _dimension_after_label(text, r"(?:bolt )?holes")
        bolt_circle = _dimension_after_label(text, r"(?:bolt|hole) circle(?: diameter)?")
        count_match = re.search(r"\b([3-9]|1[0-2])\s+(?:bolt\s+)?holes?\b", text, re.I)
        hole_count = float(count_match.group(1)) if count_match else 4.0
        return (
            diameter if diameter is not None else 60.0,
            width if width is not None else 20.0,
            bore if bore is not None else 8.0,
            hole_count,
            hole_diameter if hole_diameter is not None else 4.0,
            bolt_circle if bolt_circle is not None else 24.0,
        )
    return () if shape == "hammer" else None


def _dimension_prompt(shape: str) -> str:
    prompts = {
        "cube": "What side length should the cube be in millimeters, Boss?",
        "box": "Give me three box dimensions in millimeters, such as 20 x 30 x 40 mm.",
        "sphere": "What diameter should the sphere be in millimeters, Boss?",
        "cylinder": "Give me a cylinder diameter and height in millimeters, Boss.",
        "cone": "Give me a cone base diameter and height in millimeters, Boss.",
        "pyramid": "Give me a pyramid base width and height in millimeters, Boss.",
    }
    return prompts[shape]


def _create_reply(shape: str, dimensions: tuple[float, ...]) -> str:
    if shape == "hammer":
        dimensions = (148.0, 178.0, 24.0)
    try:
        model = generate_model(shape, dimensions)
    except ValueError as exc:
        return str(exc)
    return (
        f"Created a {model['name']} and opened its preview on the dashboard. "
        "You can download the STL or open it in Bambu Studio."
    )


def handle(text: str) -> str | None:
    global _PENDING_SHAPE, _PENDING_UNTIL
    text = text.strip().rstrip(".!?").strip()
    if _PENDING_SHAPE and _PENDING_UNTIL and datetime.now() < _PENDING_UNTIL:
        if re.fullmatch(r"(?:cancel|never mind|stop|cancel that)", text, re.I):
            _PENDING_SHAPE = _PENDING_UNTIL = None
            return "Okay Boss, I cancelled that model request."
        if not _CREATE_REQUEST.search(text):
            pending_shape = _PENDING_SHAPE
            dimensions = _requested_dimensions(pending_shape, text)
            if dimensions is None and pending_shape in ("cube", "sphere"):
                number = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:mm)?", text, re.I)
                if number:
                    dimensions = (float(number.group(1)),)
            if dimensions is not None:
                _PENDING_SHAPE = _PENDING_UNTIL = None
                return _create_reply(pending_shape, dimensions)
            if _MM_VALUE.search(text) or re.fullmatch(r"\d+(?:\.\d+)?", text):
                return _dimension_prompt(pending_shape)
            _PENDING_SHAPE = _PENDING_UNTIL = None

    if not _CREATE_REQUEST.search(text):
        return None
    shape = _requested_shape(text)
    if _COMPLEX_REQUEST.search(text) or (shape is None and _MODEL_REQUEST.search(text)):
        return _create_hunyuan_model(text)
    if shape is None:
        if _MODEL_REQUEST.search(text):
            supported = ", ".join(_SUPPORTED)
            return f"I can currently create these 3D models: {supported}."
        return None

    dimensions = _requested_dimensions(shape, text)
    if dimensions is None:
        _PENDING_SHAPE = shape
        _PENDING_UNTIL = datetime.now() + timedelta(seconds=120)
        return _dimension_prompt(shape)
    return _create_reply(shape, dimensions)