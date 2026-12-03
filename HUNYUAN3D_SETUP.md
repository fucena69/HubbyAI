# Local Hunyuan3D Setup

The Jarvis environment stays lightweight. Hunyuan3D runs as a separate local worker on `127.0.0.1:8082` and sends generated STL bytes back to Jarvis. No prompt or image is sent to a hosted service.

## Requirements

- NVIDIA GPU with CUDA. Tencent reports about 6 GB VRAM for shape generation and 16 GB for shape plus texture. This worker creates untextured STL geometry; the RTX 3060 12 GB can attempt shape-only generation, but leave enough VRAM free and close Ollama or other GPU-heavy applications if generation runs out of memory.
- A separate Python environment for Hunyuan. Jarvis currently uses Python 3.12 without PyTorch; do not install Hunyuan's CUDA stack into Jarvis's environment.
- The Hunyuan3D-2 source and model weights, downloaded locally from Tencent's official repository/model pages.

## Install

1. Follow Tencent's Windows instructions in the [Hunyuan3D-2 repository](https://github.com/Tencent-Hunyuan/Hunyuan3D-2). This setup was validated with Python 3.10.11.
2. Create and use a separate environment:

```powershell
py -3.10 -m venv D:\hunyuan3d-env
```

3. Install the matched CUDA 12.8 wheels (the verified RTX 3060 driver supports them):

```powershell
py -3.10 -m pip --python D:\hunyuan3d-env install torch==2.7.1+cu128 torchvision==0.22.1+cu128 --index-url https://download.pytorch.org/whl/cu128
```

4. Install the upstream requirements, the local Hunyuan package, and then restore compatible inference-library versions. Hunyuan's requirements are unpinned and otherwise select newer incompatible Transformers/Diffusers releases:

```powershell
py -3.10 -m pip --python D:\hunyuan3d-env install -r D:\Hunyuan3D-2\requirements.txt
py -3.10 -m pip --python D:\hunyuan3d-env install D:\Hunyuan3D-2
py -3.10 -m pip --python D:\hunyuan3d-env install transformers==4.48.3 diffusers==0.32.2
py -3.10 -m pip --python D:\hunyuan3d-env install sentencepiece protobuf accelerate
```

`sentencepiece` is required by the text-to-image stage (without it you get "T5Tokenizer requires the SentencePiece library"). The worker now checks all required packages when it starts and on `/health` (`"missing"` lists what is absent), and a request fails immediately with the exact `pip install` command for the Python the worker is running.

5. From the Jarvis project directory, start the worker using its isolated interpreter:

```powershell
$env:HUNYUAN3D_MODEL_PATH = "tencent/Hunyuan3D-2mini"
$env:HUNYUAN3D_MODEL_SUBFOLDER = "hunyuan3d-dit-v2-mini-turbo"
$env:HUNYUAN3D_DEVICE = "cuda"
$env:HUNYUAN3D_TEXT_DEVICE = "cuda"
D:\hunyuan3d-env\Scripts\python.exe .\hunyuan3d_worker.py
```

The first request downloads the HunyuanDiT text-to-image model (about 14.5 GB) and Hunyuan3D mini-turbo shape checkpoint (about 7.65 GB) into the local Hugging Face cache. Both stages run sequentially on CUDA: the text-image model is unloaded before the shape model loads. The worker checks that roughly 7.5 GB VRAM is free for text-to-image and 6.5 GB for shape generation. The dashboard and existing primitive generator continue to work if the worker is stopped.

## Voice Requests

Say “create a detailed 3D model of a dragon” or “create a complex realistic hammer, 120 mm long.” Prompts with complexity wording or unsupported shapes go to the local worker. Basic cubes, boxes, spheres, cylinders, cones, pyramids, simple wheels with bolt holes, and the simple hammer remain instant parametric models. Requested `mm` dimensions are used to scale the generated mesh; otherwise the worker targets 100 mm on its longest axis.

## License

Review Tencent's [Hunyuan3D-2 license](https://github.com/Tencent-Hunyuan/Hunyuan3D-2/blob/main/LICENSE) before using it in a business. Its territory excludes the EU, UK, and South Korea, and it requires a separate Tencent license if the licensee's products/services exceed one million monthly active users. Follow the acceptable-use and attribution terms as applicable. This is a technical setup note, not legal advice.