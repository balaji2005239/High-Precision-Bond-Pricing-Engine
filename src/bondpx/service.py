"""Input loading (JSON / CSV) and portfolio pricing with per-bond typed errors."""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .core import ZeroCurve
from .engines.scalar import PriceResult, price_bond
from .errors import BondPXError, ValidationError
from .models import TermSheet, parse_quote, parse_termsheet

_NUMERIC = {"face", "coupon_rate", "frequency", "record_date_days"}
_INTEGER = {"frequency", "record_date_days"}
_BOOL = {"eom"}


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError) as exc:  # ValueError covers bad JSON and bad UTF-8
        raise ValidationError(f"cannot read {path}: {exc}") from exc


def load_termsheets(path: Path) -> tuple[list[TermSheet], list[tuple[str, str]], dict[str, dict]]:
    """Return (valid term sheets, [(id, error)] for rejected rows, inline quotes from CSV columns)."""
    path = Path(path)
    rows: list[dict]
    inline_quotes: dict[str, dict] = {}
    if path.suffix.lower() == ".csv":
        try:
            with path.open(newline="", encoding="utf-8-sig") as fh:
                rows = [dict(r) for r in csv.DictReader(fh)]
        except (OSError, ValueError, csv.Error) as exc:
            raise ValidationError(f"cannot read {path}: {exc}") from exc
        for r in rows:
            for k in list(r):
                v = r[k]
                if v is None or v == "":
                    del r[k]
                elif k in _NUMERIC:
                    try:
                        r[k] = int(v) if k in _INTEGER else float(v)
                    except ValueError:
                        pass  # left as text: the model rejects it with a field-named error
                elif k in _BOOL:
                    r[k] = str(v).strip().lower() in {"1", "true", "yes"}
                elif k == "amortization":
                    try:
                        r[k] = json.loads(v)
                    except json.JSONDecodeError:
                        pass  # left as text: only this row is rejected, with a field-named error
            if "quote_type" in r and "quote_value" in r:
                try:
                    inline_quotes[r.get("id", "")] = {"type": r.pop("quote_type"), "value": float(r.pop("quote_value"))}
                except ValueError:
                    r.pop("quote_value", None)
    else:
        rows = _read_json(path)
        if not isinstance(rows, list):
            raise ValidationError(f"{path}: expected a JSON list of term sheets")
    good, bad = [], []
    seen: set[str] = set()
    for raw in rows:
        try:
            ts = parse_termsheet(raw)
            if ts.id in seen:
                raise ValidationError(f"duplicate bond id {ts.id!r}")
            seen.add(ts.id)
            good.append(ts)
        except BondPXError as exc:
            bad.append((str(raw.get("id", "?")) if isinstance(raw, dict) else "?", str(exc)))
    return good, bad, inline_quotes


def load_rfq(path: Path) -> tuple[list[float], list[float]]:
    """Read RFQ observations: JSON ``[{"price": p, "quantity": q}, ...]`` or CSV with price,quantity columns."""
    path = Path(path)
    if path.suffix.lower() == ".csv":
        try:
            with path.open(newline="", encoding="utf-8-sig") as fh:
                rows = [dict(r) for r in csv.DictReader(fh)]
        except (OSError, ValueError, csv.Error) as exc:
            raise ValidationError(f"cannot read {path}: {exc}") from exc
    else:
        rows = _read_json(path)
    if not isinstance(rows, list):
        raise ValidationError(f"{path}: expected a list of {{price, quantity}} rows")
    try:
        return [float(r["price"]) for r in rows], [float(r["quantity"]) for r in rows]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValidationError(f"{path}: every row needs numeric 'price' and 'quantity' ({exc!r})") from exc


def load_quotes(path: Path) -> dict[str, dict]:
    raw = _read_json(Path(path))
    if not isinstance(raw, dict):
        raise ValidationError(f"{path}: expected a JSON object mapping bond id -> quote")
    return raw


def load_curve(path: Path) -> ZeroCurve:
    raw = _read_json(Path(path))
    try:
        return ZeroCurve(tuple(float(x) for x in raw["tenors"]), tuple(float(x) for x in raw["rates"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValidationError(f"{path}: curve needs numeric 'tenors' and 'rates' lists ({exc})") from exc


@dataclass
class PortfolioResult:
    results: list[PriceResult] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)


def price_portfolio(
    termsheets: list[TermSheet], quotes: dict[str, dict], settlement: date, curve: ZeroCurve | None = None,
    basis: str = "scheduled",
) -> PortfolioResult:
    out = PortfolioResult()
    for ts in termsheets:
        try:
            if ts.id not in quotes:
                raise ValidationError(f"no quote for bond {ts.id!r}")
            out.results.append(price_bond(ts, settlement, parse_quote(quotes[ts.id]), curve, basis))
        except BondPXError as exc:
            out.errors.append((ts.id, f"{type(exc).__name__}: {exc}"))
    return out
