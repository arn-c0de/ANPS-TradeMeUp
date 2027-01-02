#!/usr/bin/env python3
"""Refresh the drawings in config/company_logos.json from simple-icons and CoreUI Brands.

To add a company, add an entry with its slug from https://simpleicons.org, its
Yahoo symbols and, if they are unmistakable, its names. Then:

    npm pack simple-icons && tar xzf simple-icons-*.tgz
    mkdir cib && tar xzf "$(npm pack @iconify-json/cib)" -C cib
    python3 scripts/dev/update_company_logos.py package cib/package

Companies missing in simple-icons can come from CoreUI Brands: such an entry has
"source": "cib" and a color entered by hand.

Check that the icon is the right company: "hermes" is the parcel service. Icons
with a license of their own are refused, as CC0 does not cover them.
"""
import json
import re
import sys
from pathlib import Path

LOGOS = Path(__file__).resolve().parents[2] / "config" / "company_logos.json"


def main(package: Path, coreui: Path) -> int:
    icons = {icon["slug"]: icon for icon in json.loads(
        (package / "data" / "simple-icons.json").read_text(encoding="utf-8"))}
    brands = json.loads((coreui / "icons.json").read_text(encoding="utf-8"))
    data = json.loads(LOGOS.read_text(encoding="utf-8"))
    problems = []
    for slug, logo in data["logos"].items():
        if logo.get("source") == "cib":
            paths = re.findall(r' d="([^"]+)"', brands["icons"].get(slug, {}).get("body", ""))
            if paths:
                logo.update(path=" ".join(paths), size=brands["height"])
            else:
                problems.append(f"{slug}: not in CoreUI Brands")
            continue
        icon = icons.get(slug)
        if icon is None or "license" in icon:
            problems.append(f"{slug}: {'has its own license' if icon else 'not in this version'}")
            continue
        drawing = re.search(r'<path d="([^"]+)"', (package / "icons" / f"{slug}.svg").read_text(encoding="utf-8"))
        logo.update(title=icon["title"], color=f"#{icon['hex']}", path=drawing[1])
    if problems:
        print("Nothing was written. Remove these entries:", *problems, sep="\n  ")
        return 1
    data["version"] = json.loads((package / "package.json").read_text(encoding="utf-8"))["version"]
    rows = ",\n".join(f"    {json.dumps(slug)}: {json.dumps(logo, ensure_ascii=False)}"
                      for slug, logo in sorted(data["logos"].items()))
    LOGOS.write_text(f'{{\n  "version": {json.dumps(data["version"])},\n  "logos": {{\n{rows}\n  }}\n}}\n',
                     encoding="utf-8")
    print(f"{len(data['logos'])} logos, simple-icons {data['version']}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
