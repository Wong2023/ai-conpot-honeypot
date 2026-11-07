Local drum boiler GGUF testing

The downloaded publisher GGUF and official llama.cpp CPU runtime live entirely
inside this project data folder. Nothing is installed globally or connected to
Conpot. The completed numerical report is in numerical-checks-gguf-01.

Result: 46 predictions, zero full joint numerical passes. Both generated-history
sequences stopped on a missing controller-memory object, under their fixed
stopping rule. The other 16 planned steps were not attempted. Numerical scoring
and saved-history audits passed. This artifact is not qualified as a numerical
boiler simulator under those checks. Final heldout data remain untouched.

To repeat the first numerical case, open PowerShell in this folder and run:
    .\test-gguf.ps1

Choose another independent case (0 to 15):
    .\test-gguf.ps1 -CaseIndex 7

Each run uses the exact raw training prompt, prints the response and numerical
checks, and saves its own folder under manual-gguf-tests. It closes its own model
process when finished. Allow at least 3.5 GiB available RAM before startup. Its
native model process has a 3 GiB resident-page cap and uses existing Windows
paging; a low-memory guard can stop a prediction. It does not close other apps.
Run one test at a time. The full study has finished and its model process closed.

The first identical-prompt smoke took 27.49 s versus the saved original NF4
prediction's 234.37 s (8.53 times faster on that one case, similar token counts).
Its numeric output differed and failed the fixed numerical limits. Speed is
separate from numerical accuracy. See the completed report before using this
model for a process simulation. The reusable launcher's verified repeat with the
cap from startup took 21.55 s, peaked at 3.067 GiB total process memory and retained
at least 1.853 GiB free RAM. Its output tokens and score match the study exactly.

Model revision: 3e9fb98effd8ef2f450b614350dc1e93650a7a0a
File: Llama-3.2-3B.Q4_K_M.gguf
SHA256: 5e9b06eb6db28fde47ec95e2c5d77e09e05754733ed4192accba1092450d522a
Runtime: official llama.cpp b12110 CPU Windows x64 (verified release archive).
The publisher's exact export/merge lineage is not recorded. These are results
for this downloaded artifact, not proof of a quantization-only effect.
