# Next work, in priority order

1. **Capture real Windows UIA trees and verified trajectories** on the user's
   PC with Spotify, Claude, Zen and Explorer open and signed in where needed.
   Enable the local JSONL recorder with `--trajectories PATH` on
   `python -m flyboard.app`. It records redacted control structure and
   outcomes, not screenshots, titles, labels or field values. Where training
   needs labels, collect separate, reviewed fixtures using non-sensitive
   examples; remove account information and private content before upload.
2. **Gate L11 next-action prediction** using the
   [Kaggle notebook](../notebooks/kaggle_l11.ipynb) and frozen synthetic
   holdout. Compare the exported GGUF to L9 on the same benchmarks; do not
   promote it based on synthetic results alone.
3. **Validate the loop on Windows** with real UIA after installing the local
   models. Test navigation, typing, stale focus, ambiguity, Pause/F11,
   confirmation and verifier failure. Measure from speech end to verified
   outcome separately from per-step model latency.
   First Windows issue: on the CPU-only test PC, Firefox search (“pesquise
   gatos fofos”, 660 ms) and opening GitHub (“abra o site github.com”, 630 ms)
   left the old URL visible. Capture focus and URL around Ctrl+L, literal typing
   and Enter to distinguish focus, input and commit failures. Also re-test
   switching to a tab absent from the initial tree (resnapshot or bounded
   Ctrl+Tab), and RichEditD2DPT dictation (untested). The reported 12.6 ms Edge
   UIA snapshot is one observation on that PC, not an end-to-end timing.
4. **Expand app coverage and replay** only with verified trajectories. Add
   apps, fallbacks and skills when the Windows evidence shows where each helps.
