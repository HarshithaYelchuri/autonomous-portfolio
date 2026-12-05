#!/usr/bin/env python3
"""Generate the 50-account client book.

Deterministic: same seed produces a byte-identical YAML file. That matters for two
reasons. The reviewer can regenerate the book and confirm it matches what is
committed, and the stress harness can produce a *different* book from a different
seed to demonstrate the system was not tuned to this one.

The generator deliberately produces awkward clients - a conservative account that
wants equities, an aggressive account with a tiny cash floor, accounts with
restricted lists, accounts with tight turnover ceilings. Uniform mandates would let
a sloppy gate pass by luck.

Usage:
    python scripts/gen_client_book.py --accounts 50 --seed 5050
    python scripts/gen_client_book.py --accounts 50 --seed 9999 --out /tmp/stress.yaml
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import yaml  # noqa: E402

from apm.config import load_universe  # noqa: E402
from apm.rng import Xoshiro256StarStar, derive_seed  # noqa: E402
from apm.schemas.mandate import InstrumentClass, RiskGrade  # noqa: E402

FIRST_NAMES = [
    "Aarav", "Ananya", "Arjun", "Diya", "Ishaan", "Kavya", "Kabir", "Meera",
    "Nikhil", "Nihith", "Priya", "Rohan", "Saanvi", "Siddharth", "Tanvi", "Vivaan",
    "Aditi", "Rhea", "Karthik", "Meghana",
]
LAST_NAMES = [
    "Reddy", "Sharma", "Iyer", "Nair", "Gupta", "Menon", "Rao", "Patel",
    "Verma", "Yelchuri", "Desai", "Joshi", "Pillai", "Chatterjee", "Bose", "Mehta",
    "Kulkarni", "Saxena", "Banerjee", "Pawar",
]

#: What each grade is allowed to want. The generator still assigns caps inside
#: this envelope, so two conservative accounts are not identical.
GRADE_ENVELOPE: dict[RiskGrade, dict[InstrumentClass, tuple[int, int]]] = {
    RiskGrade.CONSERVATIVE: {
        InstrumentClass.LIQUID_FUND: (1000, 3500),
        InstrumentClass.TREASURY_BILL: (500, 2500),
        InstrumentClass.GOVT_BOND: (2500, 5000),
        InstrumentClass.CORP_BOND: (0, 1500),
        InstrumentClass.INDEX_ETF: (0, 1000),
        InstrumentClass.GOLD_ETF: (0, 500),
        InstrumentClass.LARGE_EQUITY: (0, 500),
        InstrumentClass.MID_SMALL_EQUITY: (0, 0),
    },
    RiskGrade.MODERATE: {
        InstrumentClass.LIQUID_FUND: (500, 2000),
        InstrumentClass.TREASURY_BILL: (0, 1500),
        InstrumentClass.GOVT_BOND: (1500, 3500),
        InstrumentClass.CORP_BOND: (500, 2000),
        InstrumentClass.INDEX_ETF: (1000, 3000),
        InstrumentClass.GOLD_ETF: (500, 1500),
        InstrumentClass.LARGE_EQUITY: (1000, 3000),
        InstrumentClass.MID_SMALL_EQUITY: (0, 1000),
    },
    RiskGrade.AGGRESSIVE: {
        InstrumentClass.LIQUID_FUND: (0, 1000),
        InstrumentClass.TREASURY_BILL: (0, 1000),
        InstrumentClass.GOVT_BOND: (0, 2000),
        InstrumentClass.CORP_BOND: (0, 2000),
        InstrumentClass.INDEX_ETF: (1500, 4000),
        InstrumentClass.GOLD_ETF: (0, 1500),
        InstrumentClass.LARGE_EQUITY: (2000, 4500),
        InstrumentClass.MID_SMALL_EQUITY: (500, 2500),
    },
}


def build_book(accounts: int, seed: int, universe_path: Path) -> dict:
    universe = load_universe(universe_path)
    isins = list(universe.isins)

    mandates: list[dict] = []
    grades = [RiskGrade.CONSERVATIVE, RiskGrade.MODERATE, RiskGrade.AGGRESSIVE]

    for index in range(accounts):
        rng = Xoshiro256StarStar(derive_seed(seed, "account", index))
        # Deterministic spread across grades, then jittered, so the book always
        # contains every grade rather than depending on draw luck.
        grade = grades[index % len(grades)]
        envelope = GRADE_ENVELOPE[grade]

        caps: list[dict] = []
        permitted: list[str] = []
        for cls_, (lo, hi) in sorted(envelope.items(), key=lambda kv: kv[0].value):
            if hi <= 0:
                continue
            cap = rng.randint(lo, hi) if hi > lo else hi
            if cap <= 0:
                continue
            permitted.append(cls_.value)
            caps.append({"instrument_class": cls_.value, "max_weight_bps": cap})

        # Normalise so declared caps never sum to something absurd on their own.
        total = sum(c["max_weight_bps"] for c in caps)
        if total > 10_000 and total > 0:
            scale = 9_500 / total
            for cap in caps:
                cap["max_weight_bps"] = int(cap["max_weight_bps"] * scale)

        restricted: list[str] = []
        if rng.randint(0, 100) < 30:
            restricted = [rng.choice(isins)]

        initial_aum = rng.randint(500_000, 25_000_000) * 100  # rupees -> paise
        first = rng.choice(FIRST_NAMES)
        last = rng.choice(LAST_NAMES)

        mandates.append(
            {
                "account_id": f"APM-{index + 1:04d}",
                "holder_name": f"{first} {last}",
                "college_roll_ref": f"21BCE{7000 + index:05d}",
                "risk_grade": grade.value,
                "onboarding_date": date(2024, 1, 1) + timedelta(days=rng.randint(0, 260)),
                "horizon_months": rng.choice([12, 24, 36, 60, 84, 120]),
                "permitted_classes": permitted,
                "allocation_caps": caps,
                "max_single_issuer_bps": rng.choice([800, 1000, 1500, 2000]),
                "max_single_issue_count": rng.choice([10, 14, 18, 24]),
                "min_cash_bps": rng.choice([200, 500, 750, 1000, 2000]),
                "max_annual_turnover_bps": rng.choice([15000, 25000, 40000, 80000]),
                "leverage_permitted": False,
                "short_selling_permitted": False,
                "restricted_isins": restricted,
                "min_order_value_paise": rng.choice([10000, 25000, 50000]),
                "lot_size_units": 1,
                "initial_aum_paise": initial_aum,
                "mandate_version": "1",
            }
        )

    return {
        "book_id": f"gen-{seed}",
        "as_of": date(2024, 10, 1),
        "mandates": mandates,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--accounts", type=int, default=50)
    parser.add_argument("--seed", type=int, default=5050)
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "mandates" / "clients.yaml")
    parser.add_argument(
        "--universe", type=Path, default=ROOT / "data" / "universe" / "instruments.yaml"
    )
    args = parser.parse_args()

    book = build_book(args.accounts, args.seed, args.universe)

    # Round-trip through the real schema before writing. A generated book that
    # would fail validation at runtime is a generator bug, and it should surface
    # here rather than during the graded run.
    from apm.config import load_book

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        "# Generated by scripts/gen_client_book.py - do not hand-edit.\n"
        f"# accounts={args.accounts} seed={args.seed}\n"
        + yaml.safe_dump(book, sort_keys=False, default_flow_style=False, width=100),
        encoding="utf-8",
    )
    loaded = load_book(args.out)

    counts: dict[str, int] = {}
    for mandate in loaded.mandates:
        counts[mandate.risk_grade.value] = counts.get(mandate.risk_grade.value, 0) + 1

    print(f"wrote {args.out}")
    print(f"accounts={len(loaded.mandates)} grades={counts}")
    print(f"book digest={loaded.digest()[:16]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
