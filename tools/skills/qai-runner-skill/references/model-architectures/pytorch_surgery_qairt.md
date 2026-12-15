# Using PyTorch Instead of QAIRT ONNX Surgery

## Contents

- [1. Goals and boundaries](#1-goals-and-boundaries)
- [2. Recommended overall workflow](#2-recommended-overall-workflow)
- [3. Four PyTorch surgery tools](#3-four-pytorch-surgery-tools)
  - [3.1 state_dict surgery](#31-state_dict-surgery)
  - [3.2 nn.Module replacement](#32-nnmodule-replacement)
  - [3.3 forward wrapper](#33-forward-wrapper)
  - [3.4 torch.fx / torch.export graph surgery](#34-torchfx--torchexport-graph-surgery)
- [4. Mapping QAIRT surgery to PyTorch](#4-mapping-qairt-surgery-to-pytorch)
  - [4.1 AR/CL conversion](#41-arcl-conversion)
  - [4.2 Model splitting](#42-model-splitting)
  - [4.3 Embedding LUT extraction](#43-embedding-lut-extraction)
  - [4.4 4-bit embedding interface fix](#44-4-bit-embedding-interface-fix)
  - [4.5 LoRA](#45-lora)
  - [4.6 MHA to SHA](#46-mha-to-sha)
  - [4.7 Qwen2-VL MRoPE](#47-qwen2-vl-mrope)
  - [4.8 Qwen3.5 hybrid attention](#48-qwen35-hybrid-attention)
  - [4.9 MoE](#49-moe)
  - [4.10 SSD forecast embedding and KV prefix](#410-ssd-forecast-embedding-and-kv-prefix)
  - [4.11 Eaglet speculative decoding](#411-eaglet-speculative-decoding)
  - [4.12 LADE and embedding LUT](#412-lade-and-embedding-lut)
  - [4.13 Missing past KV output encoding fix](#413-missing-past-kv-output-encoding-fix)
  - [4.14 Model coverage and routing](#414-model-coverage-and-routing)
- [5. Export and validation](#5-export-and-validation)
  - [5.1 Pre-export validation](#51-pre-export-validation)
  - [5.2 ONNX export](#52-onnx-export)
  - [5.3 manifest](#53-manifest)
- [6. Recommended selection principles](#6-recommended-selection-principles)
- [7. Mapping to the current QAIRT source](#7-mapping-to-the-current-qairt-source)
- [8. Conclusion](#8-conclusion)

## Task routing

Use this file as a routing guide for PyTorch surgery. First pick the entry point for your goal, then read the What, When, Why, How, and validation requirements in that section.

| Target task | Read directly | Confirm first |
| --- | --- | --- |
| Modify a checkpoint, embedding, or vocabulary | [state_dict surgery](#31-state_dict-surgery), [Embedding LUT](#43-embedding-lut-extraction) | Weight names, vocab size, hidden size, dtype |
| Split the model into multiple independent stages | [Model splitting](#42-model-splitting) | Model module paths, layer ranges, KV I/O contract |
| Build fixed-shape prefill / decode models | [AR/CL conversion](#41-arcl-conversion), [forward wrapper](#33-forward-wrapper) | AR, CL, attention mask, past_key_values format |
| Merge or replace LoRA | [LoRA](#45-lora), [nn.Module replacement](#32-nnmodule-replacement) | A/B weight dimensions, alpha, rank, target Linear names |
| Rewrite attention or KV cache layout | [MHA to SHA](#46-mha-to-sha), [torch.fx / torch.export](#34-torchfx--torchexport-graph-surgery) | Attention type, GQA/MQA, RoPE, KV shape/layout |
| Handle Qwen2-VL, Qwen3.5, or MoE | [Qwen2-VL MRoPE](#47-qwen2-vl-mrope), [Qwen3.5 hybrid attention](#48-qwen35-hybrid-attention), [MoE](#49-moe) | The matching transformers version and the model's original forward |
| Integrate SSD forecast token / KV prefix | [SSD forecast embedding and KV prefix](#410-ssd-forecast-embedding-and-kv-prefix) | Checkpoint keys, embedding dimension, layer count, KV layout |
| Integrate an Eaglet draft model or LADE | [Eaglet speculative decoding](#411-eaglet-speculative-decoding), [LADE and embedding LUT](#412-lade-and-embedding-lut) | Target/draft model compatibility, AR, token map, LUT mutual exclusion |
| KV output quantization entries are missing after ONNX export | [Missing past KV output encoding fix](#413-missing-past-kv-output-encoding-fix) | Input/output KV naming, encoding JSON format |
| Check whether Llama, Phi, or other models need model-specific surgery | [Model coverage and routing](#414-model-coverage-and-routing) | architectures, transformers version, model-specific forward |
| Export to ONNX or validate surgery correctness | [Export and validation](#5-export-and-validation) | Reference model, test inputs, numerical error thresholds |
| The target is HTP/Genie deployment | [Goals and boundaries](#1-goals-and-boundaries), [Mapping to the current QAIRT source](#7-mapping-to-the-current-qairt-source) | PyTorch cannot replace QAIRT compile and Genie runtime validation |

Routing rules:

1. Pick one primary task first. Do not apply several surgeries at once without a validation baseline.
2. Finish PyTorch numerical validation for that task before running torch.export or ONNX export.
3. If the final target is an HTP context binary, treat this file as pre-export preparation. Deployment still requires QAIRT or an equivalent hardware compiler.

## 1. Goals and boundaries

This document covers the following scenario:

- You do not want to call the qairt.gen_ai_api Builder, HTPMixin, or QAIRT ONNX transforms.
- You want to do model preprocessing at the PyTorch model, PyTorch state_dict, torch.fx, or torch.export level.
- The result may later be exported to ONNX or handed to another backend compiler.

First separate two kinds of capability:

1. Model surgery that can be done in PyTorch.
2. QAIRT-specific compile capabilities that PyTorch cannot replace on its own.

PyTorch can:

- Modify weights and the state_dict.
- Replace nn.Module instances.
- Wrap or modify forward.
- Modify the Python-level compute graph through torch.fx.
- Fix shapes and export graphs with torch.export.
- Export the modified ONNX.
- Build LoRA, SSD embedding, initial KV cache values, and model stage wrappers.

PyTorch cannot, on its own:

- Generate a QAIRT DLC.
- Generate an HTP context binary.
- Run the QAIRT MHA2SHA implementation.
- Produce the hardware semantics of the QAIRT native KV data format config.
- Produce the binary KV cache file format required by the Genie runtime.
- Verify compiler support for a specific DSP architecture.

So a pure PyTorch approach should be understood as "model and weight surgery done before export", not a full replacement for the QAIRT deployment pipeline.

## 2. Recommended overall workflow

~~~text
HuggingFace / PyTorch checkpoint
  |
  v
Load model, config, tokenizer, state_dict
  |
  v
Run PyTorch-level surgery
  |- weight modification
  |- nn.Module replacement
  |- forward wrapper
  |- torch.fx graph rewrite
  |
  v
Fix or constrain input shapes
  |
  v
Split the model or build multiple prefill/decode wrappers
  |
  v
Numerical consistency tests
  |
  v
torch.export or torch.onnx.export
  |
  v
ONNX checker / ONNX Runtime validation
  |
  v
Hand off to the final backend; if the target is HTP, QAIRT compiler or an equivalent tool is still required
~~~

Implement surgery as a standalone Python package instead of modifying the transformers source directly:

~~~text
pytorch_surgery/
├── loading.py          # model and checkpoint loading
├── config_patch.py     # HF config and runtime config fixes
├── weights.py          # embedding, LoRA, SSD weight modification
├── modules.py          # nn.Module replacement
├── graph_fx.py         # torch.fx graph rewrite
├── partition.py        # model splitting and wrappers
├── kv_cache.py         # KV cache layout and checks
├── export.py           # torch.export / ONNX export
└── validate.py         # PyTorch vs. ONNX numerical comparison
~~~

## 3. Four PyTorch surgery tools

## 3.1 state_dict surgery

Use this to modify parameters directly without changing the compute graph structure.

Typical uses:

- Append SSD forecast embedding.
- Merge LoRA into linear layer weights.
- Modify the embedding table.
- Copy or quantize weights.
- Map checkpoint key names.

Basic pattern:

~~~python
state = torch.load(checkpoint_path, map_location="cpu")
weight = state["model.embed_tokens.weight"]

new_rows = forecast_embedding.to(dtype=weight.dtype)
state["model.embed_tokens.weight"] = torch.cat([weight, new_rows], dim=0)

torch.save(state, output_checkpoint_path)
~~~

Advantages:

- Simple to implement.
- Does not depend on ONNX node names.
- Fits HuggingFace checkpoints naturally.
- You can validate before and after directly with PyTorch inference.

Limitations:

- Cannot change the data flow of forward.
- Cannot implement complex operator replacement by itself.
- When the vocabulary size changes, model.config.vocab_size and the tokenizer must be updated too.

## 3.2 nn.Module replacement

Use this to replace modules such as embedding, linear, attention, and router.

Basic pattern:

~~~python
class PatchedEmbedding(torch.nn.Module):
    def __init__(self, weight):
        super().__init__()
        self.weight = torch.nn.Parameter(weight, requires_grad=False)

    def forward(self, input_ids):
        return torch.nn.functional.embedding(input_ids, self.weight)

model.model.embed_tokens = PatchedEmbedding(new_embedding_weight)
~~~

Typical uses:

- Replace embedding with a LUT wrapper.
- Replace a standard Linear with a LoRA Linear.
- Replace the attention module.
- Insert input/output layout transforms in forward.
- Replace the MoE router with a fixed top-k router.

Advantages:

- Keeps the Python usage of the HuggingFace model.
- Easy to unit test layer by layer.
- Can keep autograd, or freeze all weights.

Limitations:

- Depends on the module paths of the specific model.
- Layer naming may differ across transformers versions.
- After replacement, generate and KV cache behavior must be validated again.

## 3.3 forward wrapper

Use this to change model inputs, outputs, or the runtime protocol without changing internal layers directly.

Basic pattern:

~~~python
class DecodeWrapper(torch.nn.Module):
    def __init__(self, model):
        super().__init__()
        self.model = model

    def forward(self, input_ids, attention_mask, past_key_values):
        out = self.model(
            input_ids=input_ids,
            attention_mask=attention_mask,
            past_key_values=past_key_values,
            use_cache=True,
            return_dict=False,
        )
        logits, present_key_values = out[0], out[1]
        return logits, present_key_values
~~~

Typical uses:

- Fix the prefill input/output interface.
- Fix the decode input/output interface.
- Convert HuggingFace DynamicCache to a tuple KV cache.
- Unify the order of past_key_values.
- Add the SSD forecast prefix.
- Fix the return value structure before export.

Advantages:

- Minimal intrusion into the original model.
- Handles control flow and cache objects more easily than torch.fx.
- Well suited to exporting dedicated prefill/decode models.

Limitations:

- The wrapper still has to handle model architecture differences.
- Dynamic cache classes and Python control flow can block ONNX export.
- A wrapper does not make HTP support the graph automatically.

## 3.4 torch.fx / torch.export graph surgery

Use this when you need to inspect, replace, or rewire compute graph nodes.

Basic torch.fx flow:

~~~python
from torch.fx import symbolic_trace

graph_module = symbolic_trace(model)
for node in graph_module.graph.nodes:
    print(node.op, node.target, node.args)

graph_module.recompile()
~~~

Basic torch.export flow:

~~~python
exported = torch.export.export(
    wrapper,
    args=(input_ids, attention_mask, past_key_values),
)
~~~

Typical uses:

- Replace simple function/module calls.
- Insert permute, reshape, or cast before or after specific nodes.
- Run pattern matching on the exported graph.
- Fix input/output signatures and dynamic shape constraints.
- Produce a more stable graph for later ONNX export.

Limitations:

- The cache, control flow, and custom classes in HuggingFace decoders often make symbolic_trace fail.
- For complex attention or MoE, you usually need to write a wrapper or a dedicated module first.
- torch.fx is not a direct replacement for QAIRT MHA2SHA.

## 4. Mapping QAIRT surgery to PyTorch

## 4.1 AR/CL conversion

### What

QAIRT modifies sequence length and context length through ONNX GraphContext. In PyTorch, the more natural approach is to build separate wrappers with different input shapes and export each one.

### When

- You need two fixed-shape graphs, one for prefill and one for decode.
- The backend does not handle dynamic shapes well.
- You need to generate multiple models for multiple context lengths.

### Why

Fixed shapes make backend compiler optimization easier and make the KV cache shape explicit.

### How

Parameters:

- prefill_arn, for example 128.
- decode_arn, for example 1.
- context_length, for example 4096.
- n_layers, n_heads, num_key_value_heads, head_dim.
- KV cache layout.

Flow:

1. Create a PrefillWrapper with input shape batch x prefill_arn.
2. Create a DecodeWrapper with input shape batch x 1.
3. For each context length, build past_key_values dummy tensors of the matching size.
4. Export each one with torch.export or torch.onnx.export.
5. Save metadata for each exported model: AR, CL, KV tensor shape, input/output names.
6. Compare the logits of the original model, the prefill wrapper, and the decode wrapper on the same prompt.

Example:

~~~python
prefill_ids = torch.zeros((1, 128), dtype=torch.long)
decode_ids = torch.zeros((1, 1), dtype=torch.long)

prefill_program = torch.export.export(prefill_wrapper, (prefill_ids, prefill_mask))
decode_program = torch.export.export(
    decode_wrapper,
    (decode_ids, decode_mask, dummy_past_key_values),
)
~~~

Note: this only produces fixed-shape models. It is not equivalent to QAIRT change_seq_and_context_length(), which also handles QAIRT graph metadata and specific runtime conventions.

## 4.2 Model splitting

### What

Split a full PyTorch decoder into multiple nn.Modules that are called in order, instead of exporting the full ONNX first and letting a QAIRT transform cut the graph.

### When

- A single model is too large to export or compile.
- You want to deploy embedding, several layer blocks, and lm_head separately.
- You want to assign a different device or backend to each stage.
- You want to control the split boundaries instead of letting QAIRT choose them automatically.

### Why

Splitting reduces memory and compile pressure for each subgraph, and lets embedding, lm_head, and Transformer blocks be optimized independently.

### How

First identify the model module structure. For a common HuggingFace Llama-style model, you usually need to find:

~~~text
model.model.embed_tokens
model.model.layers
model.model.norm
model.lm_head
~~~

Then use wrappers to define the inputs and outputs of each stage explicitly.

~~~python
class EmbeddingStage(torch.nn.Module):
    def __init__(self, embed_tokens):
        super().__init__()
        self.embed_tokens = embed_tokens

    def forward(self, input_ids):
        return self.embed_tokens(input_ids)


class DecoderBlockStage(torch.nn.Module):
    def __init__(self, layers, start, end):
        super().__init__()
        self.layers = torch.nn.ModuleList(layers[start:end])
        self.start = start

    def forward(self, hidden_states, attention_mask, position_ids, past_key_values):
        presents = []
        for offset, layer in enumerate(self.layers):
            layer_index = self.start + offset
            layer_past = past_key_values[layer_index]
            hidden_states, present = layer(
                hidden_states,
                attention_mask=attention_mask,
                position_ids=position_ids,
                past_key_value=layer_past,
                use_cache=True,
            )[:2]
            presents.append(present)
        return hidden_states, tuple(presents)


class HeadStage(torch.nn.Module):
    def __init__(self, norm, lm_head):
        super().__init__()
        self.norm = norm
        self.lm_head = lm_head

    def forward(self, hidden_states):
        return self.lm_head(self.norm(hidden_states))
~~~

Parameters:

| Parameter | Purpose | Example |
| --- | --- | --- |
| layer_ranges | Transformer layer range in each stage | [(0, 8), (8, 16), (16, 24), (24, 32)] |
| split_embedding | Whether embedding is a separate stage | True |
| split_lm_head | Whether norm and lm_head are a separate stage | True |
| context_length | Maximum KV cache length for each stage | 4096 |
| ar | Number of tokens each exported model processes | 1 or 128 |
| kv_layout | KV cache layout passed between stages | Defined explicitly by the wrapper |

Recommended steps:

1. Load the original model, set it to eval(), and call requires_grad_(False) on all parameters.
2. Use a model structure probe function to get the real paths of embed_tokens, layers, norm, and lm_head.
3. Choose layer_ranges so that every layer is covered exactly once with no overlap.
4. Create EmbeddingStage, multiple DecoderBlockStage instances, and HeadStage.
5. Define the I/O contract of each stage explicitly: hidden_states, attention_mask, position_ids, past KV.
6. Run the stages in order on the same input and compare with the full model logits.
7. Export each stage separately with torch.export or torch.onnx.export.
8. Save a manifest for each stage: layer range, input/output names, shape, dtype, KV layout.
9. In the target runtime, run the stages in order and pass the hidden_states of one stage to the next.

Validation condition:

~~~text
full_model_logits ~= head_stage(
    stage_k(...stage_1(embedding_stage(input_ids)))...
)
~~~

Source references:

- QAIRT automatic split configuration: builders/gen_ai_builder_htp.py:143-170.
- QAIRT passes SplitModelConfig and calls the transform: builders/htp_mixin.py:663-710.
- QAIRT compiles split by split: builders/gen_ai_builder_htp.py:893-971.

A pure PyTorch implementation does not have this automatic graph split algorithm. The developer must specify layer_ranges, or implement a split strategy based on parameter count, layer count, and memory budget.

## 4.3 Embedding LUT extraction

### What

Extract the PyTorch embedding weight into a binary lookup table, and quantize it when needed.

### When

- The embedding is large.
- The downstream runtime supports an external embedding LUT.
- You want to keep the embedding out of the main model graph.
- You want 4-bit or 8-bit embedding storage.

### Why

Separating the embedding from the main compute graph reduces model graph size and allows a dedicated lookup implementation.

### How

~~~python
weight = model.model.embed_tokens.weight.detach().cpu()
weight.numpy().tofile("embedding_table.bin")
~~~

For quantization:

1. Get scale, offset, and bw from a calibration tool or custom statistics.
2. Compute q = round(weight / scale - offset).
3. Clamp q to the target bit-width range.
4. When bw=4, pack two values into one byte.
5. Write out the binary and the JSON parameters.
6. In the embedding wrapper or on the runtime side, dequantize/look up with the same parameters.

Validate all of the following together:

- vocab size.
- hidden size.
- token id range.
- LUT output dtype.
- Input dtype of the next stage.

Source references:

- QAIRT identifies Gather and extracts the initializer: builders/embedding.py:125-357.
- QAIRT LUT config generation: builders/gen_ai_builder_htp.py:686-753.

## 4.4 4-bit embedding interface fix

### What

If the LUT is stored as 4-bit but the runtime outputs 8-bit after lookup, the input quantization of the next PyTorch stage must also be interpreted as 8-bit.

### When

- The embedding table uses 4-bit.
- The lookup runtime unpacks to int8/uint8 at the stage boundary.
- The downstream stage still depends on input quantization metadata.

### Why

If the stage assumes a 4-bit input while the real tensor is 8-bit, the scale, dtype, or input buffer convention will not match.

### How

Save the following explicitly in a custom manifest:

~~~json
{
  "embedding_storage_dtype": "uint4",
  "embedding_runtime_output_dtype": "uint8",
  "next_stage_input_dtype": "uint8",
  "scale": 0.0,
  "offset": 0
}
~~~

Steps:

1. Mark the LUT storage as uint4.
2. Explicitly convert the lookup wrapper output to uint8 or int8.
3. The downstream stage wrapper accepts the same dtype.
4. Validate the dtype with a dummy input before export.
5. Export metadata instead of relying only on the ONNX encoding JSON.

Source reference: the corresponding QAIRT encoding patch is in builders/embedding.py:360-410.

## 4.5 LoRA

### What

Merge LoRA at the PyTorch level, or replace the original Linear with a Linear module that carries an adapter.

### When

- You have LoRA A/B weights.
- You want to fix one adapter before export, or switch adapters at runtime.
- You do not want to depend on the QAIRT LoRA graph builder.

### Why

PyTorch can express the LoRA delta directly:

~~~text
W_effective = W_base + scaling * B @ A
~~~

### How

Merge one fixed adapter:

~~~python
def merge_lora_linear(base_weight, lora_a, lora_b, alpha, rank):
    scale = alpha / rank
    return base_weight + scale * (lora_b @ lora_a)
~~~

Steps:

1. Match the base Linear and LoRA A/B by module name.
2. Check the matrix dimensions.
3. Compute the delta weight.
4. Add the delta to the frozen base weight.
5. Remove the LoRA module or save the merged state_dict.
6. On the same input, compare the output of the pre-merge adapter path with the merged model.
7. Then export the model.

Switch adapters at runtime:

1. Use a LoRALinear wrapper to hold the base weight and multiple adapters.
2. In forward, select A/B by adapter_id.
3. Export usually requires a fixed adapter_id. Selection through a dynamic Python dict does not work well with ONNX export.

Source references:

- QAIRT LoRA graph path: builders/htp_mixin.py:509-528.
- QAIRT passes the LoRA config to transform/convert: builders/gen_ai_builder_htp.py:824-835, 924-931.

## 4.6 MHA to SHA

### What

Rewrite standard multi-head attention into a single-head or blocked attention form that the target backend can run.

### When

- The target backend explicitly requires SHA or does not support the original MHA graph.
- An attention module compatible with the target backend is already defined.
- You can strictly validate the numerics before and after the rewrite.

### Why

This is one of the most hardware-specific graph rewrites in QAIRT HTP optimization. PyTorch can rewrite the math, but it cannot infer the internal ABI or optimization requirements of the QAIRT compiler.

### How

For a pure PyTorch approach, use a "behavior-equivalent module implementation" instead of rewiring FX nodes by hand:

1. Reshape the input hidden_states to batch, sequence, heads, head_dim.
2. Loop or block along the head dimension to compute QK^T, mask, softmax, V.
3. Concat each head output back into the hidden dimension.
4. Keep RoPE, GQA, attention mask, and KV cache layout consistent with the original model.
5. Compare outputs separately for random inputs, prefill, decode, and long context.
6. Replace the attention in every layer with the new AttentionModule.
7. Export the new model with torch.export.

Pseudocode:

~~~python
for head in range(num_heads):
    scores = q[:, :, head] @ k[:, :, kv_head_for(head)].transpose(-1, -2)
    scores = scores + causal_mask
    probs = torch.softmax(scores, dim=-1)
    out[:, :, head] = probs @ v[:, :, kv_head_for(head)]
~~~

Risks:

- Performance may be worse than the original fused attention.
- GQA/MQA, RoPE, sliding window, flash attention, and cache classes must all be implemented per model.
- This is not an equivalent copy of QAIRT MHA2SHA. It is only a behavior-equivalent PyTorch rewrite.

Source reference: the QAIRT entry point that passes mha_config to the transform is in builders/htp_mixin.py:663-697.

## 4.7 Qwen2-VL MRoPE

### What

Fix the Qwen2-VL positional encoding config and the multimodal position numbering logic.

### When

- The model is Qwen2-VL or Qwen2.5-VL.
- The rope type in config is not enough to express Qwen2-VL MRoPE.
- You need to implement position handling for image tokens and text tokens yourself.

### Why

MRoPE is not a simple default RoPE. If the position ids of vision tokens are built incorrectly, image and text alignment will be wrong.

### How

1. Read the vision encoder output token count and spatial grid information.
2. Read the Qwen2-VL vision_start_token_id, vision_end_token_id, or model-specific config.
3. Build the three position dimensions (text, height, width) or whatever position id form the model requires.
4. Pass the correct position_ids or rotary embedding parameters before the text decoder forward.
5. Compare logits with the official model on the same image-text prompt.
6. Fix this into a PyTorch wrapper, then export.

Source reference: QAIRT only modifies the runtime rope type, in builders/qwen/builder.py:36-82. The actual MRoPE math and position-id construction must follow the corresponding transformers model implementation.

## 4.8 Qwen3.5 hybrid attention

### What

Identify and preserve the connections between Qwen3.5 linear attention, recurrent state, convolution state, and regular attention.

### When

- The model is Qwen3.5.
- You need to split, rewrite, or export its hybrid attention yourself.
- You need separate prefill/decode.

### Why

Its state contains more than the standard past key/value. A wrong split or a wrong cache contract invalidates the state for the next token.

### How

1. Read the Qwen3.5 block forward in that transformers version and list all input and output states.
2. Define explicit I/O for each block stage: hidden_states, KV state, recurrent_state, conv_state, position data.
3. When splitting stages, make sure every state is passed across stage boundaries.
4. Generate separate wrappers for prefill and decode.
5. Compare the output of at least two consecutively generated tokens with the original full model.
6. If an attention rewrite is needed, first write a dedicated module for the corresponding state. Do not assume the standard Llama attention wrapper works.

Source reference: the QAIRT start-point config is in builders/qwen/builder.py:85-150, but a pure PyTorch implementation must rely on the model's actual PyTorch forward.

## 4.9 MoE

### What

Replace or fix the MoE router and expert selection logic.

### When

- The model contains MoE blocks.
- You want to fix top-k, limit the number of experts, or remove a specific predicate.
- You can accept accuracy differences that may result from the changed deployment strategy.

### Why

Dynamic MoE routing adds complexity to export and backend compilation. Fixing or simplifying the routing makes the PyTorch graph more static.

### How

1. Find the router, experts, and top-k parameters.
2. Keep the original router first, and record the token-to-expert selection distribution.
3. Choose a strategy: fix top-k, keep only some experts, or only change the router output to a static mask.
4. Replace the original block with a PatchedMoE module.
5. Compare router indices, expert outputs, and final logits batch by batch.
6. Record accuracy changes and expert coverage.
7. Export the fixed-strategy version.

Risk: fixing a dynamic router to a constant usually changes the results. Do not treat it as lossless surgery.

Source reference: the QAIRT MoE config path is in builders/qwen/builder.py:153-160 and builders/htp_mixin.py:792-799.

## 4.10 SSD forecast embedding and KV prefix

### What

Append the SSD forecast embedding to the PyTorch embedding weight, and convert the forecast KV prefix to PyTorch past_key_values.

### When

- The SSD checkpoint contains forecast_embedding and forecast_prefix.
- The decoder embedding hidden size, layer count, and KV shape match the checkpoint.

### Why

The SSD forecast token and forecast cache must both match the decoder. Appending only the embedding does not restore the forecast attention history correctly.

### How

Embedding:

1. Read checkpoint["forecast_embedding"].
2. Read model.get_input_embeddings().weight.
3. Check the hidden size.
4. Concatenate along dim=0.
5. Replace the weight of the embedding module.
6. Update config.vocab_size. If the tokenizer allows the corresponding tokens, update the tokenizer too.

KV prefix:

1. Read checkpoint["forecast_prefix"].
2. Split it into key/value per layer.
3. Convert it to tuple format or DynamicCache, depending on the current model's cache format.
4. Validate batch, heads, sequence, and head_dim for each layer.
5. Pass it to model(..., past_key_values=prefix, use_cache=True).
6. Validate the expected behavior of the output with and without the prefix.

Source references:

- QAIRT modifies the ONNX initializer directly: speculative_decoding/ssd_forecast_token_embedding.py:20-149.
- QAIRT KV prefix file generation: speculative_decoding/ssd_forecast_kvcache_prefix.py:20-186.

## 4.11 Eaglet speculative decoding

### What

Eaglet uses a separate draft model to propose candidate tokens, which the main target model then verifies. The QAIRT implementation builds a separate draft container and writes its path into the main model's EagletRunConfig.

### When

- The target model config uses EagletBuilderConfig.
- A loadable draft_model_path exists.
- The target and draft tokenizer, vocabulary, and hidden-state/sampling protocol meet Eaglet requirements.
- The optional draft_token_map is valid JSON.

### Why

The draft model is cheaper to run. Letting it predict several tokens first and then having the target model verify them in a batch reduces the number of per-token decode steps of the target model.

### Actual QAIRT steps

1. After EagletBuilderConfig is set, the main model AR is forced to [32, 128].
2. The Builder forces the target sampler top_p to 1.
3. build() calls _build_draft_container().
4. A draft_builder is created with the same Builder type.
5. draft_builder is forced to split_embedding=True, split_lm_head=True, num_splits=3.
6. draft_builder AR uses eaglet_builder_config.draft_model_arn. The default is [8, 128].
7. draft_builder.build() runs, and the result is saved to cache_dir/draft or QAIRT_TMP_DIR/draft.
8. The main model creates an EagletRunConfig whose draft_container points to that save directory.

Source:

- Main model Eaglet config: builders/gen_ai_builder_htp.py:582-600.
- Draft container creation and saving: builders/gen_ai_builder_htp.py:1007-1040.
- Draft default AR and token map: configs/eaglet_config.py:24-45.

### Pure PyTorch implementation

PyTorch cannot create a QAIRT draft container, but it can implement an equivalent inference protocol:

1. Load target_model and draft_model separately, and set both to eval().
2. Build PrefillWrapper / DecodeWrapper with the same format for target and draft.
3. Generate k candidate tokens with the draft, and keep the draft past_key_values.
4. Pass the candidate tokens to the target in one or a few forward passes to get the target logits.
5. Decide how many candidate tokens to accept using the speculative decoding acceptance rule.
6. Update the target KV cache. On rejection, continue with the target token.
7. Save your own manifest that records the target/draft paths, main model AR=[32,128], draft AR, token map, and sampling parameters.

Pseudocode:

~~~python
draft_tokens, draft_cache = propose_with_draft(draft_model, prompt, k)
target_logits, target_cache = verify_with_target(
    target_model, prompt, draft_tokens, target_cache
)
accepted, fallback = accept_or_reject(draft_tokens, target_logits)
next_tokens = accepted + fallback
~~~

A pure PyTorch implementation must make sure on its own that the token map, acceptance rule, RNG, and KV cache updates match the target algorithm.

## 4.12 LADE and embedding LUT

### What

LADE is the Look-Ahead Decoding config. When LadeBuilderConfig is set, QAIRT turns off the prepared embedding LUT.

### When

- builder.speculative_config is a LadeBuilderConfig.
- The original Builder was going to split the embedding out of the ONNX graph into a LUT.

### Why

The source states explicitly that Look-Ahead Decoding is incompatible with the prepared embedding Lookup Table. If both are used, the LADE token/look-ahead input path and the separate LUT runtime path may not work together correctly.

### Actual QAIRT steps

1. The user sets builder.speculative_config=LadeBuilderConfig(...).
2. The setter checks _prepare_embedding_lut.
3. If it is True, it is set to False and a warning is logged.
4. build() converts LadeBuilderConfig to LadeRunConfig and writes it to GenAIConfig.speculative_run_config.
5. The rest of the build does not export the embedding split as a LUT, and handles it through the normal graph path.

Source: builders/gen_ai_builder_htp.py:566-581, 837-840; configs/lade_config.py:5-10.

### Pure PyTorch implementation

1. When LADE is selected, do not use an external embedding binary or a custom LUT wrapper.
2. Keep model.get_input_embeddings() as part of the main model graph.
3. Build normal input_ids or inputs_embeds for look-ahead tokens.
4. Compare KV cache and logits separately for look-ahead rounds and normal decode rounds.
5. Record embedding_mode="in_graph" in the manifest so that later export tools do not split the embedding out again.

This is not a limitation of the PyTorch language itself. It is a deployment constraint for staying compatible with the QAIRT LADE runtime protocol.

## 4.13 Missing past KV output encoding fix

### What

This is encoding JSON surgery. It does not modify the PyTorch model or the ONNX graph. For models that have past_key_N_in / past_value_N_in but lack the matching _out entries, it fills in the quantization encodings.

### When

- You still export ONNX in the end and hand it to a backend that uses encoding JSON.
- The encoding contains past_key_N_in or past_value_N_in.
- The matching past_key_N_out or past_value_N_out is missing.

PyTorch-only inference does not need this fix. It is needed only when the model enters the ONNX/quantized deployment chain.

### Why

After each decode round, the KV cache becomes the input of the next round. If the output tensor has no quantization encoding, the converter or backend cannot determine scale, offset, and dtype for that KV output, and compilation after export may fail.

### Actual QAIRT steps

1. Read activation_encodings or encodings from the encoding JSON.
2. Match past_(key|value)_N_(in|out) with a regex.
3. Find all KV tensors that have in but no out.
4. Create a .orig backup before the first write.
5. Deep copy the corresponding in encoding.
6. Rename the copy to the corresponding out tensor.
7. Overwrite the JSON. On failure, restore the backup.

Source: builders/gen_ai_utils.py:321-430; call site builders/gen_ai_builder_htp.py:820-836.

### Pure PyTorch / ONNX approach

If the exporter or quantization tool does not write KV output encodings automatically, run a standalone JSON patch after export:

~~~python
for layer in range(num_layers):
    for kind in ("key", "value"):
        input_name = f"past_{kind}_{layer}_in"
        output_name = f"past_{kind}_{layer}_out"
        if input_name in encodings and output_name not in encodings:
            encodings[output_name] = copy.deepcopy(encodings[input_name])
~~~

Before patching, verify that the real shape, dtype, and quantization statistics of the input/output KV can actually be reused. If the output value range is clearly different, copying the input encoding directly may cause accuracy loss.

## 4.14 Model coverage and routing

The current QAIRT Factory selects a Builder based on the HuggingFace config.architectures. Pure PyTorch routing should also first identify, per architecture, the module paths, KV cache contract, RoPE type, and model-specific surgery.

| Model architecture | QAIRT Builder | Current model-specific surgery | Pure PyTorch routing recommendation |
| --- | --- | --- | --- |
| LlamaForCausalLM | LlamaBuilderHTP | None, inherits the generic HTP Builder | Use the generic Llama embedding/layer/norm/lm_head split; focus validation on GQA and RoPE |
| MistralForCausalLM | MistralBuilderHTP | None, inherits the generic HTP Builder | Use the generic decoder path; also confirm sliding-window attention |
| BaiChuanForCausalLM | BaichuanBuilderHTP | None, inherits the generic HTP Builder | Use the generic decoder path; follow the actual module names |
| JAISLMHeadModel | JaisBuilderHTP | None, inherits the generic HTP Builder | Use the GPT-style decoder path; check the position embedding implementation first |
| PlamoForCausalLM | PlamoBuilderHTP | None, inherits the generic HTP Builder | Use the generic decoder path; check config and layer naming first |
| GPT2LMHeadModel / Indus | IndusBuilderHTP | None, inherits the generic HTP Builder | Use the GPT-2 style block path; do not assume Llama RoPE/KV form |
| Phi3ForCausalLM | PhiBuilderHTP | temperature=0.6, append EOS 32007 | Use generic decoder surgery and sync the sampler/EOS config |
| Qwen2ForCausalLM | QwenBuilderHTP | No extra implementation currently | Use the generic decoder path; confirm tokenizer/chat template and RoPE |
| Qwen2.5-VL | Qwen2VLTextBuilderHTP | MRoPE config fix | Separate wrappers for text and vision encoder; build multi-dimensional position ids explicitly |
| Qwen3.5 | Qwen3_5BuilderHTP | hybrid attention start points | Pass recurrent/conv state; do not reuse the Llama split wrapper directly |
| Qwen3-MoE | Qwen3MoeBuilderHTP | MoE expert config | Dedicated wrapper and accuracy evaluation for router/expert |
| Qwen3-Omni | Text Builder plus audio/vision Builders | Multimodal encoder pipeline | Export text, audio, and vision modules separately, and define the embedding interface |

Key conclusion: in the current QAIRT source, Llama, Mistral, Baichuan, Jais, Plamo, and Indus are recognized by the Factory and dispatched to separate classes, but those classes are implemented as pass, so there is no model-specific surgery. They are still listed because a pure PyTorch split cannot assume that all models use the same module names, RoPE, attention, or KV cache format.

Source: gen_ai_builder_factory.py:51-65, 226-335; builders/llama/builder.py:9-13; builders/phi/builder.py:19-39; the other pass-through Builders are in builders/mistral, baichuan, jais, plamo, indus.

## 5. Export and validation

## 5.1 Pre-export validation

After each surgery, validate at least:

1. The model can still run model.eval() inference.
2. Parameter shape, dtype, and device are consistent.
3. Max error, mean error, and cosine similarity of the logits.
4. The KV cache works continuously for decode after prefill.
5. EOS, tokenizer vocab size, and special token ids are consistent.
6. Multimodal models produce correct position ids for image-text inputs.

Recommended validation function:

~~~python
@torch.no_grad()
def compare_logits(reference, candidate, *args, atol=1e-4, rtol=1e-4):
    ref = reference(*args).logits.float()
    got = candidate(*args).logits.float()
    torch.testing.assert_close(got, ref, atol=atol, rtol=rtol)
~~~

For quantization, fixed MoE routing, or 4-bit LUT, a strict atol cannot always be used. Also record MSE, cosine similarity, perplexity, or target task metrics.

## 5.2 ONNX export

Common path:

~~~python
torch.onnx.export(
    wrapper,
    args,
    "model.onnx",
    input_names=[...],
    output_names=[...],
    opset_version=17,
    dynamo=True,
)
~~~

Recommendations:

- Export prefill and decode wrappers rather than the full generate().
- Use tensor tuples instead of HuggingFace cache classes as the export interface.
- Provide attention mask, position ids, and per-layer KV cache explicitly.
- Validate with ONNX Runtime first, then hand off to the final backend.
- Fix a small batch. A dynamic batch needs separate validation.

## 5.3 manifest

A pure PyTorch approach has no QAIRT Container that saves all deployment conventions automatically, so save your own manifest:

~~~json
{
  "architecture": "LlamaForCausalLM",
  "stages": [
    {"name": "embedding", "kind": "lut", "output_dtype": "uint8"},
    {"name": "decoder_0_15", "layers": [0, 16]},
    {"name": "decoder_16_31", "layers": [16, 32]},
    {"name": "lm_head", "kind": "head"}
  ],
  "ar": [1, 128],
  "context_length": [4096],
  "kv_layout": "batch_seq_head_dim",
  "embedding": {
    "storage_dtype": "uint4",
    "runtime_output_dtype": "uint8"
  }
}
~~~

The manifest should contain at least:

- Model architecture and transformers version.
- Layer range and I/O of each stage.
- AR/CL combinations.
- KV cache shape and layout.
- Embedding quantization parameters.
- LoRA adapter information.
- Tokenizer, vocab size, BOS/EOS/EOT tokens.
- Opset and input/output names of the exported ONNX.

## 6. Recommended selection principles

Prefer PyTorch surgery when:

- The model is still in development or pre-export validation.
- You need to quickly validate ideas for weights, LoRA, SSD, or module replacement.
- You need precise control over Transformer layer split boundaries.
- The target backend is not QAIRT HTP.
- You need PyTorch unit tests to validate each step.

Do not drop QAIRT entirely when:

- The final target is a QAIRT DLC or HTP context binary.
- You need the MHA2SHA transform supported by QAIRT.
- You need Genie native KV, memhandle, LoRA runtime, or a specific cache binary format.
- You need to prove that a graph compiles and runs on a specific Qualcomm DSP.

## 7. Mapping to the current QAIRT source

| QAIRT item | Pure PyTorch equivalent | Full replacement? |
| --- | --- | --- |
| AR/CL conversion | prefill/decode wrapper + fixed-shape export | Partial replacement |
| Model splitting | nn.Module stage wrappers | Replaceable at the model level |
| Embedding LUT | state_dict extraction + custom lookup wrapper | Preprocessing replaceable |
| LoRA graph | Merge LoRA or LoRALinear | Model-side logic replaceable |
| SSD embedding | Concatenate embedding weight | Replaceable |
| SSD KV prefix | Build past_key_values | PyTorch inference logic replaceable |
| Eaglet draft container | target/draft PyTorch wrappers + custom candidate verification | Inference logic replaceable; cannot generate a QAIRT container |
| LADE + embedding LUT mutual exclusion | Keep embedding in-graph, disable the LUT wrapper | Model-side constraint replaceable |
| Missing past KV output encoding | Patch the encoding JSON after export | Encoding preprocessing replaceable |
| Phi EOS / sampler | Modify generation config, EOS token, and sampler | Replaceable |
| MHA2SHA | Custom attention module | Behavior approximation only, not equivalent |
| MoE adaptation | Custom router/expert wrapper | Implementable, but needs accuracy validation |
| Native KV layout | permute inside the wrapper + manifest | Cannot replace QAIRT compiler semantics |
| Weight sharing | Shared PyTorch Parameter | Cannot replace context binary optimization |
| HTP compile | None | Cannot replace |
| Genie container/runtime | Custom manifest and runner | Cannot fully replace |

## 8. Conclusion

The best role for PyTorch surgery is to bring weights, modules, the forward protocol, model stages, and fixed input shapes into a verifiable state before model export.

It is especially suited to embedding, LoRA, SSD, model splitting, KV cache contracts, and model-specific module replacement. For final HTP deployment, the PyTorch output still has to go through QAIRT or an equivalent hardware compiler for the final graph lowering, DLC/context binary generation, and device validation.
