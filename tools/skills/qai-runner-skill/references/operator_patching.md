# In-Memory Operator Patching

> **Purpose**: Replace unsupported operators (e.g., `Einsum`, `GridSample`, `ScatterND`) with QNN/SNPE-compatible equivalents **without modifying library source code**.

---

## RULE 1: Check Input Types BEFORE Choosing a Pattern

Every patch depends on **input data types**. Same operator → different strategies for INT64 vs FLOAT.

**How to determine input types:**
1. Note operator name + node from error log (e.g., `/model.23/Mod`)
2. Inspect with `onnx.load()` or Netron:
   ```python
   import onnx
   model = onnx.load("model.onnx")
   for node in model.graph.node:
       if node.op_type == "Mod":  # replace with your op
           print(f"Node: {node.name}, Inputs: {list(node.input)}, Outputs: {list(node.output)}")
   ```
3. Determine input tensor type from producer:
   - TopK indices → INT64 | Constant(data_type=7) → INT64 | Constant(data_type=1) → FLOAT32
   - Conv/MatMul/Gemm/Softmax/Sigmoid → FLOAT32 | Reshape/Transpose → inherits input
4. Match type signature to Error → Action table below
### Manual Type-First Decision Tree

This is the per-operator, type-first flow. For *how* to patch (in-memory vs ONNX surgery vs AI-assisted), see the [Approach Selection Decision Tree](#approach-selection-decision-tree) below.

```
Step 1: Identify the failing operator from error log
        └─→ e.g., "Mod" at node "/model.23/Mod"

Step 2: Determine input types (see "How to Determine Input Types" above)
        └─→ INT_INT = highest success rate (type-preserving)
        └─→ FLOAT_FLOAT = lower success rate (may need Floor)
        └─→ FLOAT_CONST = medium success rate (Cast chain needed)

Step 3: Match the Error → Action table row
        └─→ Apply the suggested ONNX surgery code

Step 4: Validate
        └─→ onnx.checker.check_model()
        └─→ qnn-onnx-converter --dry_run
        └─→ Compare accuracy with original model

Step 5: If validation fails, try next-ranked pattern in table
```

### Export-Only Framework Operator Patches

Some unsupported operators are introduced by a framework helper only while
tracing or exporting the model. These patches belong to **Phase 1/2 export
work**, before `torch.onnx.export()`, rather than to post-export ONNX surgery.
Examples include packed-sequence checks that emit `aten::diff`, masking helpers
that emit unsupported BOOL-to-float casts, and exporter-generated dynamic index
inputs.

Use this flow:

1. Identify the framework helper, emitted operator, framework version, and the
   fixed-shape/model assumption that makes the helper unnecessary or replaceable.
2. Patch the helper or wrap the model **in memory** before model construction or
   export, as required by the framework import order. Do not edit installed
   package source files.
3. Keep the patch scoped to the export process and restore any monkey patches in
   a `finally` block. Record the patch function, scope, version, and assumptions
   in the export log and `plan.md` patch fields.
4. Compare the patched eager/PyTorch reference with the intended unpatched
   behavior on the same fixed inputs. If the original path cannot run, document
   the semantic argument and use ONNX CPU parity as an additional gate.
5. Continue with ONNX checker, converter/context generation, and real target
   validation. An export-only patch is not resolved merely because ONNX export
   succeeds.

This category is still an operator patch for tracking purposes, but its owner
and insertion point are the NPU Adaptation/Model Export phases. If the helper
is semantically required for the deployed workload, changing or disabling it is
**B4** and requires user approval. If no equivalent export path is known, use
**B7** rather than forcing an ONNX graph or silently changing the model.

### Operator Pattern Table (Type-Aware)

*Quick index — full ONNX surgery code, success rates, and error signatures for each row are in the [Error → Action Table](#error--action-table) chapters below.*

| Operator | Input A Type | Input B Type | Pattern | Operators Needed | QNN Compatible | Priority |
|----------|-------------|-------------|---------|-----------------|---------------|----------|
| **Mod** | INT64/32 | INT64/32 | `Sub(a, Mul(b, Div(a,b)))` | Div, Mul, Sub | ✅ Yes | ★★★★★ |
| **Mod** | FLOAT | FLOAT | `Sub(a, Mul(b, Floor(Div(a,b))))` | Div, Floor, Mul, Sub | ⚠️ Floor may fail | ★★ |
| **Mod** | FLOAT | CONST(int) | `Sub(a, Mul(b, Cast(Cast(Div(a,b),INT),FLOAT)))` | Div, Cast, Mul, Sub | ⚠️ Type mismatch risk | ★★ |
| **Floor** | INT64/32 | — | `Identity(x)` (no-op) | none | ✅ Yes | ★★★★★ |
| **Floor** | FLOAT | — | `Cast(Cast(x,INT32),FLOAT)` | Cast | ⚠️ Interpreted by QNN | ★★ |
| **Ceil** | FLOAT | — | `Neg(Floor(Neg(x)))` | Neg, Floor | ⚠️ Floor may fail | ★★ |
| **Round** | FLOAT | — | `Floor(Add(x, 0.5))` | Add, Floor | ⚠️ Floor may fail | ★★ |
| **Einsum** | FLOAT | — | Decompose to MatMul+Transpose+Reshape | MatMul, Transpose, Reshape | ✅ Yes | ★★★★ |
| **ScatterND** | FLOAT | — | Where + Add + Mul | Where, Add, Mul | ✅ Yes | ★★★ |

**Key:** Type-preserving patches (both inputs INT → keep in INT, no Cast) have highest success. INT type isn't implied by model precision — TopK outputs INT64 even in FP16 models. See each operator chapter below for surgery code and dry-run caveats.

---

> ⚠️ **Manual Patching Process** — operator patching is a manual, per-node workflow: identify the unsupported op, check its input types (Netron or the Python snippet above), match the [Error → Action Table](#error--action-table) row, apply the ONNX surgery code, then validate. See the [Manual Type-First Decision Tree](#manual-type-first-decision-tree) for the full loop and [Validation](#validation) / [Post-Patch Validation — Mandatory Gates](#post-patch-validation--mandatory-gates) for the mandatory checks.

---

## Error → Action Table

When QNN conversion or context binary generation fails, match the error to the action below.

### How to Use This Table

Follow the same identify → determine-types → match-row → apply-code → validate loop documented in the [Manual Type-First Decision Tree](#manual-type-first-decision-tree) above. Then re-convert.

---

### Mod Operator

| Error | Input A Type | Input B Type | Action (ONNX Surgery Code) | Success Rate |
|-------|-------------|-------------|---------------------------|-------------|
| `0xc26 Op validation failed` | INT64 or INT32 | INT64 or INT32 | Replace with: `Div(a,b) → Mul(b, div_result) → Sub(a, mul_result)` — all stay in INT domain | ★★★★★ |
| `0xc26 Op validation failed` | FLOAT | FLOAT | Replace with: `Div(a,b) → Floor(div_result) → Mul(b, floor_result) → Sub(a, mul_result)` — ⚠️ Floor may also fail | ★★ |
| `0xc26 Op validation failed` | FLOAT | CONST(int value) | Replace with: `Div(a,b) → Cast(INT32) → Cast(FLOAT) → Mul(b, cast_result) → Sub(a, mul_result)` — ⚠️ Add `Add(0.0)` after final Cast to break type chain | ★★ |

**Code Example — INT64 Mod (highest success rate):**
```python
import onnx
from onnx import helper

# Replace Mod node: output = input_a - input_b * (input_a / input_b)
# All operations stay in INT64 domain — no Cast needed
div_node = helper.make_node("Div", [input_a, input_b], ["div_out"], name="mod_div")
mul_node = helper.make_node("Mul", [input_b, "div_out"], ["mul_out"], name="mod_mul")
sub_node = helper.make_node("Sub", [input_a, "mul_out"], [output_name], name="mod_sub")
# Replace in graph: all_nodes[mod_idx:mod_idx+1] = [div_node, mul_node, sub_node]
```

**Why this works:** ONNX INT division truncates toward zero, which equals floor for positive values. No Cast needed, no type mismatch.

---

### Floor Operator

| Error | Input Type | Action | Success Rate |
|-------|-----------|--------|-------------|
| `unsupported version` | INT64 or INT32 | Remove node — Floor of integer is itself. Replace with Identity or rewire input→output directly | ★★★★★ |
| `unsupported version` | FLOAT | Replace with: `Cast(x, INT32) → Cast(FLOAT)` — ⚠️ QNN interprets Cast; may cause downstream type issues | ★★ |

---

### Cast Operator

| Error | Context | Action | Severity |
|-------|---------|--------|----------|
| `Only numerical type cast is supported` | Any Cast node | **This is a WARNING, not an error.** Conversion may still succeed. Verify with actual conversion, not just dry-run. | Warning |
| `Tensor mismatch 0x32 != 0x216` | Cast followed by Mul/Add | Add `Add(0.0)` after the final Cast to break type inference chain: `Cast → Add(0.0) → Mul` | Medium |
| `QnnBackend_validateOpConfig failed 3110` (`in[0]:QNN_DATATYPE_BOOL_8 out[0]:QNN_DATATYPE_FLOAT_16`) | `Cast(BOOL_8→FLOAT_16)` inside a HuggingFace decoder causal mask (`attention_mask` routed through `masking_utils.py`) | **HTP hard-rejects BOOL→float casts.** `qnn-onnx-converter` accepts the graph silently — the failure only surfaces when `qai_dev_gen_contextbin.py` compiles the context binary. Fix at export time, not via ONNX surgery (see note below). | ★★★★★ (fix) |

> **`Cast(BOOL_8→FLOAT_16)` — HTP hard rejection in HuggingFace decoder models**
>
> The subgraph `Cast→BOOL → And → Cast→FLOAT` repeats **once per decoder layer**, so patching it
> after export (ONNX surgery per layer) is impractical. Fix it in the export wrapper instead: pass
> `attention_mask=None` so the model builds a pure additive float causal mask internally and never
> touches the `int64→BOOL→float` path:
> ```python
> outputs = model(
>     input_ids=input_ids,
>     attention_mask=None,   # model builds a float causal mask in-graph; no BOOL cast emitted
>     position_ids=position_ids,
>     use_cache=False,
> )
> torch.onnx.export(model, dummy_input, r"${WORKSPACE}\<model_name>\<model_name>.onnx", opset_version=18)
> ```
> **Do not confuse this with `Conv2d failed 3110` / `Wrong number of Parameters 5`** (missing VS
> ARM64 build env — see `on_device_context_binary.md`). Same numeric code, unrelated cause: the op name
> (`Cast` vs `Conv2d`) and the `in[0]`/`out[0]` datatype pair in the log tell them apart.

---

### Einsum Operator

Einsum appears frequently in attention/contrastive heads. **Most equations decompose into supported ops** (`MatMul`, `Transpose`, `Reshape`, `ReduceSum`).

| Error | Einsum Equation | Action | Success Rate |
|-------|----------------|--------|-------------|
| `unsupported / not implemented` | `bij,bjk->bik` | Replace with `MatMul` | ★★★★★ |
| `unsupported / not implemented` | `bhij,bhjk->bhik` | Replace with batched `MatMul` via Reshape + MatMul + Reshape | ★★★★ |
| `unsupported / not implemented` | `bmchw,bnmc->bmhwn` | Decompose to: Permute + Reshape + MatMul + Reshape (see pattern A below) | ★★★★ |
| `unsupported / not implemented` | `bchw,bkc->bkhw` | Decompose to: Permute + Reshape + MatMul + Permute + Reshape (see pattern B below) | ★★★★ |
| `unsupported / not implemented` | Other | Decompose to: Transpose + Reshape + MatMul + ReduceSum based on equation | ★★★ |

---

#### Pattern A: 5D Einsum → MatMul (Attention-style)

**Equation:** `bmchw,bnmc->bmhwn`

**Example:** MaxSigmoidAttnBlock in YOLO-Worldv2 (`/model.12/attn/Einsum`)

**Meaning:**
- Input A: `[b, m, c, h, w]` — image feature embedding
- Input B: `[b, n, m, c]` — guide/text embedding
- Output: `[b, m, h, w, n]` — attention weights

**Replacement:**
```python
# Original: aw = torch.einsum("bmchw,bnmc->bmhwn", embed, guide)
#
# Step-by-step decomposition:
# 1. embed: [b, m, c, h, w] -> permute(0,1,3,4,2) -> [b, m, h, w, c] -> reshape -> [b*m, h*w, c]
# 2. guide: [b, n, m, c]    -> permute(0,2,3,1)    -> [b, m, c, n]   -> reshape -> [b*m, c, n]
# 3. matmul: [b*m, h*w, c] @ [b*m, c, n] -> [b*m, h*w, n]
# 4. reshape: [b*m, h*w, n] -> [b, m, h, w, n]

bs, _, h, w = x.shape
embed_r = embed.permute(0, 1, 3, 4, 2).reshape(bs * self.nh, h * w, self.hc)
guide_r = guide.permute(0, 2, 3, 1).reshape(bs * self.nh, self.hc, guide.shape[1])
aw = torch.matmul(embed_r, guide_r).view(bs, self.nh, h, w, guide.shape[1])
```

**Operators used:** `Permute`, `Reshape`, `MatMul` — all QNN-compatible ✅

**Why:** Einsum = batched MatMul with dimension rearrangement. Explicit permute/reshape exposes the MatMul structure QNN can optimize.

---

#### Pattern B: 4D Einsum → MatMul (Contrastive Head-style)

**Equation:** `bchw,bkc->bkhw`

**Example:** BNContrastiveHead in YOLO-Worldv2 (`/model.22/cv4.0/Einsum`)

**Meaning:**
- Input A: `[b, c, h, w]` — image features (spatial)
- Input B: `[b, k, c]` — text/class embeddings
- Output: `[b, k, h, w]` — per-pixel class scores

**Replacement:**
```python
# Original: x = torch.einsum("bchw,bkc->bkhw", x, w)
#
# Step-by-step decomposition:
# 1. x:     [b, c, h, w] -> permute(0,2,3,1) -> [b, h, w, c] -> reshape -> [b, h*w, c]
# 2. w:     [b, k, c]    -> transpose(1,2)   -> [b, c, k]
# 3. matmul: [b, h*w, c] @ [b, c, k] -> [b, h*w, k]
# 4. reshape: [b, h*w, k] -> permute(0,2,1) -> [b, k, h*w] -> reshape -> [b, k, h, w]

bs, c, h, w_dim = x.shape
x_r = x.permute(0, 2, 3, 1).reshape(bs, h * w_dim, c)
w_r = w.transpose(1, 2)  # [b, c, k]
out = torch.matmul(x_r, w_r)  # [b, h*w, k]
out = out.permute(0, 2, 1).reshape(bs, w.shape[1], h, w_dim)
```

**Operators used:** `Permute`, `Reshape`, `Transpose`, `MatMul` — all QNN-compatible ✅

**Why:** The Einsum computes a dot product between each spatial location and each class embedding — exactly a batched MatMul once spatial dims are flattened.

---

#### Pattern C: Simple Batched MatMul

**Equation:** `bij,bjk->bik`

**Replacement:**
```python
# Original: out = torch.einsum("bij,bjk->bik", A, B)
# Direct replacement:
out = torch.matmul(A, B)
```

---

#### Pattern D: Multi-Batch Dimensions

**Equation:** `bhij,bhjk->bhik`

**Replacement:**
```python
# Original: out = torch.einsum("bhij,bhjk->bhik", A, B)
# Decomposition:
# A: [b, h, i, j], B: [b, h, j, k]
# Merge batch dims: [b*h, i, j] @ [b*h, j, k] -> [b*h, i, k] -> reshape -> [b, h, i, k]
b, h, i, j = A.shape
_, _, _, k = B.shape
A_r = A.reshape(b * h, i, j)
B_r = B.reshape(b * h, j, k)
out = torch.matmul(A_r, B_r).reshape(b, h, i, k)
```

---

#### General Einsum Decomposition Algorithm

For arbitrary Einsum equations, follow this systematic approach:

1. **Identify shared indices** (appear in both inputs but not output) → these are **reduced** dimensions
2. **Identify batch indices** (appear in both inputs AND output) → these stay as batch dims
3. **Identify output-only indices** → these come from one input each
4. **Reshape** to merge batch dims into one, merge reduced dims into one
5. **MatMul** on the merged tensors
6. **Reshape** output back to original batch structure

**Example walkthrough:** `abcde,afgc->abgde`
- Shared (reduced): `c` (appears in both, not in output)
- Batch: `a` (in both and output)
- From input 1: `b`, `d`, `e` (only in first input and output)
- From input 2: `f`, `g` (`f` reduced, `g` in output)
- Decomposition:
  ```python
  # A: [a, b, c, d, e] -> reshape to [a, b*d*e, c]
  # B: [a, f, g, c]    -> reshape to [a, c, f*g]
  # MatMul: [a, b*d*e, c] @ [a, c, f*g] -> [a, b*d*e, f*g]
  # Reshape: [a, b, d, e, f, g] -> permute/reshape -> [a, b, g, d, e]
  ```

---

#### Einsum Patch Template (In-Memory PyTorch Patch)

```python
import torch
import torch.nn as nn

def patch_einsum_to_matmul_forward(self, x: torch.Tensor, guide: torch.Tensor) -> torch.Tensor:
    """
    Replace Einsum with MatMul for QNN compatibility.
    Adapt dimensions to match your specific equation.
    
    For equation "bmchw,bnmc->bmhwn":
    - x: [b, m, c, h, w]
    - guide: [b, n, m, c]
    - output: [b, m, h, w, n]
    """
    bs = x.shape[0]
    nh = self.nh  # number of heads (m dimension)
    hc = self.hc  # head channels (c dimension)
    
    h, w = x.shape[-2:]
    
    # Reshape for matmul
    embed_r = x.permute(0, 1, 3, 4, 2).reshape(bs * nh, h * w, hc)
    guide_r = guide.permute(0, 2, 3, 1).reshape(bs * nh, hc, guide.shape[1])
    
    # MatMul
    out = torch.matmul(embed_r, guide_r)
    
    # Reshape back
    return out.view(bs, nh, h, w, guide.shape[1])


# Apply patch to all instances of the target module
def patch_model_einsum(model, target_module_class):
    """Replace forward method for all instances of target_module_class."""
    for name, module in model.named_modules():
        if isinstance(module, target_module_class):
            print(f"[PATCH] Replacing Einsum in: {name}")
            module.forward = patch_einsum_to_matmul_forward.__get__(module, target_module_class)
    return model
```

---

#### Einsum Validation Checklist

After patching Einsum, verify:

| Check | Command | Pass Criteria |
|-------|---------|---------------|
| ONNX checker | `onnx.checker.check_model()` | No exceptions |
| Dry-run | `qnn-onnx-converter --dry_run` | No "Einsum" in unsupported list |
| Numerical parity | Compare with original on test input | Cosine ≥ 0.99 |
| Output shape | `original.shape == patched.shape` | Exact match |
| Class scores | Check all class channels (not just top-1) | All within tolerance |

> ⚠️ Einsum patches can silently change numerical behavior if dimensions are misaligned. Always validate **all output channels** (not just top-1).

### High-Rank Elementwise Unary: Controlled Rank Lowering

Some HTP backend kernels have restrictions or less favorable lowering for tensors
above rank 4. A rank-5 tensor is therefore a useful diagnostic signal when the
converter or context generator reports an op-validation error, but **there is no
universal HTP rule that every rank greater than 4 fails or that rank 4 is always
faster**. Support and performance are operator-, SDK-, shape-, and graph-
specific. Treat rank 4 as the first candidate to test, not as a guaranteed
hardware limit.

This pattern is allowed only for a specific failing **elementwise unary** node:

```text
original tensor
  -> Reshape to a lower rank (prefer rank 4 when it preserves the proof)
  -> the same unary operator
  -> Reshape back to the original shape and tensor name
```

#### Preconditions

All of the following must be true before applying the pattern:

- The failing node and its exact input/output shapes are identified from the
  converter or HTP context log; do not rewrite every high-rank node preemptively.
- The operator is strictly per-element and has no axis, broadcast, reduction,
  layout, or index semantics. Typical candidates include `Neg`, `Abs`, and
  `Exp`; each candidate still requires independent validation.
- Shapes are static for the patched path, the element count and dtype are
  unchanged, and ONNX reshape order preserves the element-to-element mapping.
- The lower-rank tensor does not escape the local wrapper. Restore the original
  shape and original output tensor name before any shape-sensitive consumer.
- The proposed rank is selected by evidence: try rank 4 first when removing a
  redundant singleton dimension is sufficient; use rank 3 or lower only when
  rank 4 is rejected or a measured backend result justifies it.

The rank-4 preference is a performance and compatibility heuristic. Some HTP
implementations are optimized around rank-4 layouts, while rank greater than 4
may cause backend validation failures or implicit layout/reformat work. Neither
effect is guaranteed, so a rank-4 candidate must be compiled and benchmarked on
the target device. A rank-3 implementation that passes functional validation
is not automatically faster than rank 4.

#### Do not use this as a whole-subgraph rewrite

Do **not** change arbitrary `Unsqueeze`/`Squeeze` axes and assume that all
downstream operators remain equivalent. A rank change is visible to every
consumer and can change the meaning of:

- `Softmax`, `Reduce*`, `Transpose`, and `Concat` axes;
- `MatMul` batch and matrix dimensions;
- `Expand`, `Add`, `Mul`, and `Where` broadcast alignment;
- `Gather`, `Slice`, and `ScatterND` axes or index shapes;
- `Reshape` target shapes and any shape tensors.

These operators require a separate, operator-specific equivalence proof. They
must not be included in this unary pattern merely because their tensors contain
singleton dimensions. In ONNX opset 13 and later, `Squeeze`/`Unsqueeze` axes
are normally tensor inputs rather than node attributes; update all dependent
shape/axis inputs only in a separately validated rewrite.

#### Mandatory validation gates

For every rank-lowering patch, record the original and candidate ranks and run:

1. `onnx.checker.check_model()` and shape/type validation;
2. ONNX CPU parity on the patched node, its immediate consumers, and model
   outputs (`max_abs`, MAE, cosine, and SNR where applicable);
3. QNN converter dry-run and actual FP conversion;
4. HTP context-binary generation with the intended SoC/DSP configuration;
5. real target HTP inference through the project `qai` wrapper;
6. multi-step/stateful decoder or task-output validation when the node is inside
   a recurrent or cache path;
7. target profiling before accepting a performance claim.

If rank 4 passes compilation but is slower, keep the measured faster candidate
only when its numerical and runtime validation also passes. If rank 4 fails,
try rank 3 only for a proven elementwise unary operator. Do not lower rank
further without a new proof and fresh validation.

---

### Static `Trilu`: Restricted Causal-Mask Replacement

QAIRT/QNN versions may accept an ONNX graph containing `Trilu` during export or
inspection but fail conversion because no `onnx_trilu` translation is
registered. This is a conversion blocker, not proof that the triangular
operation is mathematically unnecessary. Replace `Trilu` only when its complete
static contract is known and an equivalent supported graph can be proven.

#### Required analysis

For every candidate node, record and verify:

- the last-two-dimension matrix shape of the input;
- `upper` (lower versus upper triangle);
- the scalar `k`/`diagonal` input or default value;
- whether the shape and `k` are static for the deployed graph;
- whether the input is already structurally zero in the region that `Trilu`
  would remove.

Do not infer equivalence from the operator name or from a single observed input.
The triangular mask acts on the last two dimensions, and its effect changes
with matrix shape, `upper`, and `k`.

#### Allowed replacement patterns

1. **Identity** — allowed only when the exact triangular mask is all ones for
   the static matrix shape and `upper`/`k`, or when the input is independently
   proven to be zero in every element that the triangular operation would
   suppress. A fixed `1x1` lower-triangular `k=0` case is one example; this is
   not valid for a general multi-token causal matrix.
2. **Static mask** — create the exact lower or upper triangular mask and apply
   it with supported operations. The mask shape must broadcast exactly against
   the input, including batch/head dimensions. Prefer a `Where(mask, data,
   zero)` form when zeroing arbitrary floating-point data; `Mul(data, mask)` is
   equivalent only when dtype and finite-value assumptions make `0 * data`
   identical to the `Trilu` zeroing semantics.
3. **Export-time equivalent** — when the source wrapper is available, emit a
   fixed mask or an explicitly unrolled causal/recurrent computation during
   export instead of producing `Trilu`. The same proof and validation gates
   still apply.

#### Prohibited automatic rewrites

- Do not replace a multi-token or dynamic `Trilu` with `Identity` merely because
  the operator is unsupported.
- Do not ignore a nonzero or dynamic `k`/`diagonal` value.
- Do not change lower to upper, or vice versa, without proving the mask is the
  same for the deployed inputs.
- Do not insert a static mask with guessed broadcasting or reshape dimensions.
- Do not claim a patch is complete because ONNX checker passes; converter and
  target runtime semantics are still required.

If the replacement would expose future tokens, remove required causal masking,
or otherwise change the model result, this is **B4** and execution must stop
for user approval. If no supported, semantically equivalent replacement can be
identified for a dynamic or otherwise unproven `Trilu`, this is **B7** and must
be escalated with the node contract and attempted patterns.

#### Mandatory validation gates

For a static `Trilu` replacement, run all of the following:

1. `onnx.checker.check_model()` and static shape/type validation;
2. original-versus-patched ONNX CPU comparison on inputs that exercise both
   retained and suppressed triangle elements, including boundary `k` values;
3. compare the patched node, immediate consumers, model outputs, and task/token
   results using `max_abs`, MAE, cosine, and SNR where applicable;
4. QNN converter dry-run and actual conversion;
5. HTP context-binary generation with the intended SoC/DSP configuration;
6. real target inference through the project `qai` wrapper;
7. multi-token or multi-step validation whenever the graph is used for causal
   attention, recurrent state, or cache decode.

Only after all gates pass may the replacement be recorded as a resolved
operator patch. A later unrelated conversion or broadcast failure must remain
an open issue; it must not be attributed to `Trilu` without node-level evidence.
---

### ScatterND Operator

| Error | Index Pattern | Action | Success Rate |
|-------|--------------|--------|-------------|
| `unsupported` | Non-overlapping indices | Replace with: `Gather` old values → `Where` mask → `Add` updates | ★★★★ |
| `unsupported` | Overlapping indices | Requires loop or custom op — escalate B7 | ★ |

---

### GridSample Operator

| Error | Mode | Action | Success Rate |
|-------|------|--------|-------------|
| `unsupported` | Bilinear | Replace with: AffineGrid generator + Resize(bilinear) | ★★ |
| `unsupported` | Nearest/Bicubic | Complex decomposition — consider model architecture change | ★ |

---

### MaxPool Operator

| Error | Context | Action | Success Rate |
|-------|---------|--------|-------------|
| `MaxPool: unsupported version` / `dilations: unsupported in Converter` | Any MaxPool2d (even with dilation=1) | **This is a WARNING, not a blocking error.** Conversion succeeds (exit code 0). Do NOT patch. | ★★★★★ |
| `MaxPool: unsupported version` | dilation > 1 | May fail actual conversion. Test with actual conversion, not just dry-run. If it fails, replace with Slice+Stack+Max pattern. | ★★★ |

**Critical:** Dry-run flags this as WARNING only — actual conversion succeeds (exit 0). PyTorch always exports `dilations=[1,1]`+`ceil_mode=0`. **Proceed with conversion; do NOT patch unless actual conversion fails.**

**Patch MaxPool2d only if actual conversion fails** (rare). Use `Slice + Stack + ReduceMax`:
```python
# Only use if actual conversion fails, not for dry-run warnings
class QNNMaxPool(nn.Module):
    def __init__(self, kernel_size, stride=1, padding=0):
        super().__init__()
        self.k, self.s, self.p = kernel_size, stride, padding
    
    def forward(self, x):
        if self.p > 0:
            x = F.pad(x, [self.p]*4, value=float('-inf'))
        # 25 slices (5x5 kernel) + stack + max
        slices = []
        for di in range(self.k):
            for dj in range(self.k):
                s = x[:, :, di:di+x.shape[2]-self.k+1, dj:dj+x.shape[3]-self.k+1]
                slices.append(s)
        return torch.stack(slices, dim=2).max(dim=2)[0]
```
> ⚠️ **Warning:** This replacement increases model size significantly (e.g., +3.5 MB for YOLO-World SPPF) and may introduce FP16 precision loss in low-confidence class channels. Only use if absolutely necessary.

---

### Generic Unsupported Operator

| Error | Known Replacement? | Action |
|-------|-------------------|--------|
| Any operator not in table above | Yes — search references | Apply documented replacement pattern |
| Any operator not in table above | No known pattern exists | **Escalate as Blocking Condition B7** — document operator name, input types, and attempted approaches |

---

## Escalation Policy

Stop patching and escalate when ANY condition is met:

| Condition | Code | Evidence Required | Action |
|-----------|------|-------------------|--------|
| No replacement pattern exists | **B7** | Operator name, input types, literature search results | Document and escalate to user |
| Patch changes model semantics | **B4** | Description of semantic change, accuracy impact | Describe change, await user approval |
| 7+ iterations with same ops failing | **B3** | List of attempted patches, dry-run logs, ONNX snapshot | Escalate, consider alternative flow |

**Progress Assessment (at iteration 5+):**
- Resolving ops faster than discovering new ones? → Continue
- New ops appearing faster than resolved? → Escalate early

---

## ⚠️ CRITICAL: Never Use CPU Runtime as Workaround

**When context binary generation fails due to unsupported operators:**

| ❌ Not Allowed | ✅ Required |
|----------------|-------------|
| CPU fallback for unsupported operators | Patch operators for HTP/DSP compatibility |
| `QnnCpu.dll` context binary as solution | HTP-compatible operator decomposition |
| Skip patching and run on CPU only | Model must run on target accelerator (HTP/DSP) |

**Context binary generation MUST succeed on HTP.** CPU fallback (`QnnCpu.dll`) is NEVER acceptable — defeats QNN/SNPE purpose. If unable to patch for HTP → escalate B7.

---

## When to Patch

Patch when operator-related failures occur at **any pipeline stage**:

| Stage | Symptom | Action |
|-------|---------|--------|
| **ONNX Export** | Export fails or produces invalid graph | Patch before `torch.onnx.export()` |
| **Converter Dry-Run** | `qnn-onnx-converter --dry_run` flags unsupported op | Patch before conversion |
| **FP Conversion** | Conversion fails with "Unsupported operator" error | Patch ONNX, re-export, re-convert |
| **Context Binary** | HTP compilation fails (e.g., `QnnHtp.dll` error) | Patch ONNX, regenerate context binary |
| **Inference** | Runtime crash or incorrect output on target device | Patch ONNX, rebuild all artifacts |

Common ops needing patches: `Einsum`, `GridSample`, `ScatterND`, `Mod`, `Floor`, `Transpose`, `Ceil`. Consult QNN/SNPE docs for equivalent decompositions using supported base ops.

---

## Integration with Agent Workflow

| Agent Phase | Patching Action |
|-------------|-----------------|
| **Model Export Agent** (Phase 1) | Apply in-memory patches before `torch.onnx.export()` |
| **Model Inspector Agent** (Phase 2) | Verify patched model via dry-run; if issues remain → loop back |

| Mode | Patching Behavior |
|------|-------------------|
| `batch` | Apply patches autonomously; log in `plan.md` Issue Log |
| `interactive` | Ask confirmation before applying, especially if semantics may change |

**B4:** Patch changes model semantics → **stop and ask user** regardless of mode. Track `PATCH_NEEDED`/`PATCH_OPS`/`PATCH_ITERATIONS` in the `plan.md` **Operator Patching State** block, and add one row per attempt to its Iteration Log.

---

## Approach Selection Decision Tree

**Use this decision tree to select the correct patching approach:**

```
Step 1: Can you modify the PyTorch export code?
├─ YES → Use Approach 1 (Custom Symbolic Handlers)
│   ├─ Best for: torch.mod, torch.einsum, custom aten ops
│   ├─ Register before: torch.onnx.export()
│   └─ Success rate: Highest (clean graph structure)
│
└─ NO → Go to Step 2

Step 2: Is the unsupported op a known PyTorch module?
├─ YES → Use Approach 2 (Module Replacement)
│   ├─ Best for: Replaceable nn.Module instances
│   ├─ Patch: module.forward() in-memory
│   └─ Success rate: High (direct control)
│
└─ NO → Use Approach 3 (ONNX Surgery)
    ├─ Last resort: Direct ONNX graph modification
    ├─ Risk: Topological sort issues, numerical drift
    ├─ Check transformation lineage before rewriting generated nodes
    ├─ Reject duplicate semantic rewrites and non-idempotent passes
    ├─ First measure graph growth and rewrite fan-out
    ├─ Stop if growth is unexplained or resource-bounded validation fails
    └─ Success rate: Variable (depends on graph complexity)
```

**Key Principle**: Always prefer **Approach 1** when possible — it's cleaner and more reliable than post-export patching.

---

## Patching Principles

- ✅ **Patch in-memory only** — modify the model instance, never library source code (breaks reproducibility / version conflicts).
- ✅ **Validate after every patch** — numerical comparison vs original (see [Validation](#validation)); a passing dry-run alone is not enough.
- ✅ **Use supported operators** — build replacements from `MatMul`, `Reshape`, `Transpose`, `Concat`, etc.
- ✅ **Inspect first, patch second** — run dry-run to identify the exact unsupported ops; don't rewrite the model from scratch.
- ✅ **Measure ONNX surgery growth** — record nodes, initializers, ONNX bytes, external-data bytes, and rewrite fan-out before and after each pass.
- ✅ **Record transformation lineage** — identify whether each node was produced by PyTorch export, ONNX surgery, or QAIRT transformation.
- ✅ **Make rewrites idempotent** — a second run must not rewrite the output of the first run again.
- ✅ **Reuse constants and indices** — identical Gather index tensors must be shared instead of created once per node.
- ✅ **Prefer PyTorch-level surgery** for high fan-out or semantic rewrites; it usually preserves sharing and avoids graph multiplication.
- ✅ **Use a bounded converter/libgen gate** before applying a high fan-out rewrite to every layer or component.
- ❌ **Don't over-patch** — if dry-run passes, stop. Unnecessary patches introduce numerical drift risk.
- ❌ **Don't treat a response file as a graph-size fix** — it can solve `Argument list too long`, but not graph memory, compile time, or generated-artifact growth.
- ❌ **Don't blanket-rewrite QAIRT-generated MHA2SHA nodes** without proving that the converter requires the rewrite.
- ❌ **Don't read all source code** — you only need to identify and patch the unsupported ops, not understand the full model.

---

## Patching Template

> **Approach 1 (PyTorch):** Run dry-run → `named_modules()` → patch only failing layers → re-run dry-run → stop if passes.
> ```python
> for name, module in model.named_modules():
>     print(f"{name}: {type(module).__name__}")
> ```

> **Approach 2 (ONNX Surgery):** When no PyTorch source available:
> ```python
> import onnx
> model = onnx.load("model.onnx")
> op_types = set(node.op_type for node in model.graph.node)
> print("Operators:", sorted(op_types))
> for node in model.graph.node:
>     if node.op_type == "Einsum":  # your unsupported op
>         print(f"Found {node.op_type} at: {node.name}")
> ```

Generic in-memory patch template (for specific replacements, derive from mathematical definition + supported ops):

```python
import torch
import types

def patch_model_for_qnn(model):
    """
    Replace unsupported operators with QNN-compatible equivalents.
    This modifies the model instance in-memory only — the installed 
    Python package remains unchanged.
    """
    
    def patched_forward(self, x):
        # Implementation using supported operators:
        # MatMul, Reshape, Transpose, Concat, etc.
        # Ensure mathematical equivalence to original op
        return ...
    
    # Replace forward method for specific layer instances
    for name, module in model.named_modules():
        if isinstance(module, TargetLayerClass):
            print(f"[PATCH] Replacing forward in: {name}")
            module.forward = types.MethodType(patched_forward, module)
    
    return model

# Usage
model = load_original_model()
patched_model = patch_model_for_qnn(model)

torch.onnx.export(
    patched_model, 
    dummy_input, 
    "model.onnx",
    opset_version=13,  # Use 13-17 for QNN compatibility
    input_names=["input"],
    output_names=["output"]
)
```

---

## Validation

**Validation is mandatory after patching.** AI-generated or manual patches can introduce:
- Off-by-one errors
- Axis misalignments  
- Numerical instability

### 1. Numerical Validation

```python
import numpy as np
import onnxruntime as ort

# ✅ Allowed use of onnxruntime in this skill: CPUExecutionProvider for ONNX numerical comparison before/after a patch
# Run both models on identical preprocessed input
original_output = original_model(input_data)

onnx_session = ort.InferenceSession("model.onnx", providers=["CPUExecutionProvider"])
onnx_output = onnx_session.run(None, {"input": input_data})

# Compare outputs
mse = np.mean((original_output - onnx_output) ** 2)
cosine_sim = np.dot(original_output.flatten(), onnx_output.flatten()) / (
    np.linalg.norm(original_output.flatten()) * np.linalg.norm(onnx_output.flatten())
)

print(f"MSE: {mse:.6f}")
print(f"Cosine Similarity: {cosine_sim:.4f}")
```

**Acceptable thresholds:**

| Metric | FP16/FP32 | INT8/A16W8 |
|--------|-----------|------------|
| Cosine Similarity | ≥ 0.99 | ≥ 0.95 |
| MSE | < 1e-4 (task-dependent) | task-dependent |

> ⚠️ **Confirm with user** if numerical error is acceptable for their use case.

For vision tasks: compare annotated outputs visually + numerically. Identical bounding boxes/labels/scores = safe.
---

## Post-Patch Validation — Mandatory Gates

**After EACH patch, run all gates sequentially:**

### Gate 1: ONNX Structural Validity
```bash
python -c "import onnx; onnx.checker.check_model('model_patched.onnx')"
```
Pass: no exceptions. Fail → fix graph structure.

---

### Gate 2: Converter Compatibility

```bash
# QNN Flow
{QAIRT_ROOT}/bin/{HOST_ARCH}/qnn-onnx-converter --input_network model_patched.onnx --dry_run

# SNPE Flow  
{QAIRT_ROOT}/bin/{HOST_ARCH}/qairt-converter --input_network model_patched.onnx --dry_run
```

Pass: "Model ops…evaluated", no "unsupported operator" errors. Fail → identify new unsupported ops, return to patching.

---

### Gate 3: Numerical Sanity (if baseline available)

Run original and patched ONNX with the **same input**, compare outputs (cosine + max/mean abs diff). Copy-and-run script:

```python
import numpy as np
import onnxruntime as ort

# ✅ Allowed use of onnxruntime in this skill: CPUExecutionProvider for ONNX numerical comparison before/after a patch
# Load both models (original = pre-patch ONNX; patched = output of your patch)
orig    = ort.InferenceSession("original.onnx", providers=["CPUExecutionProvider"])
patched = ort.InferenceSession("patched.onnx",  providers=["CPUExecutionProvider"])

# Same input for both ? random is fine for sanity; use real preprocessed data for accuracy check
input_name = orig.get_inputs()[0].name
input_data = np.random.randn(*orig.get_inputs()[0].shape).astype(np.float32)

out_orig  = orig.run(None, {input_name: input_data})
out_patch = patched.run(None, {input_name: input_data})

# Compare each output (handles multi-output models)
for i, (o, p) in enumerate(zip(out_orig, out_patch)):
    cos = np.dot(o.flatten(), p.flatten()) / (
        np.linalg.norm(o.flatten()) * np.linalg.norm(p.flatten())
    )
    max_diff  = np.abs(o - p).max()
    mean_diff = np.abs(o - p).mean()
    print(f"Output {i}: shape orig={o.shape} patched={p.shape}")
    print(f"  Cosine: {cos:.6f}   Max abs diff: {max_diff:.6e}   Mean abs diff: {mean_diff:.6e}")
    print(f"  {'PASS' if cos >= 0.99 else 'FAIL (threshold: 0.99)'}")
```

Pass: shapes match, cosine ≥ 0.95, no NaN/Inf. Fail → review patch numerical stability.

---

### Gate 4: Full Conversion (final iteration only)
```bash
python qai_convert_fp.py --onnx model_patched.onnx ...
```
Pass: `.bin`/`.cpp`/`.json` generated. Fail → review converter error logs.

---

### Decision Matrix

| Gate 1 | Gate 2 | Gate 3 | Gate 4 | Action |
|--------|--------|--------|--------|--------|
| ❌ | — | — | — | Invalid structure → check topo order, tensor names |
| ✅ | ❌ | — | — | More patching → check if Floor/Cast introduced unsupported ops |
| ✅ | ✅ | ❌ | — | Wrong pattern or type mismatch → try next pattern in Error→Action table |
| ✅ | ✅ | ✅ | ❌ | Type inference error → add `Add(0.0)` after Cast to break type chain |
| ✅ | ✅ | ✅ | ✅ | Done — proceed |

**Cosine interpretation:** ≥0.999 = correct; 0.99–0.999 = acceptable drift; 0.95–0.99 = investigate (OK for INT8); <0.95 = patch incorrect.

---

## Post-Patch Verification (Final)

After ALL patches: run converter dry-run → confirm zero unsupported ops → proceed to conversion. If ops remain → return to patching loop.
---

## Troubleshooting

| Issue | Stage | Possible Cause | Solution |
|-------|-------|---------------|----------|
| Patch doesn't apply | Export | Wrong layer type | Use `print(type(module))` to debug |
| Output mismatch | Validation | Incorrect replacement logic | Verify mathematical equivalence |
| ONNX export fails | Export | Patch breaks graph | Check tensor shapes and dtypes |
| Conversion fails | Conversion | Unsupported op remains | Run dry-run, identify remaining ops |
| Context binary fails | Context Bin | HTP incompatibility | Patch ONNX, rebuild all artifacts |
| Inference crashes | Runtime | Op not supported on target | Verify patch, rebuild, retest |
| Output differs on device | Runtime | Precision or axis issue | Check preprocessing, validate on target |
| Dry-run still flags ops | Conversion | Patch incomplete | Re-inspect ONNX, identify remaining unsupported ops |
| Patch not logged | Batch mode | Forgot to record decision | Log in `plan.md` Issue Log before proceeding |

---

## References

- Escalation criteria: SKILL.md § Blocking Conditions (B3/B4/B7)
- [`qnn_conversion.md`](qnn_conversion.md) | [`snpe_conversion.md`](snpe_conversion.md) | [`troubleshooting.md`](troubleshooting.md)

---

## Pattern Documentation Template

For new patterns: document applicability, structure, I/O preservation, limitations, validation checklist, and example code.
