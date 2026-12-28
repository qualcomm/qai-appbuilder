---
name: ai-hub
description: Qualcomm AI Hub models. Search and download the public prebuilt packages (.bin / .dlc / ONNX, no account needed), run them on this computer's NPU, pack them for App Builder; compile or profile (benchmark) a model on AI Hub cloud devices, list devices and account models. Not for converting your own ONNX/PyTorch model locally - that is model-builder. Use for requests such as "download ResNet50 from AI Hub and run it", "find a super resolution model for this PC", "compile this ONNX for Snapdragon X Elite", "下载 AI Hub 上的现成模型", "把这个预编译模型导入 App Builder", "在 AI Hub 上编译/测速模型".
---

# Model Center

For cloud compile and profile use `aihub_query`, `aihub_run` and `aihub_download`.
They use the API token saved in the app. Do **not** call `qai_hub` or the `qai-hub` command
yourself: that cannot see the token or the selected site.

## Public model packages

No account is needed. Use `modelhub_query` and `modelhub_download`; do not scrape
web pages or build download addresses yourself.

1. `modelhub_query` `what=models` with `q` - find the model id.
2. `what=packages` `model_id=...` - the packages for this computer's chip. Pass
   `chipset=all` if the user targets another device.
3. Choose a package and pass its `file` to `modelhub_download`:
   - `qnn_dlc` or `qnn_context_binary`: runs on the NPU as it is. Prefer these.
     A context binary works only on the chip it was built for.
   - `onnx`: the source for compiling (cloud: below; local: skill
     `model-builder`), or for a CPU comparison.
   - `tflite`: for the TensorFlow Lite runtime.
4. `modelhub_query` `what=task` `task_id=...` `wait_seconds=60` until it finishes.
   The result has `folder` and `files`. Wait at most twice in one answer (a third
   identical call ends your turn), then give the user the task id and stop.

A package is kept in `<download folder>/<model>/hub/v<release>/<package>/`;
downloading it again reuses it.

## Run a downloaded package on this computer

Downloading does not run the model. Only do this when the user asks to run it.

1. **Model notes first.** List `${SKILL_DIR}/models/` (the folder name may differ
   from the model id, e.g. `inception_v3`). If `models/<name>/NOTES.md` exists,
   read it: it has the I/O, the pitfalls and often a ready script. Its download
   links are superseded by `modelhub_download`. If there are none and you learn
   something worth keeping, add it at the end of the task.
2. **Read the package's `metadata.json`**: tensor names, shapes, dtypes,
   quantization scale / zero point, layout, `value_range`.
3. **Run with `qai_appbuilder` (`QNNContext`)**, which loads `.bin` and `.dlc`.
   `onnxruntime` is only for a CPU comparison. Script templates are in
   `${APP_ROOT}/factory/chat_features/model-builder/scripts/inference/`
   (`infer_classify.py`, `infer_detect.py`, `infer_segment.py`, `infer_sr.py`,
   `infer_generic.py`); commands, preprocessing and HTP performance mode are in
   `${SKILL_DIR}/references/workflow-details.md`.
4. Python: `python_arm64_venv` on ARM64 hosts, `python_runtime_venv` on x64 hosts,
   both from `${APP_ROOT}/data/config/qairt_env.json`. On an x64 host read
   `${APP_ROOT}/factory/chat_features/_shared/x64-host-notes.md` first; routing:
   `${APP_ROOT}/factory/chat_features/_shared/qnn-inference-routing.md`.
5. HTP warnings on first load (`setPowerConfig error 0x32c9`,
   `Failed to create context with file mapping`, ...) are not fatal.
   When something else goes wrong, look it up in
   `${SKILL_DIR}/references/known-issues.md`.

Never search `C:\\` or the whole model workspace recursively; it hangs for more
than 30 minutes. The download task already gives the folder and files.

## Pack for App Builder

App Builder only finds weights in `<workspace>/<model>/output/`, so normalize the
package first. Do this after a successful run, or when the user asks to import it.

```powershell
& "<python>\Scripts\python.exe" "${SKILL_DIR}\scripts\aihub_to_manifest.py" `
  --workdir "<workspace>\<model>" --model-name <model> `
  --precision <w8a8|float|w8a16|...> `
  --output-type <classification|detection|super_resolution|segmentation|text|audio|raw> `
  --metadata "<package folder>\metadata.json"
```

`--workdir` is the model's top folder, not the package folder, and `--model-name`
equals its name. Then, if the user wants it in App Builder, export and validate
`app_pack` (`references/workflow-details.md`, "Export for App Builder") and end
your answer with the model folder: the user imports it in App Builder.
Models made of several files (speech recognition, TTS) need their own runner;
see the model notes.

## Sub-agents

A sub-agent knows nothing about this skill. Use
`${SKILL_DIR}/references/dispatch-template.md`.

## Cloud compile and profile

1. `aihub_query` `what=devices` — pick the device. Never guess a device name; if the
   user's wording matches several, ask which one.
2. The model is either a model id (`aihub_query` `what=models`, search with `q`)
   or a local file in the model workspace (e.g. `C:/WoS_AI`) or the download folder
   (by default the same folder).
3. Compile: `aihub_run` `action=compile`, with `target_runtime`:
   `qnn_dlc`, `qnn_context_binary`, `tflite`, `onnx` or `precompiled_qnn_onnx`.
   PyTorch models also need `input_specs`.
4. Follow the task: `aihub_query` `what=task` `task_id=...` `wait_seconds=60`.
   Compiling takes minutes and profiling can take ten minutes or more. Wait at
   most twice for one task in one answer (a third identical call ends your turn),
   then tell the user the task id and stop; it keeps running. The app shows a
   popup when it ends, but nothing calls you back and this chat gets no message:
   never say you will report the result by yourself. The user can ask here later.
5. Profile: `aihub_run` `action=profile` with the compiled `output.model_id`.
6. To get the file: `aihub_download` `model_id=...`, then follow that task.

## Reporting

- Times are in `ms`, memory in `mb`. Quote them as returned.
- `layers_by_unit` shows how many layers ran on NPU, GPU or CPU; mention layers
  that did not run on the NPU.
- These are cloud-device measurements, not measurements of this computer.

## Errors

- `token_missing` / `auth_failed`: the user adds or fixes the token in
  Settings in the Model Center toolbar
  (or Settings > Extensions > Model Center). Never ask for the token in chat.
- `path_not_allowed`: only files in the model workspace or the download folder
  can be uploaded from chat.
- A failed task has the platform's reason in `error`. Report it; do not resubmit
  unchanged.
- Uploading sends the model to AI Hub's servers. If the user has not clearly
  asked for a compile or profile of that file, confirm first.
