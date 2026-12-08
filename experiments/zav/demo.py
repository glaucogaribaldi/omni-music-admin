"""Run from any directory with Python 3.9+."""
import argparse
from datetime import date
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from draft import read_draft, write_draft
from mandates import project

EXAMPLES = Path(__file__).resolve().parent / "examples"


def example(name):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def run(output):
    write_draft(output, example("public.json"))
    catalog = read_draft(output)
    print(f"Bozza pubblica {catalog['package_id']}, revisione {catalog['revision']}, {output.stat().st_size} byte")
    for release in catalog["releases"]:
        for track in release["tracks"]:
            print(f"{track['recording']} | {release['title']} | UPC {release['upc']} | traccia {track['position']}")
    objects = {row["id"]: "work" for row in catalog["works"]}
    objects.update({row["id"]: "recording" for row in catalog["recordings"]})
    mandates = project(example("mandates.json"), objects)
    for when in (date(2027, 12, 31), date(2028, 1, 1)):
        publishing = mandates["P1"].covers("W1", "publishing_admin", "FR", when)
        master = mandates["L1"].covers("R1", "master_license", "FR", when)
        print(f"{when} | Francia | mandato editoriale {'attivo' if publishing else 'inattivo'}"
              f" | licenza master {'attiva' if master else 'inattiva'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="Nuovo file .zavdraft da conservare")
    args = parser.parse_args()
    if args.out:
        run(args.out)
    else:
        with TemporaryDirectory() as directory:
            run(Path(directory) / "catalogo.zavdraft")
