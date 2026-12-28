# Prebuilt packages — run and export (reference)

> Loaded on-demand by `SKILL.md`. Code blocks preserved verbatim.

---

## Run inference

| Model type | Template |
|------------|----------|
| Image classification | `infer_classify.py` |
| Object detection | `infer_detect.py` |
| Segmentation | `infer_segment.py` |
| Super resolution | `infer_sr.py` |
| Generic / I/O inspection | `infer_generic.py` |
| TTS / multi-model pipeline | custom script (see NOTES.md) |

### Run command

```powershell
& "<python_arm64_venv>\Scripts\python.exe" `
  "<template_path>\infer_classify.py" `
  --model "C:\WoS_AI\<model>\<folder>\<model>.dlc" `
  --input "C:\path\to\test_image.jpg" --labels "...\labels.txt" --topk 5
```

> `<python_arm64_venv>` is a placeholder: on ARM64 hosts (`windows-arm64` / `linux-aarch64`) read it from `python_arm64_venv` in `${APP_ROOT}\data\config\qairt_env.json`; on x64 hosts (`windows-x64` / `linux-x64`) read it from `python_runtime_venv` in the same file. Do not hardcode it. Per-platform inference routing → `${APP_ROOT}/factory/chat_features/_shared/qnn-inference-routing.md`.

### Test image priority
1. Repo built-in: `${APP_ROOT}\samples\images\` (`flower.jpg`/`tabletop.jpg`)
2. Existing: `C:\WoS_AI\<model>\test_image.jpg`
3. Synthesize: `PIL.Image.fromarray(...)`
4. Download: `curl --max-time 20 -L -o x.jpg <URL>`

### Standard preprocessing (classification)

Use unless `metadata.json` overrides:

```python
from PIL import Image
import numpy as np

def preprocess(path, size=224):
    """→ float32 NHWC (1,H,W,C), [0,1]. Resize shortest-side, center-crop."""
    img = Image.open(path).convert("RGB")
    w, h = img.size
    scale = size / min(w, h)
    nw, nh = int(round(w*scale)), int(round(h*scale))
    img = img.resize((nw, nh), Image.LANCZOS)
    l, t = (nw-size)//2, (nh-size)//2
    arr = np.array(img.crop((l,t,l+size,t+size)), dtype=np.float32) / 255.0
    return arr[np.newaxis]  # (1,size,size,3)
```

> `"value_range"` in `metadata.json`: `[0,1]`→/255; `[-1,1]`→/127.5-1; `[0,255]`→cast float32. ONNX transpose→Issue 15.

---

## ONNX (CPU) + QNN DLC (NPU) same process

`onnxruntime` CPUExecutionProvider does NOT conflict with `qai_appbuilder` (only NPU/HTP is exclusive):

```python
QNNConfig.Config(Runtime.HTP, LogLevel.WARN, ProfilingLevel.OFF)  # 2.47 signature: (runtime, log_level, profiling_level)
qnn = QNNContext("m", "model.dlc")
ort_sess = ort.InferenceSession("model.onnx", providers=["CPUExecutionProvider"])
nhwc = preprocess("img.jpg")
qnn_out  = np.array(qnn.Inference([nhwc])[0]).flatten()
onnx_out = np.array(ort_sess.run(None, {"image_tensor": nhwc.transpose(0,3,1,2)})[0]).flatten()
cos = float(np.dot(qnn_out, onnx_out) / (np.linalg.norm(qnn_out)*np.linalg.norm(onnx_out)))
print(f"Cosine similarity: {cos:.6f}")  # expect >0.9999 for float models
```


---

## HTP BURST Performance Mode — Lifecycle Rule

`PerfProfile.SetPerfProfileGlobal(PerfProfile.BURST)` raises the HTP to its highest clock. Getting the **lifecycle** right is critical for stable, fast inference — especially for **streaming / session-based** workloads (voice input/ASR, TTS, any task that runs many inferences over a session).

**Rules:**

1. **Set BURST after at least one model (QNNContext) is loaded in the process.** In earlier builds (up to the first 2.51.40 release), calling it before any context exists silently does nothing; the log shows `initialize one model before set perf profile!`. Current builds record the call and apply it on load.

2. **Set BURST ONCE at the start of the whole task and hold it for the ENTIRE session; release it ONCE only when the whole task is finished.** Do **NOT** Set/Release around every single inference call.
   - **Voice input / streaming ASR**: raise HTP to BURST the moment recording starts (the model begins working), keep it held through **all** interim + final inference chunks, and release only after the **entire** voice-input session ends (voice output finished). Never Set/Rel per audio chunk.
   - **TTS / multi-model pipeline**: Set BURST once before the first NPU stage (BERT/encoder/flow/decoder…), keep it across all cooperating models, and release once after the last stage completes.
   - **One-shot single inference** (classify one image, etc.): Set → infer → Release is fine because there is only one inference.

3. **Release BURST BEFORE destroying the model contexts** (`RelPerfProfileGlobal()` must run while models are still loaded), otherwise you get `You should set perf profile before you release it!`.

**Correct pattern (session / streaming):**

```python
# 1. Load model(s) first.
enc = QNNContext("encoder", "encoder.bin")
dec = QNNContext("decoder", "decoder.bin")

# 2. Session starts (e.g. user starts recording) → raise HTP ONCE.
PerfProfile.SetPerfProfileGlobal(PerfProfile.BURST)
try:
    # 3. Run MANY inferences over the whole session — BURST stays held.
    for audio_chunk in session:          # interim chunks + final chunk
        run_one_inference(enc, dec, audio_chunk)
finally:
    # 4. Session ends (voice output done) → release ONCE.
    PerfProfile.RelPerfProfileGlobal()

# 5. Only now destroy the contexts.
del enc, dec
```

> ❌ **Anti-pattern (causes HTP to ramp its clock up/down every call — slow, jittery latency):**
> ```python
> for audio_chunk in session:
>     PerfProfile.SetPerfProfileGlobal(PerfProfile.BURST)  # WRONG: per-chunk
>     run_one_inference(...)
>     PerfProfile.RelPerfProfileGlobal()                   # WRONG: per-chunk
> ```

---

## Export for App Builder

**Prerequisites:** the package is normalized (`scripts/aihub_to_manifest.py`); user wants model in App Builder or `app_pack/` pre-generated.

### Run shared exporter

```powershell
& "<python_x64_venv>\Scripts\python.exe" `
  "${APP_ROOT}\factory\chat_features\model-builder\scripts\qai_pack_export.py" `
  --workdir "C:\WoS_AI\<model>" `
  --model-name <model> `
  --precision <same precision as for normalizing>
```

Creates `C:\WoS_AI\<model>\app_pack\` with `manifest.json`/`runner.py`/`requirements.txt`/`weights/`/`assets/`/`examples/`/`provenance/`/`_candidate.json` (`ready: true` when checks pass).

### Validate + import

```powershell
& "<python_x64_venv>\Scripts\python.exe" `
  "${APP_ROOT}\factory\chat_features\model-builder\scripts\qai_pack_validate.py" `
  "C:\WoS_AI\<model>\app_pack"
```

After validation: "Promote to App Builder" in UI or `POST /api/appbuilder/import/commit`. Field spec: `${APP_ROOT}\factory\chat_features\model-builder\references\pack_export.md`.

> ⚠️ **Multi-sub-model packages** (TTS, streaming ASR encoder/decoder/joiner): multiple `.bin` + custom pipeline. Single-`.bin` mapper targets single-graph models only. For multi-sub-model packs, follow `factory/chat_features/app-builder/models/` references (`melotts-zh`/`zipformer-zh`/`whisper-base`) `manifest.json` + `runner.py` layout.
