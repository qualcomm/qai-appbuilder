---
name: ai-hub
description: Compile or profile (benchmark) a model on Qualcomm AI Hub cloud devices, list AI Hub devices and account models, and download compile results. Use for requests such as "compile this ONNX for Snapdragon X Elite", "profile my model on a cloud device", "在 AI Hub 上编译/测速模型".
---

# AI Hub

Use the tools `aihub_query`, `aihub_run` and `aihub_download`. They use the API
token saved in the app. Do **not** call `qai_hub` or the `qai-hub` command
yourself: that cannot see the token or the selected site.

## Workflow

1. `aihub_query` `what=devices` — pick the device. Never guess a device name; if the
   user's wording matches several, ask which one.
2. The model is either a model id (`aihub_query` `what=models`, search with `q`)
   or a local file under the download folder (default: `models` in the model workspace, e.g. `C:/WoS_AI/models`).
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
  Settings in the AI Hub toolbar
  (or Settings > Extensions > AI Hub). Never ask for the token in chat.
- `path_not_allowed`: only files under the download folder can be uploaded from
  chat.
- A failed task has the platform's reason in `error`. Report it; do not resubmit
  unchanged.
- Uploading sends the model to AI Hub's servers. If the user has not clearly
  asked for a compile or profile of that file, confirm first.
