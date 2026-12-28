# Sub-agent prompt for a prebuilt AI Hub package

A sub-agent inherits nothing from this chat. Once a prompt with `model-builder`
paths made one search the whole drive for `.bin` files for over 30 minutes
(known issue 18). So:

1. Its first instruction is to load the `ai-hub` skill and follow it.
2. Name no `model-builder` conversion script or tool; nothing is converted.
3. Never tell it to "look for" the package. Give the folder, or tell it to use
   `modelhub_query` / `modelhub_download`.

```
Task: <e.g. "download the Inception v3 package and classify samples/images/flower.jpg on the NPU, top-5">.

First load the skill `ai-hub` and follow it: model notes, metadata.json,
qai_appbuilder for the NPU, no recursive search of a drive or the whole workspace.
Package folder (if already downloaded): <folder>
If the user wants it in App Builder: normalize and export as the skill says.

Report: the package folder, the script you ran, the results and timing, and any
files written for App Builder.
```
