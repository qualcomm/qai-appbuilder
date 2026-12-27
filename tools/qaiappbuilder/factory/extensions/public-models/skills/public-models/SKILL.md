---
name: public-models
description: Search and download the public prebuilt model packages of Qualcomm AI Hub (ONNX, QNN DLC, context binary, TFLite). No account or API token. Use for requests such as "find a super resolution model for this PC", "download the ResNet50 DLC", "下载 AI Hub 上的现成模型".
---

# Public models

Use the tools `public_models_query` and `public_models_download`. Do not scrape
web pages or build download addresses yourself.

## Workflow

1. `public_models_query` `what=models` with `q` — find the model id.
2. `what=packages` `model_id=...` — the packages for this computer's chip. Pass
   `chipset=all` if the user targets another device.
3. Choose a package and pass its `file` to `public_models_download`:
   - `qnn_dlc` or `qnn_context_binary`: runs on the NPU as it is. Prefer these.
     A context binary works only on the chip it was built for.
   - `onnx`: the source for compiling (cloud: skill `ai-hub`; local: skill
     `model-builder`), or for a CPU comparison.
   - `tflite`: for the TensorFlow Lite runtime.
4. `what=task` `task_id=...` `wait_seconds=60` until it finishes. The result has
   `folder` and `files`. Large packages take a while: wait at most twice in one
   answer (a third identical call ends your turn), then give the user the task id
   and stop.

## Notes

- A package is kept in `<model folder>/<model>/hub/v<release>/<package>/`;
  downloading it again reuses it.
- Downloading does not run the model. To run it on this computer, use
  `qai_appbuilder` as the `model-hub` skill describes, with the files here.
- Errors: report `error` as given. Do not turn off certificate checks.
