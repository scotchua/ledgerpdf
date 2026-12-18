# Defect Register — LedgerPDF Advanced Fillable Forms (`FORM-04` & `FORM-05`)

Tracks material defects found during baseline reproduction, implementation, corpus testing, oracle mutation checks, and multi-reader/Electron verification.

| ID | Phase | Component | Description | Status | Evidence / Resolution |
|---|---|---|---|---|---|
| DEF-001 | Phase 1 (Baseline) | `app/scripts/verify-form-copy-hidden.py` | Baseline hidden Electron CDP check requires system Python 3.14 (`python3`) where `playwright` is installed rather than `engine/.venv/bin/python` (per `requirements.txt` separation of packaging venv vs validation/UI harness). | Resolved (Env) | Run hidden Electron tests with `python3` while passing `ENGINE/.venv/bin/python` internally as documented in `verify-form-copy-hidden.py`. |
| DEF-002 | Phase 1 (Worktree Setup) | `app/node_modules` | Cloning `node_modules` with stale `.vite` cache / nested `node_modules/node_modules` triggered duplicate React copies under Vite dev server (`Invalid hook call`). | Resolved | Removed `app/node_modules/node_modules` and `app/node_modules/.vite` inside the isolated worktree; `verify-form-copy-hidden.py` then passed cleanly. |
