# src/atlas_installer/pipeline/

`stage.py`: `main()` — assembles the stage folder step by step (product root, engine, packages, filtered tests, bank data, model, embedded Python).
`retests.py`: one-off helper that re-admits tests dropped by the earlier, too broad filter (kept verbatim; loads the original single-file script by path).
Depends on `config` and `fsutil`.
