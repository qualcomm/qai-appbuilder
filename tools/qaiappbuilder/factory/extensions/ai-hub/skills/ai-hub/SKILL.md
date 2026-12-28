---
name: ai-hub
description: Search and download the public prebuilt model packages of Qualcomm AI Hub (no account needed), compile or profile (benchmark) a model on AI Hub cloud devices, list devices and account models, and download compile results. Use for requests such as "find a super resolution model for this PC", "compile this ONNX for Snapdragon X Elite", "下载 AI Hub 上的现成模型", "在 AI Hub 上编译/测速模型".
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
downloading it again reuses it. Downloading does not run the model. To run it on
this computer, use `qai_appbuilder` as the `model-hub` skill describes, with the
files there.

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
