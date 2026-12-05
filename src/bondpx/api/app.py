"""Thin HTTP layer over the same engine the CLI uses (needs the 'api' extra).

``GET /`` serves the single-page UI; ``POST /price`` returns the price and risk numbers;
``POST /analyze`` adds the cash-flow table and a price-yield curve for the chart.
"""
from __future__ import annotations

from datetime import date
from importlib import resources

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

from ..core import compile_cashflows, dirty_from_yield
from ..engines.scalar import price_bond
from ..errors import BondPXError, ValidationError
from ..models import parse_quote, parse_termsheet

app = FastAPI(title="bondpx", version="1.0.0")


class PriceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    termsheet: dict
    quote: dict
    settlement: date
    basis: str = "scheduled"


class AnalyzeRequest(PriceRequest):
    curve_points: int = Field(default=61, ge=5, le=401)
    curve_halfwidth: float = Field(default=0.04, gt=0.0, le=0.5)  # yield range = ytm +/- this


def _http(exc: BondPXError) -> HTTPException:
    return HTTPException(status_code=422, detail={"error": type(exc).__name__, "message": str(exc)})


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return resources.files("bondpx.api").joinpath("static/index.html").read_text(encoding="utf-8")


@app.get("/presets")
def presets() -> list:
    import json

    return json.loads(resources.files("bondpx.api").joinpath("static/presets.json").read_text(encoding="utf-8"))


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/price")
def price(req: PriceRequest) -> dict:
    try:
        r = price_bond(parse_termsheet(req.termsheet), req.settlement, parse_quote(req.quote), basis=req.basis)
    except BondPXError as exc:
        raise _http(exc) from exc
    return r.as_dict()


@app.post("/analyze")
def analyze(req: AnalyzeRequest) -> dict:
    try:
        ts = parse_termsheet(req.termsheet)
        res = price_bond(ts, req.settlement, parse_quote(req.quote), basis=req.basis)
        block = compile_cashflows(ts, req.settlement, req.basis)  # type: ignore[arg-type]
        f = float(block.freq)
        base = 1.0 + res.ytm / f
        flows = [
            {"date": d.isoformat(), "amount": float(c), "exponent": float(e), "pv": float(c) * base ** (-float(e))}
            for d, c, e in zip(block.pay_dates, block.cf.tolist(), block.exponents.tolist())
        ]
        lo = max(res.ytm - req.curve_halfwidth, -f + 0.01)
        hi = res.ytm + req.curve_halfwidth
        n = req.curve_points
        ys, ps = [], []
        for i in range(n):
            y = lo + (hi - lo) * i / (n - 1)
            try:
                ps.append(dirty_from_yield(block, y) - block.accrued)
                ys.append(y)
            except BondPXError:
                continue  # near the compounding limit: leave the point out, never plot a wrong one
        if len(ys) < 2:
            raise ValidationError("could not build a price-yield curve for this bond")
    except BondPXError as exc:
        raise _http(exc) from exc
    return {"result": res.as_dict(), "cashflows": flows, "curve": {"yields": ys, "clean": ps}}
