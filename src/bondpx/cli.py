"""Command line: ``bondpx run``, ``price``, ``bench``, ``bench-ql``, ``serve``."""
from __future__ import annotations

import csv
import json
import time
from datetime import date
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from .elasticity import estimate_elasticity
from .errors import BondPXError
from .service import load_curve, load_quotes, load_rfq, load_termsheets, price_portfolio

app = typer.Typer(add_completion=False, no_args_is_help=True, help="bondpx - deterministic bond pricing engine")
console = Console(width=max(Console().width, 125))
DEFAULT_SETTLEMENT = "2026-12-07"


def _date(s: str) -> date:
    try:
        return date.today() if s == "today" else date.fromisoformat(s)
    except ValueError as exc:
        raise typer.BadParameter(f"settlement must be YYYY-MM-DD or 'today': {s!r}") from exc


def _find(data: Path, stem: str) -> Path | None:
    for ext in ("json", "csv"):
        p = data / f"{stem}.{ext}"
        if p.exists():
            return p
    return None


def _batch_cross_check(termsheets, results, sd, basis) -> None:
    """Reprice the whole book through the vectorised batch engine at each bond's solved yield and
    report the largest difference from the per-bond engine (the I11 invariant, shown in the demo)."""
    import numpy as np

    from .engines import BatchBook, dirty_from_yields

    by_id = {t.id: t for t in termsheets}
    priced = [r for r in results if r.bond_id in by_id]
    if not priced:
        return
    book = BatchBook.from_terms([by_id[r.bond_id] for r in priced], sd, basis, on_error="skip")  # type: ignore[arg-type]
    src = book.source_index if book.source_index is not None else np.arange(len(book))
    y = np.array([priced[int(i)].ytm for i in src])
    want = np.array([priced[int(i)].dirty for i in src])
    diff = float(np.max(np.abs(dirty_from_yields(book, y) - want))) if len(book) else 0.0
    console.print(f"[bold]Batch engine[/bold] repriced the same {len(book)} bonds: max |difference| vs per-bond "
                  f"engine = {diff:.1e}")


@app.command()
def run(
    data: Path = typer.Option(Path("data/samples"), "--data", help="Folder with termsheets.json|csv, quotes.json, curve.json"),
    settlement: str = typer.Option(DEFAULT_SETTLEMENT, help="YYYY-MM-DD or 'today'"),
    out: Path = typer.Option(Path("out"), help="Output folder"),
    basis: str = typer.Option("scheduled", help="Discount basis: scheduled | payment"),
    show: int = typer.Option(12, help="Rows to print"),
) -> None:
    """Price every bond in DATA and write results.json / results.csv; then run the demos."""
    try:
        sd = _date(settlement)
        ts_path = _find(data, "termsheets")
        if ts_path is None:
            raise typer.BadParameter(f"no termsheets.json or termsheets.csv in {data}")
        termsheets, bad_rows, inline = load_termsheets(ts_path)
        q_path = data / "quotes.json"
        quotes = {**inline, **(load_quotes(q_path) if q_path.exists() else {})}
        c_path = data / "curve.json"
        curve = load_curve(c_path) if c_path.exists() else None
    except BondPXError as exc:
        console.print(f"[red]input error:[/red] {exc}")
        raise typer.Exit(2)

    t0 = time.perf_counter()
    res = price_portfolio(termsheets, quotes, sd, curve, basis)
    dt = time.perf_counter() - t0
    errors = [*bad_rows, *res.errors]

    rows = [r.as_dict() for r in res.results]
    try:
        out.mkdir(parents=True, exist_ok=True)
        (out / "results.json").write_text(json.dumps({"settlement": sd.isoformat(), "results": rows,
                                                       "errors": [{"id": i, "error": e} for i, e in errors]}, indent=2) + "\n")
        if rows:
            with (out / "results.csv").open("w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows({**r, "warnings": "; ".join(r["warnings"])} for r in rows)
    except OSError as exc:
        console.print(f"[red]cannot write results to {out}:[/red] {exc}")
        raise typer.Exit(2)

    tbl = Table(title=f"Priced {len(rows)} bonds on {sd} in {dt*1000:.1f} ms ({len(errors)} rejected)")
    for col in ("bond", "clean", "accrued", "ytm %", "mod dur", "convexity", "dv01", "elast", "z-spr bp"):
        tbl.add_column(col, justify="right", no_wrap=True)
    for r in res.results[:show]:
        tbl.add_row(r.bond_id, f"{r.clean:.4f}", f"{r.accrued:.4f}", f"{r.ytm*100:.4f}", f"{r.modified_duration:.3f}",
                    f"{r.convexity:.2f}", f"{r.dv01:.5f}", f"{r.yield_elasticity:.3f}",
                    "-" if r.z_spread is None else f"{r.z_spread*1e4:.1f}")
    console.print(tbl)
    _batch_cross_check(termsheets, res.results, sd, basis)
    warned = [r for r in res.results if r.warnings]
    if warned:
        console.print(f"[yellow]note[/yellow] {len(warned)} bond(s): {warned[0].warnings[0]} (each listed in results.json)")
    for i, e in errors[:10]:
        console.print(f"[yellow]rejected[/yellow] {i}: {e}")


    rfq_path = _find(data, "rfq")
    try:
        if rfq_path is not None:
            prices, qtys = load_rfq(rfq_path)
            fit = estimate_elasticity(prices, qtys)
            console.print(f"[bold]Demand elasticity[/bold] ({len(prices)} RFQs from {rfq_path.name}): {fit.elasticity:.3f} "
                          f"95% CI [{fit.ci95[0]:.3f}, {fit.ci95[1]:.3f}], {'elastic' if fit.is_elastic else 'inelastic'}; "
                          f"a 1% price cut changes revenue by {fit.revenue_change_pct(-1):+.2f}%; R2={fit.r_squared:.2f}")
        else:
            from .elasticity import engine_rfq, expected_r_squared
            from .models import parse_termsheet as _parse

            demo = _parse({"id": "RFQ-DEMO", "issue_date": "2023-06-15", "maturity": "2033-06-15", "coupon_rate": 0.0725,
                           "frequency": 2, "day_count": "ACT_ACT_ICMA", "calendar": "WEEKENDS"})
            p, q, lsd = engine_rfq(demo, date(2026, 12, 7), seed=2026, n=500, true_elasticity=-1.8)
            fit = estimate_elasticity(p, q)
            console.print(f"[bold]Demand elasticity[/bold] (SYNTHETIC DEMO, independent of --data: no rfq.csv/json found; "
                          f"true -1.80): {fit.elasticity:.3f} 95% CI [{fit.ci95[0]:.3f}, {fit.ci95[1]:.3f}], "
                          f"{'elastic' if fit.is_elastic else 'inelastic'}; a 1% price cut changes revenue by "
                          f"{fit.revenue_change_pct(-1):+.2f}%")
            console.print(f"  R2={fit.r_squared:.2f} is low by design (quotes stay within ~{lsd*100:.1f}% of par while demand "
                          f"is noisy; the data allow R2={expected_r_squared(-1.8, lsd, 0.25):.2f}). The slope is what matters: "
                          f"its CI is +/-{(fit.ci95[1]-fit.ci95[0])/2:.2f}.")
    except BondPXError as exc:
        console.print(f"[yellow]elasticity skipped:[/yellow] {exc}")
    from .bench.harness import quick_replay
    console.print(f"[bold]Tick replay[/bold]: {quick_replay():,.0f} ticks/s (incremental repricing, 1,000 bonds)")
    console.print(f"results written to {out}/")
    if not rows:
        console.print("[red]no bond was priced[/red] (check --settlement, quotes.json and the rejected rows above)")
        raise typer.Exit(1)


@app.command()
def price(
    termsheet: Path = typer.Argument(..., help="JSON file with ONE term sheet object"),
    settlement: str = typer.Option(DEFAULT_SETTLEMENT),
    yield_: float | None = typer.Option(None, "--yield"),
    clean: float | None = typer.Option(None),
    dirty: float | None = typer.Option(None),
) -> None:
    """Price a single bond from a yield, clean price or dirty price."""
    from .engines.scalar import price_bond
    from .models import parse_quote, parse_termsheet

    given = [(k, v) for k, v in (("yield", yield_), ("clean_price", clean), ("dirty_price", dirty)) if v is not None]
    if len(given) != 1:
        raise typer.BadParameter("give exactly one of --yield, --clean, --dirty")
    try:
        raw = json.loads(termsheet.read_text())
        r = price_bond(parse_termsheet(raw), _date(settlement), parse_quote({"type": given[0][0], "value": given[0][1]}))
    except (BondPXError, OSError, json.JSONDecodeError) as exc:
        console.print(f"[red]error:[/red] {exc}")
        raise typer.Exit(2)
    console.print_json(json.dumps(r.as_dict()))


@app.command()
def bench(
    n: int = typer.Option(100_000, help="Bonds in the synthetic book"),
    ticks: int = typer.Option(2_000_000, help="Ticks to replay"),
    out: Path = typer.Option(Path("out/bench.json")),
    seed: int = 1,
) -> None:
    """Throughput / latency benchmark with environment capture."""
    from .bench.harness import run_bench
    report = run_bench(n=n, ticks=ticks, seed=seed)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n")
    console.print_json(json.dumps(report))


@app.command("bench-ql")
def bench_ql(
    n: int = typer.Option(10_000, help="Bonds to price with both engines"),
    out: Path = typer.Option(Path("bench/ql_comparison.json")),
    seed: int = 1,
    runs: int = typer.Option(3, help="Independent repeats of the whole comparison (run-to-run spread)"),
) -> None:
    """Speed + agreement comparison against QuantLib (dev dependency) on the same bonds."""
    from .bench.ql_compare import run_ql_compare

    reports = [run_ql_compare(n=n, seed=seed) for _ in range(max(1, runs))]
    report = reports[-1]
    stages = ("setup", "price_from_yield", "yield_from_price", "end_to_end_setup_plus_price")
    report["across_runs"] = {
        "runs": len(reports),
        "note": "Each run's speedup CI covers noise within that run only; this is the spread between runs.",
        **{k: {"speedups": [r[k]["speedup"] for r in reports],
               "min": min(r[k]["speedup"] for r in reports), "max": max(r[k]["speedup"] for r in reports)}
           for k in stages},
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n")
    console.print_json(json.dumps(report))


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Start the thin HTTP API (needs the 'api' extra)."""
    import uvicorn
    uvicorn.run("bondpx.api.app:app", host=host, port=port)


if __name__ == "__main__":  # pragma: no cover
    app()
