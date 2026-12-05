# Architecture

```
dates -> daycount -> schedule -> core.compile (scalar oracle) / core.vcompile (numpy batch) -> core.pricing / solver / risk / curve
                                      |                  |
                                  CashflowBlock     engines.scalar (reference)
                                  (flat arrays)     engines.batch  (numpy, length-bucketed)
                                                    engines.replay (incremental ticks)
models (pydantic, frozen)   service (load JSON/CSV, per-bond errors)   cli / api
elasticity (independent)    bench (harness + environment capture)
```

Rules: dates are touched only up to `compile_cashflows`; pricing code sees arrays; all failures are
typed `BondPXError`s; identical input gives byte-identical output (tested across processes).

**Memory bound.** A `BatchBook` stores N x longest-schedule floats (16 bytes per slot). Books over
`DEFAULT_MAX_BYTES` (1 GiB) raise `CapacityError`; `engines.iter_books` / `dirty_from_yields_sliced` split
any book into length-grouped slices under the budget. Working peak is about 2-3x the budget (temporaries).
