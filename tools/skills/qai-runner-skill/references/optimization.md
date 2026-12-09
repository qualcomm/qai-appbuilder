# AIPC Optimization Guidelines

This document is the optimization procedure for models deployed through the
AIPC route: `scripts/qai` -> `onnxwrapper.py` -> qai_appbuilder `QNNContext`
running a QNN HTP context binary on the target. It covers how to measure, how
to diagnose, which levers to try, and which levers are already known to be
neutral.

Rules that apply to every section:

- **Acceptance uses the wrapper.** Latency/FPS decisions come from
  `scripts/qai` + `onnxwrapper.py` with profiling OFF. `qnn-net-run`,
  `qnn-profile-viewer` and linting are diagnostics only.
- **Every lever has a status.** `Verified` = measured on the AIPC route with
  evidence below. `No effect` = measured, no gain. `Unverified` = collected
  from documentation/other flows; treat as an experiment, never as a default.
- **Change one variable at a time** and keep each candidate artifact in its own
  directory (`qairt_profile_{variant}`), never overwrite the baseline.
- **The levers are experience, not a standard.** They record what was
  measured on a few models; they are neither complete nor guaranteed best.
  When the profile points elsewhere, try other approaches (another rewrite,
  op pattern, call pattern or runtime setting) and treat them like any
  `Unverified` lever: same gates, and user approval before changing the model.

Evidence and "reference" numbers below come from one example measurement
(a YOLO detector, W8A16, QNN context binary, one HTP SoC, wrapper
benchmark with `WARMUP=20`, `RUNS=200`). They show magnitudes and how to read
results; they are not expected gains or defaults for another model or SoC.
Re-measure every lever on the actual target.

## Optimization Loop

1. **Baseline.** Run the benchmark protocol below on the accepted artifact.
   Run it **twice** (separate processes) to measure the noise floor. Run-to-run
   drift of several percent is normal (reference: 16.93 -> 16.12 ms).
2. **Decompose latency** (basic profiling, see Diagnostics):
   `wrapper total = Python/wrapper + host/RPC overhead + HTP accelerator`.
   Optimize the largest term first. Reference split: wrapper 16.1 ms =
   ~1.7 ms wrapper/Python + ~0.7 ms net-run host + ~1.3 ms RPC + 12.5 ms
   accelerator — i.e. the accelerator dominated, so graph/compile levers matter
   more than runtime knobs. A second model (YOLOWorld v2) was host-bound:
   wrapper ~19 ms vs accelerator 4.7 ms; there, compile levers were neutral and
   the wrapper call path was the largest term.
3. **Locate hotspots** with linting (cycles, not times).
4. **Pick one lever** from the tables below, matching the hotspot.
5. **Re-measure** with the benchmark protocol and the accuracy gate.
6. **Accept** only when: gain > noise floor (repeat candidate and baseline at
   least twice, interleaved), p95 not worse, accuracy gate passes, and the
   end-to-end cost (including any CPU pre/post-processing change) is lower.
7. **Stop** when the remaining top op share is small and spread (no clear
   hotspot), the tested levers are inside the noise floor, or the remaining
   ideas require graph surgery that the user has not approved.
   A uniform profile alone is not a stop: first run the compute-bound check
   (Diagnostics). The SR reference (an FP16 super-resolution CNN, top op 3.2%)
   still gained 3.7% accelerator time from exact rewrites plus `P`.

Record for every run: SDK version, SoC / `soc_id` / `dsp_arch`, HTP config JSON,
context binary hash (`sha256sum`), call pattern, mean/p50/p95, accuracy result.

## Benchmark Protocol (wrapper, profiling OFF)

- Create the session once; report session creation and first-run time
  separately (reference: ~168 ms create, first run 18–24 ms vs 16 ms steady).
- Use two parameters, `WARMUP` and `RUNS` (defaults `WARMUP=5`, `RUNS=50`);
  report mean, std, p50, p95, max. Increase `RUNS` (e.g. 200) only when the
  candidate and baseline differ by less than ~2× the measured noise floor, or
  when p95 is the decision metric.
- Same input tensor for every run; check accuracy on the output of the timed
  session (cosine vs ONNX CPU reference + decoded task check, see
  `references/accuracy_checking.md`).
- **Use the application's real call cadence.** Idle gaps change latency:
  reference mean was 16.1 ms back-to-back, 16.7 ms with 50 ms gaps, 19.7 ms
  with 200 ms gaps (BURST vote). If the application runs at e.g. 10 FPS,
  benchmark with a matching sleep between calls in addition to back-to-back.
- Do not enable `SessionOptions.enable_profiling`, `--profiling_level`, or
  linting in the measurement run.
- Report profiling-ON numbers only as `Profiling run (diagnostic)`.

If a benchmark script for this protocol is not available in the workspace,
write it in the model's own project directory (not in the skill `scripts/`).

## Diagnostics

### Basic profiling: latency decomposition

Use `qnn-net-run` with the same context binary and `--profiling_level basic`,
then `qnn-profile-viewer`. Useful lines (per-inference averages):

- `NetRun` – total host-side time per inference.
- `RPC (execute) time` – host->DSP round trip.
- `QNN accelerator (execute) time` – time on HTP.
- `Accelerator (execute excluding wait) time`, `Number of HVX threads used`.

Derived: `rpc_overhead = RPC - accelerator`, `host_overhead = NetRun - RPC`.
Compare `NetRun` against the wrapper steady-state mean to estimate the
wrapper/Python overhead.

`qnn-net-run` options worth knowing: `--num_inferences N`, `--duration S`,
`--keep_num_outputs`, `--perf_profile` (overrides the
config file), `--shared_buffer`.

### Linting profiling: per-op cycles and parallelism

Linting works on the **deployment context binary**: the same `.bin` that the
wrapper loads, generated **without** profiling options. No
profiling-instrumented `.bin` is needed:

```bash
# on target
cat > lint.conf <<'EOF'
{"devices":[{"profiling_level":"linting","cores":[{"perf_profile":"burst"}]}]}
EOF
cat > lint_ext.json <<EOF
{"backend_extensions":{
  "shared_library_path":"$QAIRT_SDK_ROOT/lib/<target-arch>/libQnnHtpNetRunExtensions.so",
  "config_file_path":"lint.conf"}}
EOF
qnn-net-run --retrieve_context model.bin --backend libQnnHtp.so \
  --input_list input_list.txt --profiling_level backend \
  --config_file lint_ext.json --num_inferences "${LINT_RUNS:-5}" --output_dir lint
qnn-profile-viewer --input_log lint/qnn-profiling-data_0.log \
  --reader libQnnHtpProfilingReader.so --output lint_view.txt
```

Use the target-architecture extensions library (for example
`aarch64-oe-linux-gcc11.2` on Linux ARM targets), not the x86 one.

Reading rules:

- Linting inflates execution time ~10× (reference: accelerator 118 ms vs
  12.5 ms). **Use relative cycles only**, never linting times as latency.
- Discard the first (cold) execution: it includes VTCM acquire and HVX/HMX
  power-on (reference: 4.1 ms + 8.7 ms cold vs 0.2 ms + 0.1 ms warm).
- Sanity check: `sum(op cycles) / critical path cycles` should be ≈ 1
  (reference 0.99); if not, the parse or the stat selection is wrong.

Per-op derived metrics (from `Cycles`, `Wait (Scheduler)`, `Overlap`,
`Overlap (wait)`, `Resources`):

| Metric | Formula | Meaning |
|---|---|---|
| `op_share` | op cycles / critical path cycles | where time goes |
| `parallelism` | overlap / op cycles | how much the op overlaps others; low = serial bottleneck |
| `wait_ratio` | wait / op cycles | op blocked by scheduler/dependencies |
| `bg_wait_ratio` | overlap(wait) / wait | share of the wait in which other background ops run; ~100% = HTP still busy while waiting, ~0% = HTP idle while waiting |

Also aggregate cycles by op type and by `Resources` (HVX / HMX / DMA mix).

Hotspot triggers (starting points, calibrated on one CNN detector only):

- Single op `op_share > 30%` → op-level fix (patch/replace/tiling).
  The reference CNN did **not** trigger this: top op was 10.7%; profiles of
  conv detectors are usually distributed (Conv 58% total).
- Low parallelism ops with notable share (e.g. `>2%` share and `<30%`
  parallelism) → graph-level candidates. Reference: DFL head
  `Reshape` 4.9% at 15% parallelism, DFL `Softmax` nontrivial 1.6% at 0%.
  Fixing it gave −0.9% accelerator time (see "Graph-level rewrite results").
- Layout/dtype edge ops (`*_nhwc`, float→ufixed conversions) with combined
  share `> 3%` → try `--preserve-io-mode none` (reference: ~3.4–5%).
- Many ops with `wait_ratio > 5%` without a single dominant op → usually
  not actionable by config; do not chase it.

### Compile-time estimate and compute-bound check

`qnn-context-binary-generator --profiling_level basic` (read with
`qnn-profile-viewer --reader libQnnHtpProfilingReader.so`) reports simulated
cycles and Input/Intermediate Fill/Spill bytes without a device run. Use it to
screen compile-time and graph candidates; it ranked them correctly in the SR
reference (simulated vs measured within ~2%). Deploy only with the normal,
non-profiling binary.

Compute-bound check: model MACs / (accelerator time × clock) versus the peak
measured with a small conv-chain microbenchmark at the same precision and
channel width; DDR bytes (fill + spill + I/O) / accelerator time versus the
platform bandwidth. SR reference: 95% of the measured FP16 conv peak and
~3 GB/s DDR, so it was compute-bound; cutting spill/fill 4× gave <1%.
When a model is close to its measured peak and far below the bandwidth,
VTCM and spill/fill levers will not help; try `P`, exact graph reductions, or
(with user approval) a lower precision.

For wrapper-side profiling and fallback profile readers, see
`references/profiling.md`.

## Lever Table: Context-Binary (compile-time) Levers

Every compile-time lever is a field of the HTP config JSON, which the context
binary generator receives through a backend-extensions JSON (`--config_file`).
Put every field (including `O`, `vtcm_mb`, `soc_id`, `dsp_arch`) in the HTP
config so the full target setting is recorded in one file.

HTP config template (graphs and devices are **arrays**):

```json
{
  "graphs":  [{"graph_names": ["<graph_name>"], "O": 3, "vtcm_mb": 0}],
  "devices": [{"soc_id": <SOC_ID>, "dsp_arch": "<DSP_ARCH>"}]
}
```

```json
{"backend_extensions": {
  "shared_library_path": "<QAIRT_SDK_ROOT>/lib/x86_64-linux-clang/libQnnHtpNetRunExtensions.so",
  "config_file_path": "<path>/htp_config.json"}}
```

Context generation is deterministic: regenerating with the same config gave a
bit-identical binary. Use `sha256sum` to confirm a knob actually changed the
binary before benchmarking it.

| Lever | Status | Evidence (wrapper mean, baseline 16.1–16.9 ms) | Guidance |
|---|---|---|---|
| `O=3` | Verified (best) | O=2: 17.47 ms; O=1: 31.05 ms | Keep 3. Valid values are 2/3; SDK default is 2; 1 is internal-only. |
| `vtcm_mb` | Verified (neutral here) | vtcm 0 (= SoC max) 16.08 vs fixed value equal to the SoC max 16.12 — same budget | Performance sweep; see "VTCM performance sweep" below. |
| `hvx_threads` | No effect / worse | 2: 22.15 ms; 6: 17.43 ms | Leave default (4 for offline prepare). |
| `dlbc` | No effect | 17.34 ms | Offline-only; not supported with weight sharing or spill-fill sharing. Try only for large weight-bound models. |
| `fp16_relaxed_precision` | No effect | bit-identical binary for quantized model | Deprecated since 2.35. Do not use. |
| `cores.perf_profile` / `rpc_*` in the generation config | No effect on binary | bit-identical binary | Runtime-only fields; they do nothing at generation time. |
| `finalize_config.P` (`"graphs":[{..., "O":3, "finalize_config":{"P":n}}]`) | Verified (small gain, SR reference) | SR reference: P13/P6 −1.0%, P2/P17 −0.4…−0.6% accelerator; P19 +18% simulated | O=3 only; bit-exact output. The best value is model-specific: sweep all documented valid values with the compile-time estimate, then measure the best few on the target. |
| `num_cores`, `slc_alloc_enable`, `dlbc_weights` | No effect / unsupported (SR reference) | multi-core: ctxgen err 1002 on a one-core-per-NSP SoC; others same estimate | Do not sweep by default. |
| Generation time | — | O1 0.9 s, O2 2.2 s, O3 3–5 s | Not a reason to lower O. |

No compile-time knob changed numerics in the reference run (cosine 0.99610 for
every variant, identical decoded classes). Still run the accuracy gate on every
candidate.

### VTCM performance sweep

Separate from deployment (which needs one workable value). Candidates: SoC
maximum (`0`), then `max/2`, ...; skip values that failed in deployment, and
test `0` and a fixed value equal to the SoC maximum only once. Worth it when
linting shows high spill/fill or for large models; a larger budget is not
always faster. Each candidate costs generation + deploy + benchmark: estimate
the total first, and if it is long (LLMs, multi-split models, or more than
~10 minutes), report the estimate and ask the user before sweeping.

## Lever Table: Runtime Levers

| Lever | Status | Evidence | Guidance |
|---|---|---|---|
| Wrapper `QAI_QNN_PERF_PROFILE` | Verified (platform-dependent) | back-to-back: BURST 16.12 vs no-vote 16.41; 50 ms gaps: 16.73 vs 17.84; 200 ms gaps: 19.72 vs 18.23 | Wrapper only distinguishes `BURST` (global vote, ref-counted) from anything else (no vote). Benchmark both at the real call cadence; keep `BURST` unless no-vote is measurably better or power matters. The vote is held once per session. SR reference (accelerator-bound): BURST 104.8 vs no-vote 171 ms back-to-back. |
| `qnn-net-run --perf_profile` (`burst`, `high_performance`, `balanced`, `power_saver`, `extreme_power_saver`) | No effect (diagnostic) | accelerator 12.49–12.55 ms for all | Sustained-load latency did not change in the reference run. Platform-dependent; measure on the target, do not assume a gain. `llm_decode_*` modes are for V79+ only. |
| `--shared_buffer` (zero-copy I/O) | Verified in qnn-net-run only | NetRun 14.14 vs 14.69 ms (−4%), RPC/accelerator unchanged | Saves host copy time. The wrapper path does not expose it today. |
| `rpc_control_latency`, `rpc_polling_time` | Unverified | — | Runtime `cores` fields; not reachable through the wrapper today. |
| Multiple NSPs (`MultiDeviceSession(model, [0, 1]).run_many`) | Verified (SR reference) | 154-tile picture: 16.5 s on one NSP vs 8.5 s on two; bit-identical output | Optional, off by default. Helps only with several independent inputs (tiles, frames); one inference still runs on one NSP. One process per device: qai_appbuilder states that concurrent `Inference()` on two `QNNContext`s in one process is unsupported, and versions before 2.50 also hold the GIL during inference (two threads ran serially). `QNNContextProc` ignores `deviceID`, so it cannot select the second NSP. |
| Session reuse | Verified | create ~168 ms, first run +2–8 ms | Create once, warm up, then serve. Never create a session per request. |

## Lever Table: Graph-level Levers

These change the model or conversion and need the full accuracy gate. The
rows are patterns found on a few models, not a complete list; look for the
same kind of pattern in the current profile.

| Lever | Status | Trigger | Where |
|---|---|---|---|
| `--preserve-io-mode none` (I/O layout/dtype) | Verified | edge `*_nhwc` / conversion ops > ~3% share | Section below |
| Quantized I/O (feed uint8/uint16 directly) | Unverified | float→ufixed conversion visible in linting | Needs pre/post-processing changes; include CPU cost |
| Keep the widest dimension last; remove a Transpose/Reshape that forces a narrow last axis | Verified (example: YOLO DFL head; real, below wrapper noise) | low-parallelism Reshape/Transpose/Softmax | See "Graph-level rewrite results" below |
| Moving a small dimension to the last axis (example: detection head `[1,C,N]` → `[1,N,C]`) | Verified: **worse** | — | Avoid when the new last dimension is small; see below |
| Divide → multiply by reciprocal | Unverified alone (tested only together with the DFL rewrite) | `Div` ops in profile | `references/operator_patching.md` |
| Fold constant scale/bias ops (`Mul`, `Add`, residual `Add`) into the adjacent conv/matmul weights | Verified (example: SR CNN, exact; accelerator −1.6%) | many small elementwise ops next to convs | Keep it exact; check ONNX CPU parity (FP32 rounding-level differences only) |
| Replace an op pattern with an exactly equivalent form that moves less data or does fewer MACs | Verified (example: SR CNN, nearest ×2 upsample + 3×3 conv → four 2×2 phase convs + `DepthToSpace`; accelerator −1.3%) | the pattern is among the top ops | Not every equivalent form is faster (a single 3×3 conv to 4C + `DepthToSpace` was worse); measure each |
| `relu` instead of `prelu`/`leakyrelu` | Unverified (SDK recommendation); changes the model | activation ops with high share | Only with retraining/user approval |
| Precision ladder A8 → A16 → FP16 | Unverified for speed | accuracy margin available | `references/model_quantization.md` |

Corrected SDK facts (checked against the QAIRT docs; overrides older notes):

- HTP runs 8/16-bit quantized graphs **and** FP32 graphs executed with FP16
  math on supported SoCs; FP32 math itself is not supported. "HTP only accepts
  quantized models" is wrong.
- Reshape/Transpose are not free on HTP; prefer NHWC-friendly graphs.
- HTP config `graphs` and `devices` are arrays; `default` is a CLI-only
  `--perf_profile` value, not a config value.

### Graph-level rewrite results (reference)

Reference run (YOLOWorld v1 W8A16), I/O mode unchanged (same `--preserve_io` as the
baseline). Both rewrites kept accuracy (cosine 0.9961, top-1 and class set
unchanged). Accelerator time is from basic profiling, 200 inferences, 3
interleaved repeats each.

| Candidate | Head cycles (linting) | Accelerator ms | Wrapper mean ms (4×200 runs) | Result |
|---|---:|---:|---:|---|
| Baseline | 2.26 M (19.9%) | 12.53 | 16.08 | — |
| Channels-last head: `[1,8400,64]` box, `[1,8400,3]` cls, Softmax on last axis | 2.39 M (21.0%) | 12.62 (+0.7%) | — | Rejected |
| DFL only: drop `Transpose`, `Softmax(axis=2)` on `[1,4,16,8400]`, `Mul(arange)` + `ReduceSum`, `Div`→`Mul` | 1.92 M (17.1%) | 12.41 (−0.9%) | 16.06 (−0.1%) | Real on HTP, not visible end to end |

Lessons:

- **Keep the widest dimension last.** HTP vectorizes along the last
  dimension. In the channels-last head, `Sigmoid` on `[1,8400,3]` took 4.3% of
  the critical path (vs 0.6% on `[1,3,8400]`), and `Slice` / `MatMul` with last
  dimension 4 / 1 cost ~3% each. They cancelled the Softmax gain.
- Removing the Transpose in front of the DFL Softmax cut the head by 15% and
  also made the upstream `Reshape` cheaper (4.9% → 0.8%): the Transpose's
  layout requirement had been charged to that Reshape.
- A head that is ~20% of the critical path caps the end-to-end gain from
  head rewrites at a few percent. Check this bound before graph surgery.
- Judge small graph changes with basic-profiling accelerator time (repeat
  spread ±0.02 ms here), and accept them with the wrapper. A gain below the
  wrapper noise floor is recorded as "real but not end-to-end" and kept only if
  it costs nothing else (no I/O contract change, accuracy unchanged).

## `--preserve_io` Optimization Pass

> Scope: This layout optimization guidance is **QNN-only** (`FLOW=QNN`).
> It does **not** apply to SNPE/DLC conversion flow.

By default, QAIRT model conversion scripts often use `--preserve_io datatype` (or `--preserve_io layout`) to ensure the converted model's input and output tensors match the original ONNX model exactly. While this simplifies integration, it can introduce unnecessary conversion overhead at the edges of the model network.

### Performance Impact

Removing the `--preserve_io` flag allows the QNN compiler to use native network layouts (e.g., NHWC instead of NCHW) or data types without injecting extra reshape or cast operations at the inputs and outputs. 

In observed benchmarks (e.g., on HTP targets):
- **With `--preserve_io datatype`**: Baseline latency and cycles.
- **Without `--preserve_io` (`--preserve-io-mode none`)**: Can yield up to **~13% latency reduction** and **~23% cycle reduction**.
- **Important**: Layout optimization **must not** use `--preserve-io-mode layout` because it forces layout preservation and can block layout changes.

*Example observed delta:*
- *With preserve:* 25,620 µs | 20,523,379 cycles
- *Without preserve:* 22,240 µs | 15,735,938 cycles

### How to Apply

When converting your model in **QNN flow** using AIPC toolkit scripts (`qai_convert_fp.py`, `qai_convert_int.py`, or `qai_convert_aimet.py`), pass `--preserve-io-mode none` (or omit preserve-io flags entirely):

```bash
python scripts/qai_convert_fp.py \
  --onnx model.onnx \
  --preserve-io-mode none \
  ...
```

### Performance Check Policy (Mandatory)

For layout optimization comparisons (baseline preserve-io vs optimized none), performance validation must be run with profiling disabled.

- Do not enable `SessionOptions.enable_profiling` during latency/FPS comparison.
- Do not pass profiling options (for example `--profiling_level` / `--profiling_option`) in the measurement run.
- If profiling data is needed, collect it in a separate run after the no-profiling performance result is recorded.
- Report both values clearly:
  - `Performance run (profiling OFF)`: source of latency/FPS decision.
  - `Profiling run (profiling ON)`: diagnostic-only, not the primary performance KPI.

### ⚠️ Caveats and Integration Changes

When `--preserve_io` is disabled, the graph's input and output tensors may change:
1. **Layout Changes**: Tensors may shift from `NCHW` to `NHWC`.
2. **Datatype Changes**: Float inputs might be expected as quantized integers, or vice-versa.

**Action Required**:
- Re-run the Model Inspector (`qai_inspect_onnxio.py`) or check the generated `_net.json` / `.yaml` config to understand the new expected input/output shapes and types.
- You must update your preprocessing and postprocessing code to match these new layouts and datatypes. If the overhead of doing this reshaping/casting on the CPU is larger than the QNN edge overhead, keeping `--preserve_io` might actually be better for end-to-end latency. 
- Always profile end-to-end to verify that the optimization provides a net benefit for your specific application.

## Recommended: Persist layout-permute metadata in YAML

For models converted with layout optimization (`--preserve-io-mode none`), the runtime wrapper should know how to map tensors between ONNX space and compiled QNN space.

Use your IO YAML (loaded by `QAI_IO_CONFIG`) and add a `layout_qairt_none_convert` section:

```yaml
inputs:
  - name: images
    dtype: float32
outputs:
  - name: output0
    dtype: float32

layout_qairt_none_convert:
  inputs:
    images:
      onnx_to_qnn: [0, 2, 3, 1]
  outputs:
    output0:
      qnn_to_onnx: [0, 1, 2]
```

Notes:
- `onnx_to_qnn`: permutation applied before backend inference.
- `qnn_to_onnx`: permutation applied after backend inference.
- This YAML metadata should be treated as the primary integration contract (reviewable, versioned).
- `_net.json` can still be used as fallback/validation source when YAML metadata is missing.

### Optional: auto-infer layout conversion from ONNX dims

`onnxwrapper.py` can also infer permutation when YAML provides ONNX dimensions and runtime can read QAIRT dimensions:

```yaml
inputs:
  - name: images
    onnx_shape: [1, 3, 640, 640]
outputs:
  - name: output0
    onnx_shape: [1, 84, 8400]
```

Behavior:
- Wrapper compares ONNX dims from YAML vs QAIRT runtime dims from `getInputShapes()/getOutputShapes()`.
- If rank matches and axis order differs, wrapper auto-derives a permutation and applies layout conversion.
- Explicit `layout_qairt_none_convert` permutes still take priority over shape-based inference.
- If shapes contain repeated dimension values (for example `[1, 64, 64, 3]`), shape-based permutation can be ambiguous. In this case, do **not** rely on auto-infer; provide explicit permutes via `layout_qairt_none_convert` or `_net.json`.

## `qairt-converter` Layout Optimization (QAIRT/DLC path)

> Scope: ONNX -> DLC conversion with `qairt-converter`. This is separate from
> the QNN `--preserve_io` mode. `qairt-converter` does not accept
> `--preserve_io`; use explicit source and desired layout arguments.

Expose the layout contract through `run_pipeline.py`. The options are
repeatable and apply to arbitrary model tensor names:

```bash
python scripts/run_pipeline.py \
  --model model.onnx \
  --output qairt_profile_none \
  --source_model_input_layout <input_name> <source_layout> \
  --desired_input_layout <input_name> <desired_layout> \
  --source_model_output_layout <output_name> <source_layout> \
  --desired_output_layout <output_name> <desired_layout>
```

The wrapper must keep each model's application contract explicit. Save a
model-specific YAML file next to the runtime artifact and load it through
`QAI_IO_CONFIG`:

```yaml
inputs:
  - name: <input_name>
    onnx_shape: [<onnx_dims>]
    dtype: float32
outputs:
  - name: <output_name>
    onnx_shape: [<onnx_dims>]
    dtype: float32
layout_qairt_none_convert:
  inputs:
    <input_name>:
      onnx_to_qnn: [<input_permutation>]
  outputs:
    <output_name>:
      qnn_to_onnx: [<output_permutation>]
```

`qairt-converter` produces a DLC. Generate the HTP context separately with the
DLC-aware context generator, using the target SoC, DSP architecture, VTCM
budget, and optimization level. Keep all candidate artifacts in an isolated
`qairt_profile_{layout}` directory.

Validation requirements:

1. Inspect the DLC I/O with `qairt-dlc-info`; do not infer output permutations
   from repeated dimensions alone.
2. Run the same input through the baseline and candidate with `onnxwrapper.py`.
3. Compare cosine, output shapes, decoded results, and end-to-end latency.
4. Measure latency with profiling disabled.
5. Accept the candidate only when the measured end-to-end gain and accuracy
   thresholds both pass. CPU transpose cost must be included in the latency.

The command-line options are repeatable, so one invocation can describe
multiple inputs and outputs for any model. Keep model-specific layout profiles
in separate YAML files or separate `qairt_profile_{layout}` directories. The
explicit YAML permutation has priority over shape-based inference and is
required when dimensions repeat, such as `[1, 3, 8400]` versus `[1, 8400, 3]`.

## Optimization Report

Write `OPTIMIZATION_REPORT.md` in the model project with: baseline (two runs),
latency decomposition, linting top ops / op types / low-parallelism ops, a row
per tried lever (status, config, binary hash, mean/p50/p95, accuracy), the
accepted configuration, and levers skipped with the reason.
