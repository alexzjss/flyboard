# Flyboard development handoff

Flyboard is a local Windows copilot. Optimize for verified actions, not merely
for generating syntactically valid commands. See [roadmap](docs/ROADMAP.md) and
[architecture](docs/ARCHITECTURE.md).

## Architecture and repository map

- `flyboard/app/` assembles the runtime; `flyboard/speech/` handles local VAD,
  STT, push-to-talk and hands-free capture. F11 mutes, Pause stops.
- `flyboard/router/`: L0 replays scoped skills; L1 handles deterministic PT/EN
  rules; L2 uses the local L9 text policy; L2v grounds a visible control when
  allowed; L4 abstains/asks. Do not assume there is a production L3 policy.
- `flyboard/dsl/` parses/checks Fly. The in-app experimental path uses
  `flyboard/router/next_step.py` and the L9 adapter in `flyboard/models/llama.py`.
  It acts one step at a time on semantic controls, not arbitrary shell commands.
- `flyboard/executor.py` applies risk gates from `core/safety.py` and checks
  effects with `verifier.py`. Don't report unverified effects as success.
  `flyboard/skills/compiler.py` generalizes verified programs when selectors
  and scope are stable.
- `flyboard/platform/` maps Windows UIA and Chromium to the shared graph.
  System actions are typed and allowlisted in `flyboard/core/system.py`.

## Windows setup and local checks

From Command Prompt, at the repo root:

```bat
scripts\install_windows.cmd
scripts\start_flyboard.cmd -NoGui
```

See [model setup](eval/README-Fly.md) for the private vision dataset option.
For development: `python -m pip install -e ".[test]"`, install Chromium
with `python -m playwright install chromium`, then run
`python -m pytest -q` and `python -m ruff check .`.
On Windows also run `python -m pytest -q tests/contract --platform=windows`.
Linux fakes are not a substitute for those contracts.

## Train → export → gate → promote

Use `notebooks/kaggle_train.ipynb` and `train/fly_l7_kaggle.py` with
`--curriculum l9` for the existing text recipe. Manual workflow:
`train.fly_data` → `train.fly_sft` → `export.gguf`. Keep training,
calibration and test examples separate. The private GGUF datasets (including
L10 and L2v-2), export commands and reproduced benchmarks are linked in
[eval/README-Fly.md](eval/README-Fly.md). Access needs an authorized Kaggle account.

Use `eval/fly_benchmark.py` and the independent cases in `eval/fly_architect.py`
to compare candidates against the current artifact. Gate on verified final
state, literal preservation, abstention, risk, and regression by step count;
report latency and coverage too. L10 was not promoted after scoring 39/40 on
the four-step CPU fixture versus L9's 40/40. Runtime base thresholds in
`flyboard/router/base.py`: L0 0.9, L1 0.75, L2 0.6, L2v 0.5, adjusted by risk.
These are distinct from the vision locator's conservative 1.0 threshold.
Calibrate on the exact model/quantization before changing deployment defaults
or the pinned artifacts in `scripts/fetch_models.py`. No L11 promotion.

For experimental next-step training from the L9 adapter, use
`notebooks/kaggle_l11.ipynb`, submitted privately with
`python -m scripts.push_l11_kaggle`. See [L11 data and gates](eval/README-Fly.md#l11-experimental).
The native trajectory log is redacted: ingest it for structural counts,
not for supervision unless the missing fields were explicitly reviewed.

The user-reported Windows 11 GTX 1650 Super result: L9 Q4 110–125 ms warm,
380 ms first call (16 tokens), ~166 tok/s. 2717/4096 MiB was whole-desktop VRAM
with L9 and STT, not model-only. The Linux T4 benchmark was headless Chromium,
no STT: dedicated L9 p50 117.19 ms, p95 428.20 ms, not comparable end-to-end.
The Linux dev VM and fake pipeline are for functional tests, not PC timing.

## Adding an app

Add aliases and process identity to `core/system.py`, a verified launch
target in `platform/windows_system.py`, and enable renderer accessibility
only for applicable executable launches. Never silently restart an open app.
Add PT/EN rules in `router/rules.py` only for deterministic actions. Add a fake
and a Windows contract, then cover representative goals, ambiguity, abort and
verified outcomes in eval. Prefer real runtime IDs and semantic targets over
fixed coordinates or window titles.
