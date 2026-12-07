"""Build the deposit map products from the approved working maps."""
import json
from io import BytesIO
from pathlib import Path

from pypdf import PdfWriter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "final_dataset"
RELEASE = ROOT / "final_final"
OSM_URL = "https://www.openstreetmap.org/copyright"
ODBL = "https://opendatacommons.org/licenses/odbl/1-0/"
OSM = ("Geographic context © OpenStreetMap contributors (ODbL 1.0). " + OSM_URL,)
HOME = (
    "Dwelling inputs: HUE (Makonin, 2019). Refrigerator statistics: AMPds2 (Makonin et al., 2016). Appliance-cycle medians: TraceGAN2.",
    "Freezer statistics contain information from Tracebase (Reinhardt et al., 2012), available under ODbL 1.0.  https://github.com/areinhardt/tracebase  ·  " + ODBL,
)


def build_pdf(name, sheets, lines):
    from pypdf import PdfReader

    writer = PdfWriter(clone_from=SOURCE / f"synthoria-{name}.pdf")
    for number in sheets:
        page = writer.pages[number - 1]
        width = float(page.mediabox.width)
        # Extend below the existing drawing, preserving sheet coordinates and links.
        height = 14 + 15 * len(lines)
        buffer = BytesIO()
        c = Canvas(buffer, pagesize=(width, height), invariant=1)
        c.setFont("TimesNewRoman", 12)
        for i, line in enumerate(lines):
            assert pdfmetrics.stringWidth(line, "TimesNewRoman", 12) < width - 40
            c.drawString(20, height - 15 * (i + 1), line)
        c.save()
        page.mediabox.bottom -= height
        page.cropbox = page.mediabox
        page.merge_translated_page(PdfReader(buffer).pages[0], 0, -height)
    writer.write(RELEASE / f"{name}.pdf")


def main():
    pdfmetrics.registerFont(TTFont("TimesNewRoman", ROOT / "Article/.build/preview-fonts/Times New Roman.ttf"))
    build_pdf("township-map", [1], OSM)
    build_pdf("electricity-service", [1, 3, 4], OSM)
    build_pdf("facility-layouts", [5], OSM)
    build_pdf("home-floor-plans", range(1, 57), HOME)
    geo = json.loads((SOURCE / "synthoria-township-map.geojson").read_text())
    geo.update(license=ODBL, attribution="Road, bridge and shoreline geometry © OpenStreetMap contributors. " + OSM_URL,
               license_name="Open Database License (ODbL) 1.0")
    (RELEASE / "township-map.geojson").write_text(json.dumps(geo, separators=(",", ":"), ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
