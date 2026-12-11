Stand-ins for the modules of the shared edit foundation (SDK-2026a) that the review
of the whole change (SDK-2028, `_review.py`) calls: `_hold`, `_edits`, `_conclusions`, and `_enola` with the
`index_state` that issue adds to it. The review tests run the hooks through
`run_hook.py`, which puts this folder first on the import path. Each module
keeps only the interface the plan gives it; `fake-foundation.json` in the test's
HOME says how the index and the classifier answer.
