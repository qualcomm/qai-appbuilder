// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// =============================================================================
// i18n locale sub-file — 手工维护，UTF-8（无 BOM）。
//
// modeIntro (Plan §7 decision 5 — C+D): the collapsible mode-intro card
// rendered by ChatMessageList at the top of the message list when the tab
// is in App Builder / Model Builder mode AND already has messages
// (empty-state case is covered by the mode's dedicated empty-state screen).
// =============================================================================

const modeIntro = {
  dontShowAgain: "Don't show again",
  triggerLabel: "Guide",
  appBuilder: {
    title: "App Builder — quick reference",
    subtitle: "Package trained models + pre/post-processing into an installable App Builder pack.",
    step1: "Select the imported models you want to build with from the model menu.",
    step2: "Describe what the app should do; the Agent will scaffold the code.",
    step3: "Open \"My Apps\" to run, package, or delete generated apps.",
    chipMyApps: "Open My Apps",
    chipPromote: "Promote to App Builder",
  },
  modelBuilder: {
    title: "Model Builder — quick reference",
    subtitle: "Convert a source model into a QNN/SNPE runtime pack and promote it to App Builder.",
    step1: "Upload a source model or point at a workspace directory.",
    step2: "Pick a quantization precision (fp16, w8a8, …).",
    step3: "Use \"Promote to App Builder\" to register the converted pack for use in App Builder mode.",
    chipPromote: "Promote to App Builder",
    emptyExamplesTitle: "Try one of these",
    ex1Label: "Convert an ONNX model to w8a8",
    ex1Prompt: "Convert my ONNX model to a QNN DLC context binary at w8a8 precision, then validate inference on the NPU. Ask me for the model path if you need it.",
    ex2Label: "Quantize & compare accuracy",
    ex2Prompt: "Convert my model to both fp16 and w8a8, run inference on a sample input, and report the cosine similarity between the two so I can judge the accuracy drop.",
    ex3Label: "Export a converted model to App Builder",
    ex3Prompt: "I already have a converted model in my workspace. Package it into an app_pack and promote it to App Builder so I can build an app on top of it.",
  },
  code: {
    title: "Code mode — quick reference",
    subtitle: "Let the model read your codebase and help you analyze, modify, or generate code. Works with any OpenAI-compatible API.",
    step1: "Pick a persona to steer the model's focus (reviewer, refactorer, tester, …).",
    step2: "Upload files or paste a Git repo URL so the model has the code context.",
    step3: "Describe the task in chat; the model reads the code and suggests edits or patches.",
    chipPersona: "Pick a persona",
    chipContext: "Upload code / repo",
  },
};

export default modeIntro;
