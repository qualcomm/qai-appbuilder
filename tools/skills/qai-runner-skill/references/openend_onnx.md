# Open-Ended ONNX Boundary Guidance

This reference applies to both QNN and SNPE flows. It covers ONNX `Slice`
nodes with open-ended bounds such as `INT64_MAX`, and the distinction between
the exported ONNX contract, converted artifact metadata, and runtime-visible
I/O.

## Export-Time Check

After export and before conversion:

1. Enumerate `Slice` nodes with open-ended bounds.
2. Record each node's input, axis, start, end, step, and inferred output shape.
3. Classify the node as fixed-shape, dynamic-shape, or unknown.
4. Compare the inferred output length with the model contract.
5. Re-run PyTorch/ONNX numerical parity after any graph change.

Do not reject every `INT64_MAX`. It may be valid for a documented dynamic
sequence contract. For fixed-AR graphs, however, an open-ended bound is a
conversion risk and should normally be replaced by an explicit positive bound
derived from AR.

Typical fixed-shape risk areas include causal-convolution state crops,
sliding KV-cache updates, last-token logits selection, and Prefill/Decode state
handoff.

Do not repair a mismatch by changing YAML metadata or padding the output in the
runner. Fix the graph boundary semantics and re-export or re-patch it.

## Post-Conversion Check

Export-time ONNX inspection does not complete the contract gate. Conversion can
change lowering, shape inference, output order, or layout handling.

For QNN, inspect the active converter metadata, model library, context binary
when used, YAML pairing, and runtime-visible graph I/O.

For SNPE, inspect the active DLC input/output metadata, names, order, shapes,
dtypes, declared layout, and runtime-selected DLC artifact.

The check must compare:

- input/output names
- rank and dimensions
- dtype
- logical tensor order
- declared external layout
- dynamic-dimension rules

## External ABI Versus Internal Layout

Backends may change internal layout for performance. This is acceptable only if
the external I/O ABI remains correct.

Separate these concepts:

```text
Logical external ABI:
  names, rank, dimensions, dtype, order, declared layout

Physical internal representation:
  backend-specific packing, tiling, layout, or intermediate transposes
```

IO configuration and YAML may describe the external interface, but they do not
necessarily expose every internal layout transformation. Do not use them alone
as proof of runtime correctness.

If `preserve_io` or an equivalent option is used, record the selected mode and
verify the runtime-visible interface. The internal layout need not match ONNX
when the wrapper exposes the required external contract.

## Pre-Inference ABI Gate

Before real inference, validate every active component and record:

- selected artifact path
- artifact size and SHA256
- input and output names
- runtime-visible shapes
- output order
- dtype
- declared layout when applicable
- ONNX/YAML/DLC/context pairing
- runtime library family and version

For hybrid-cache Transformers, also validate Prefill state shapes, Decode state
input shapes, state names and order, state count, finite values, and at least
two consecutive Decode updates.

If an expected and observed shape differ, stop before logits or task-output
comparison. Do not reshape, pad, or rename the output in the runner to hide an
ABI mismatch.

Save the result as `abi_manifest.json`, including expected and observed
metadata for every graph and the artifact hashes/runtime environment.

## Transformer Contract

For a hybrid-cache decoder, record before export:

| Contract | Prefill | Decode |
|---|---|---|
| AR | fixed model value | 1 |
| Position IDs | prompt range | next absolute positions |
| Causal-conv state | explicit shape | same input/output shape |
| Full-attention KV cache | prompt cache rule | sliding/update rule |
| State count | explicit count | same count |

The minimum temporal validation is:

```text
Prefill -> Decode step 1 -> Decode step 2
```

Two Decode steps validate temporal cache handoff. They do not replace an
extended generation evaluation when the task requires a longer token sequence
or decoded text.

## Troubleshooting Classification

### Export or Graph Semantics

Use this category when PyTorch/ONNX parity or ONNX shape inference already
shows an incorrect or ambiguous boundary. Prefer a PyTorch-level adaptation or
an explicitly validated export patch.

### Conversion or Lowering ABI

Use this category when ONNX/YAML declares the expected shape but the converted
artifact or target runtime produces a different shape. Inspect converter
lowering, generated metadata, context composition, and runtime-visible I/O;
regenerate affected artifacts after a semantic graph fix.

### Interface or Deployment

Use this category when an artifact is incomplete, stale, mismatched, or loaded
with the wrong YAML/context/runtime libraries. Verify hashes and artifact
pairing before changing model logic.

## Required Reporting

Record the graph and node name, source shape and bound values, model contract
shape, converted shape, target runtime shape, backend, preserve-I/O/layout mode,
parity result, semantic fix, regenerated artifacts, and final runtime evidence.
