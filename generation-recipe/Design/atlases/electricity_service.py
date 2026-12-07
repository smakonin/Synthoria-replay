"""Build the four-map electricity service PDF with pypdf."""

from pathlib import Path
from tempfile import NamedTemporaryFile

from pypdf import PdfReader, PdfWriter

ROOT = Path(__file__).resolve().parents[2]
MAPS = (
    "West Hydro service map.pdf",
    "West Hydro station yard.pdf",
    "F1 mill service map.pdf",
    "F2 customer service atlas.pdf",
)


def run(output_dir=ROOT / "final_final"):
    output = output_dir / "synthoria-electricity-service.pdf"
    writer = PdfWriter()
    for name in MAPS:
        source = ROOT / "Substation" / name
        reader = PdfReader(source)
        if len(reader.pages) != 1:
            raise ValueError(f"Expected a single map sheet in {source}")
        writer.append(reader, outline_item=source.stem, import_outline=False)
    writer.add_metadata({"/Title": "Synthoria electricity service — West Hydro"})
    output.parent.mkdir(exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        writer.write(temporary)
        temporary.chmod(output.stat().st_mode & 0o777 if output.exists() else 0o644)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    run()
