from __future__ import annotations

import json
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MOD_ROOT = ROOT / "mods" / "factorio-companion_1.0.0"


def main() -> None:
    info = json.loads((MOD_ROOT / "info.json").read_text(encoding="utf-8"))
    archive_name = f"{info['name']}_{info['version']}.zip"
    archive_root = Path(f"{info['name']}_{info['version']}")
    output_dir = ROOT / "dist"
    output_dir.mkdir(exist_ok=True)
    archive_path = output_dir / archive_name
    if archive_path.exists():
        archive_path.unlink()

    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(MOD_ROOT.rglob("*")):
            if path.is_file():
                archive.write(path, archive_root / path.relative_to(MOD_ROOT))

    print(f"Packaged {archive_path}")


if __name__ == "__main__":
    main()
