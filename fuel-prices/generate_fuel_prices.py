#!/usr/bin/env python3
"""Reproduce a synthetic daily non-metropolitan BC pump-price scenario.

Input observations are Vancouver monthly tax-inclusive pump prices. Daily
variation is a bounded seeded scenario, not an observed local price history.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
from datetime import date, timedelta
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import textwrap

HERE = Path(__file__).resolve().parent
FUELS = ("gasoline", "diesel")
FIRST = date(2015, 1, 1)
LAST = date(2017, 12, 31)
DEFAULT_SEED = 20261204
CENT = Decimal("0.01")  # One hundredth of a Canadian cent per litre.
MODEL = {
    "shared": {"rho": 0.85, "innovation_sd_cents_per_litre": 0.65, "bound_cents_per_litre": 3.0},
    "fuel_specific": {"rho": 0.60, "innovation_sd_cents_per_litre": 0.35, "bound_cents_per_litre": 1.0},
    "initial_state": 0.0,
    "within_month_mean": 0.0,
    "total_daily_deviation_bound_cents_per_litre": 4.0,
}


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def dates():
    return [FIRST + timedelta(days=i) for i in range((LAST - FIRST).days + 1)]


def load_inputs(monthly, provenance):
    metadata = json.loads(provenance.read_text())
    assert sha256(monthly) == metadata["extract"]["sha256"], "Monthly source extract changed"
    with monthly.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        assert reader.fieldnames == ["month", "gasoline_cents_per_litre", "diesel_cents_per_litre"]
        rows = list(reader)
    expected = [f"{year}-{month:02d}" for year in range(2015, 2018) for month in range(1, 13)]
    assert [r["month"] for r in rows] == expected
    tax = metadata["tax_model"]
    gst = Decimal(tax["gst_fraction"])
    targets = {}
    adjustments = {}
    for fuel in FUELS:
        old = Decimal(tax[f"vancouver_provincial_{fuel}_cents_per_litre"])
        new = Decimal(tax[f"rest_of_bc_provincial_{fuel}_cents_per_litre"])
        adjustments[fuel] = (new - old) * (1 + gst)
        assert adjustments[fuel] == -Decimal(tax["pump_price_difference_cents_per_litre"])
    for row in rows:
        targets[row["month"]] = {}
        for fuel in FUELS:
            source = Decimal(row[f"{fuel}_cents_per_litre"])
            assert source > 0
            # Algebraically equivalent to removing GST, replacing regional motor
            # taxes, and reapplying GST. Shared carbon/federal levies stay inside
            # the baseline; they are neither removed nor added a second time.
            target = source + adjustments[fuel]
            assert target == target.quantize(CENT), "Target needs finer CSV precision"
            targets[row["month"]][fuel] = target
    return rows, targets, metadata, adjustments


def scenario(targets, seed):
    import numpy as np

    axis = dates()
    months = defaultdict(list)
    for i, day in enumerate(axis):
        months[day.strftime("%Y-%m")].append(i)
    seeds = np.random.SeedSequence(seed).spawn(3)

    def component(child, parameters):
        rng = np.random.Generator(np.random.PCG64(child))
        x = np.empty(len(axis), dtype="float64")
        state = MODEL["initial_state"]
        bound = parameters["bound_cents_per_litre"]
        for i in range(len(x)):
            state = float(np.clip(parameters["rho"] * state + parameters["innovation_sd_cents_per_litre"] * rng.standard_normal(), -bound, bound))
            x[i] = state
        # Raw AR state is continuous across the three years. A calendar-month
        # centering offset is then applied, followed by a common scale only if
        # centering would exceed the component's original amplitude bound.
        scales = []
        for indices in months.values():
            centered = x[indices] - x[indices].mean()
            scale = min(1.0, bound / max(float(np.max(np.abs(centered))), 1e-15))
            x[indices] = centered * scale
            scales.append(scale)
        assert max(abs(x[indices].mean()) for indices in months.values()) < 1e-12
        assert np.max(abs(x)) <= bound + 1e-12
        return x, scales

    shared, shared_scales = component(seeds[0], MODEL["shared"])
    specifics = {}
    scaling = {"shared_months_rescaled": sum(s < 1 for s in shared_scales)}
    result = np.empty((len(axis), 2), dtype="int64")
    deviations = np.empty_like(result)
    for j, fuel in enumerate(FUELS):
        specifics[fuel], factors = component(seeds[j + 1], MODEL["fuel_specific"])
        scaling[f"{fuel}_months_rescaled"] = sum(s < 1 for s in factors)
        for month, indices in months.items():
            raw = (shared[indices] + specifics[fuel][indices]) * 100
            units = np.floor(raw).astype("int64")
            remainder = int(-units.sum())
            assert 0 <= remainder <= len(indices)
            order = np.argsort(-(raw - units), kind="stable")
            units[order[:remainder]] += 1
            assert units.sum() == 0 and np.max(abs(units)) <= 400
            target_units = int(targets[month][fuel] * 100)
            result[indices, j] = target_units + units
            deviations[indices, j] = units
    assert np.min(result) > 0
    diagnostics = {
        **scaling,
        "realized_daily_deviation_lag1_correlation": {
            fuel: float(np.corrcoef(deviations[:-1, j], deviations[1:, j])[0, 1]) for j, fuel in enumerate(FUELS)
        },
        "realized_same_day_cross_fuel_deviation_correlation": float(np.corrcoef(deviations.T)[0, 1]),
        "maximum_absolute_published_deviation_cents_per_litre": float(np.max(abs(deviations)) / 100),
    }
    return axis, result, diagnostics


def fixed(integer):
    return f"{integer // 100}.{integer % 100:02d}"


def write_csv(output, axis, values):
    with output.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["date", "gasoline_price", "diesel_price"])
        writer.writerows([day.isoformat(), fixed(int(v[0])), fixed(int(v[1]))] for day, v in zip(axis, values, strict=True))


def check_csv(output, source_rows, metadata):
    """Independent Decimal readback of clocks, tax conversion and monthly means."""
    with output.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        assert reader.fieldnames == ["date", "gasoline_price", "diesel_price"]
        rows = list(reader)
    assert [r["date"] for r in rows] == [d.isoformat() for d in dates()]
    sums, counts = defaultdict(lambda: {f: Decimal(0) for f in FUELS}), defaultdict(int)
    for row in rows:
        month = row["date"][:7]
        counts[month] += 1
        for fuel in FUELS:
            assert re.fullmatch(r"\d+\.\d{2}", row[f"{fuel}_price"])
            value = Decimal(row[f"{fuel}_price"])
            assert value > 0
            sums[month][fuel] += value
    tax = metadata["tax_model"]
    gst = Decimal(tax["gst_fraction"])
    audit = []
    for row in source_rows:
        month = row["month"]
        record = {"month": month, "days": counts[month]}
        for fuel in FUELS:
            observed = Decimal(row[f"{fuel}_cents_per_litre"])
            old_tax = Decimal(tax[f"vancouver_provincial_{fuel}_cents_per_litre"])
            new_tax = Decimal(tax[f"rest_of_bc_provincial_{fuel}_cents_per_litre"])
            target = ((observed / (1 + gst) - old_tax + new_tax) * (1 + gst)).quantize(CENT)
            mean = sums[month][fuel] / counts[month]
            assert mean == target, (month, fuel, mean, target)
            assert all(abs(Decimal(r[f"{fuel}_price"]) - target) <= 4 for r in rows if r["date"].startswith(month))
            record[f"vancouver_{fuel}_cents_per_litre"] = str(observed)
            record[f"target_{fuel}_cents_per_litre"] = str(target)
            record[f"published_mean_{fuel}_cents_per_litre"] = str(mean.quantize(CENT))
        audit.append(record)
    return rows, audit


def annual_summary(rows, metadata, seed):
    annual = []
    for year in range(2015, 2018):
        selected = [r for r in rows if r["date"].startswith(str(year))]
        record = {"year": year, "days": len(selected)}
        unrounded_means = {}
        for fuel in FUELS:
            prices = [Decimal(r[f"{fuel}_price"]) for r in selected]
            unrounded_means[fuel] = sum(prices) / len(prices)
            record[f"{fuel}_price"] = float(unrounded_means[fuel].quantize(CENT))
            record[f"{fuel}_minimum"] = float(min(prices))
            record[f"{fuel}_maximum"] = float(max(prices))
        record["gasoline_minus_diesel"] = float((unrounded_means["gasoline"] - unrounded_means["diesel"]).quantize(CENT))
        annual.append(record)
    return {
        "title": "Synthetic daily non-metropolitan British Columbia pump-price scenario",
        "unit": "Canadian cents per litre, nominal dollars, including GST",
        "status": "Modelled scenario; not measured township or regional daily prices",
        "seed": seed,
        "annual_mean_basis": "Day-weighted means of the published daily CSV; equal to day-weighted tax-adjusted monthly targets",
        "difference_basis": "Gasoline minus diesel, calculated from unrounded day-weighted annual means and rounded once to0.01cent/L",
        "source_table_doi": metadata["table_doi"],
        "monthly_benchmark_geography": metadata["geography"],
        "monthly_tax_adjustment_cents_per_litre": -float(Decimal(metadata["tax_model"]["pump_price_difference_cents_per_litre"])),
        "annual": annual,
    }


def plot(output, axis, values, targets, metadata, summary, font_dir, make_png=False):
    """Retain the original ReportLab page, chart, table and crop coordinates."""
    from io import BytesIO
    import shutil
    import subprocess
    from xml.sax.saxutils import escape
    import pypdf
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import RectangleObject
    import reportlab
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    from reportlab.platypus import Paragraph

    selected_fonts, roles = [], {}
    for path in sorted(font_dir.rglob("*")):
        if path.suffix.lower() != ".ttf" or "times" not in path.name.lower():
            continue
        try:
            probe = TTFont("TNR-probe", str(path))
            name = probe.face.name.decode() if isinstance(probe.face.name, bytes) else probe.face.name
        except (RuntimeError, ValueError):
            continue
        if "timesnewroman" not in name.lower():
            continue
        role = "BoldItalic" if "bolditalic" in name.lower() else "Bold" if "bold" in name.lower() else "Italic" if "italic" in name.lower() else "Regular"
        roles[role] = path
    if not {"Regular", "Bold"} <= set(roles):
        raise ValueError(f"Times New Roman regular and bold were not found in --font-dir {font_dir}")
    aliases = {"Regular": "TNR", "Bold": "TNR-Bold", "Italic": "TNR-Italic", "BoldItalic": "TNR-BoldItalic"}
    for role, path in roles.items():
        pdfmetrics.registerFont(TTFont(aliases[role], str(path)))
        selected_fonts.append(path)
    pdfmetrics.registerFontFamily("TNR", normal="TNR", bold="TNR-Bold",
                                  italic=aliases["Italic"] if "Italic" in roles else "TNR",
                                  boldItalic=aliases["BoldItalic"] if "BoldItalic" in roles else "TNR-Bold")
    buffer = BytesIO()
    c = canvas.Canvas(buffer, pagesize=(792, 792), invariant=1, pageCompression=1)
    c.setTitle("Synthoria Township gasoline and diesel prices, 2015-2017")
    c.setSubject("Canadian cents per litre, including tax; 1,096 synthetic daily CSV values; annual arithmetic means. CSV SHA-256: " + sha256(output / "fuel-prices.csv"))
    c.setCreator("ReportLab; synthetic fuel-prices.csv")
    def draw_chart(c, *, paper=False):
        label_size = 14.60108 if paper else 11
        c.setFillColor(colors.HexColor("#222222")); c.setFont("TNR-Bold", 19)
        c.drawString(54, 746, "Synthoria Township gasoline and diesel prices, 2015-2017")
        c.setFillColor(colors.HexColor("#444444")); c.setFont("TNR", 12)
        c.drawString(54, 726, "Scenario retail prices including tax, in Canadian cents per litre")

        # Original plot box and 55-cent vertical span. Only the numerical tick range
        # changes from100..155 to80..135, keeping grid/label/group positions intact.
        x0, x1, y0, y1, low, high = 96, 738, 398, 680, 80, 135
        xp = lambda day: x0 + (day - FIRST).days * (x1 - x0) / (LAST - FIRST).days
        yp = lambda price: y0 + (price - low) * (y1 - y0) / (high - low)
        assert float(values.min() / 100) > low and float(values.max() / 100) < high
        c.setLineCap(0); c.setLineJoin(0); c.setDash()
        c.setStrokeColor(colors.HexColor("#dddddd")); c.setLineWidth(0.4)
        for tick in range(low + 10, high, 10):
            c.line(x0, yp(tick), x1, yp(tick))
        c.setStrokeColor(colors.HexColor("#444444")); c.setLineWidth(0.5)
        c.line(x0, y0, x1, y0); c.line(x0, y0, x0, y1)
        c.setFillColor(colors.HexColor("#222222")); c.setFont("TNR", label_size)
        for tick in range(low, high, 10):
            c.line(x0, yp(tick), x0 - 3, yp(tick))
            c.drawRightString(84 if paper else 89, yp(tick) - (4.0 if paper else 4.4), str(tick))
        for day in [date(2015, 1, 1), date(2015, 7, 1), date(2016, 1, 1), date(2016, 7, 1),
                    date(2017, 1, 1), date(2017, 7, 1), LAST]:
            x = xp(day); c.line(x, y0, x, y0 - 4)
            c.drawCentredString(x, 379, day.strftime("%b %Y"))
        c.drawCentredString(417, 359, "Scenario date")
        c.saveState(); c.translate(57, 539); c.rotate(90)
        c.drawCentredString(0, 0, "Canadian cents per litre"); c.restoreState()
        series_colors = ("#0072B2", "#D55E00")
        c.saveState(); c.setLineJoin(1)
        for j, color in enumerate(series_colors):
            c.setStrokeColor(colors.HexColor(color)); c.setLineWidth(1.05)
            c.setDash() if j == 0 else c.setDash(4, 2)
            path = c.beginPath(); path.moveTo(xp(axis[0]), yp(values[0, j] / 100))
            for day, row in zip(axis[1:], values[1:], strict=True):
                path.lineTo(xp(day), yp(row[j] / 100))
            c.drawPath(path)
        c.restoreState()
        for j, (a, b, label_x, label) in enumerate(((96, 124, 132, "Regular gasoline"), (265, 293, 301, "Diesel"))):
            c.setStrokeColor(colors.HexColor(series_colors[j])); c.setLineWidth(1.5)
            c.setDash() if j == 0 else c.setDash(4, 2)
            c.line(a, 701, b, 701)
            c.setFillColor(colors.HexColor("#222222")); c.setFont("TNR", label_size if paper else 12)
            c.drawString(label_x, 697, label)

    draw_chart(c)
    c.setDash(); c.setFillColor(colors.HexColor("#222222")); c.setFont("TNR-Bold", 12)
    c.drawString(96, 336, "Annual average prices (Canadian cents per litre)")
    c.setFont("TNR-Bold", 11)
    c.drawString(96, 305, "Scenario year")
    for right, label in ((248, "Days"), (418.5, "Regular gasoline"), (548.5, "Diesel"), (730, "Gasoline - diesel")):
        c.drawRightString(right, 305, label)
    c.setFont("TNR", 11)
    for y, row in zip((286, 268, 250), summary["annual"], strict=True):
        c.drawString(96, y, str(row["year"]))
        for right, text in ((248, str(row["days"])), (418, f'{row["gasoline_price"]:.2f}'),
                            (548, f'{row["diesel_price"]:.2f}'), (730, f'{row["gasoline_minus_diesel"]:+.2f}')):
            c.drawRightString(right, y, text)
    c.setStrokeColor(colors.HexColor("#777777")); c.setLineWidth(0.5); c.line(96, 300, 738, 300)
    c.setStrokeColor(colors.HexColor("#bbbbbb")); c.setLineWidth(0.4); c.line(96, 246, 738, 246)
    c.setFont("TNR", 10.5)
    c.drawString(96, 223.5, "Daily arithmetic means include weekends and 29 February 2016. Differences are calculated before rounding.")

    style = ParagraphStyle("original-note", fontName="TNR", fontSize=10.5, leading=12.5,
                           textColor=colors.HexColor("#222222"), spaceBefore=0, spaceAfter=0)
    notes = [
        (179.5, '<b>Source: Vancouver monthly gasoline and diesel prices, 2015-2017.</b> '
         + escape(metadata["statcan_adaptation_credit"]) + ' https://doi.org/' + escape(metadata["table_doi"])),
        (146.5, '<b>Synthetic monthly targets:</b> Vancouver tax-inclusive pump prices are adjusted to the rest-of-BC motor-fuel tax package '
         'by subtracting 11.55 cents per litre, including GST. These are modelled levels, not observed local prices.'),
        (113.5, '<b>Daily variation:</b> Seed ' + str(summary["seed"]) + ' generates serially correlated shared and fuel-specific shifts, '
         'centred within each month and bounded by 4 cents per litre in total. All 1,096 dates are generated; monthly means match their targets exactly.'),
    ]
    for baseline, text in notes:
        paragraph = Paragraph(text, style); width, height = paragraph.wrap(684, 100)
        assert height <= 37.5, "Source note exceeds the original three-block layout"
        paragraph.drawOn(c, 54, baseline + 10.5 - height)
    c.showPage(); c.save()

    # Retain original page dimensions while omitting variable PDF timestamps.
    raw = PdfReader(BytesIO(buffer.getvalue())); full = PdfWriter()
    full.add_page(raw.pages[0]); full.add_metadata({k: str(v) for k, v in raw.metadata.items() if k not in ("/CreationDate", "/ModDate")})
    full.pdf_header = "%PDF-1.4"
    with (output / "fuel-prices.pdf").open("wb") as stream:
        full.write(stream)
    paper_buffer = BytesIO()
    paper_canvas = canvas.Canvas(paper_buffer, pagesize=(792, 792), invariant=1, pageCompression=1)
    draw_chart(paper_canvas, paper=True)
    paper_canvas.showPage()
    paper_canvas.save()
    page = PdfReader(BytesIO(paper_buffer.getvalue())).pages[0]
    page.mediabox = RectangleObject([25, 350, 770, 792]); page.cropbox = RectangleObject([25, 350, 770, 792])
    paper = PdfWriter(); paper.add_page(page); paper.pdf_header = "%PDF-1.4"
    with (output / "fuel-prices-plot.pdf").open("wb") as stream:
        paper.write(stream)
    if make_png:
        renderer = shutil.which("pdftoppm")
        if renderer is None:
            raise RuntimeError("Optional --png requires pdftoppm (Poppler)")
        subprocess.run([renderer, "-r", "160", "-singlefile", "-png", str(output / "fuel-prices.pdf"), str(output / "fuel-prices")], check=True)
    return {"family": "Times New Roman", "files": [{"name": p.name, "sha256": sha256(p)} for p in selected_fonts],
            "reportlab": reportlab.Version, "pypdf": pypdf.__version__,
            "layout": {"standalone_points": [792, 792], "plot_crop_points": [25, 350, 770, 792],
                       "plot_box_points": [96, 398, 738, 680], "y_range": [80, 135],
                       "gasoline_color": "#0072B2", "diesel_color": "#D55E00", "diesel_dash_points": [4, 2], "paper_label_points": 14.60108}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--monthly", type=Path, default=HERE / "vancouver-monthly.csv")
    parser.add_argument("--provenance", type=Path, default=HERE / "benchmark-provenance.json")
    parser.add_argument("--output", type=Path, default=HERE)
    parser.add_argument("--font-dir", type=Path, required=True, help="Existing Times New Roman font directory; fonts are not copied")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--png", action="store_true", help="Also render a PNG using optional Poppler pdftoppm")
    args = parser.parse_args()
    if args.seed < 0:
        parser.error("--seed must be a nonnegative integer")
    args.output.mkdir(parents=True, exist_ok=True)
    before = {p.name: sha256(p) for p in (args.monthly, args.provenance)}
    source, targets, metadata, adjustments = load_inputs(args.monthly, args.provenance)
    axis, values, diagnostics = scenario(targets, args.seed)
    import numpy as np
    # Deterministic replay and seed sensitivity exercise the actual generation path.
    assert np.array_equal(values, scenario(targets, args.seed)[1])
    assert not np.array_equal(values, scenario(targets, args.seed + 1)[1])
    daily = args.output / "fuel-prices.csv"
    write_csv(daily, axis, values)
    readback, audit = check_csv(daily, source, metadata)
    with (args.output / "monthly-targets.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(audit[0]), lineterminator="\n")
        writer.writeheader(); writer.writerows(audit)
    summary = annual_summary(readback, metadata, args.seed)
    save_json(args.output / "fuel-prices-annual.json", summary)
    font = plot(args.output, axis, values, targets, metadata, summary, args.font_dir, make_png=args.png)
    assert before == {p.name: sha256(p) for p in (args.monthly, args.provenance)}
    names = ["fuel-prices.csv", "monthly-targets.csv", "fuel-prices-annual.json", "fuel-prices.pdf", "fuel-prices-plot.pdf"]
    if args.png:
        names.append("fuel-prices.png")
    validation = {
        "status": "passed", "model": "Tax-adjusted Vancouver monthly analogue with bounded centred daily AR(1) shifts",
        "seed": args.seed, "rng": "NumPy PCG64; SeedSequence child streams: shared, gasoline-specific, diesel-specific",
        "optional_png_generated": args.png,
        "daily_rows": len(readback), "first_date": readback[0]["date"], "last_date": readback[-1]["date"],
        "unit": "Canadian cents per litre including GST; published to0.01cent/L",
        "checks": {"complete_contiguous_daily_clock": True, "positive_finite_prices": True,
                   "monthly_fuel_means_exactly_match_targets": 72, "maximum_monthly_mean_error_cents_per_litre": 0,
                   "tax_adjustment_cents_per_litre": {f: str(adjustments[f]) for f in FUELS},
                   "all_published_daily_deviations_at_most_4_cents_per_litre": True,
                   "same_seed_numeric_replay": True, "different_seed_changes_daily_values": True, "inputs_unchanged": True},
        "daily_noise_model": MODEL, "realized_diagnostics": diagnostics,
        "rounding": "Largest-remainder allocation of hundredth-cent daily deviations within each fuel/month; sum of deviations is exactly zero. Ties use chronological row order.",
        "limits": ["Vancouver is a wide-area benchmark; regional non-tax price differences are not estimated.",
                   "Monthly targets are modelled by tax adjustment; daily fluctuations are synthetic and not independently calibrated.",
                   "Monthly centering creates dependence within each month, and month-constant targets introduce month-boundary steps.",
                   "Day-weighted annual means do not depend on the daily-noise seed because monthly means are constrained."],
        "source_inputs_sha256": before, "generator_sha256": sha256(Path(__file__)),
        "environment": {"python": platform.python_version(), "numpy": np.__version__, **font},
        "output_sha256": {name: sha256(args.output / name) for name in names},
        "pdf_determinism": "Creation/modification timestamps omitted; bytes reproduce within the recorded runtime/font versions.",
    }
    save_json(args.output / "validation.json", validation)
    print(f"Verified {len(readback)} days and72monthly fuel means; seed={args.seed}")


if __name__ == "__main__":
    main()
