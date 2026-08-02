from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Final

ROOT = Path(__file__).resolve().parents[1]
MOD_ROOT = ROOT / "mods" / "factorio-companion_2.0.0"
EXPECTED_NAME: Final = "factorio-companion"
EXPECTED_VERSION: Final = "2.0.0"


def build_archive(output_dir: Path | None = None) -> Path:
    info = json.loads((MOD_ROOT / "info.json").read_text(encoding="utf-8"))
    if info.get("name") != EXPECTED_NAME or info.get("version") != EXPECTED_VERSION:
        raise ValueError("production mod metadata does not match the 2.0 release")
    archive_name = f"{info['name']}_{info['version']}.zip"
    archive_root = Path(f"{info['name']}_{info['version']}")
    output_dir = output_dir or ROOT / "dist"
    output_dir.mkdir(exist_ok=True)
    archive_path = output_dir / archive_name
    if archive_path.exists():
        archive_path.unlink()

    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(MOD_ROOT.rglob("*")):
            if path.is_file():
                archive.write(path, archive_root / path.relative_to(MOD_ROOT))

    validate_archive(archive_path)
    return archive_path


def validate_archive(archive_path: Path) -> None:
    expected_root = f"{EXPECTED_NAME}_{EXPECTED_VERSION}"
    with zipfile.ZipFile(archive_path) as archive:
        names = tuple(archive.namelist())
        if not names:
            raise ValueError("production mod archive is empty")
        if any(Path(name).parts[0] != expected_root for name in names):
            raise ValueError("archive contains files outside the production mod root")
        if any("test-helper" in name or "fresh-test-marker" in name for name in names):
            raise ValueError("archive contains a fixture-only mod")
        required = {
            f"{expected_root}/info.json",
            f"{expected_root}/control.lua",
        }
        if not required.issubset(names):
            raise ValueError("archive is missing required production mod files")
        archived_info = json.loads(
            archive.read(f"{expected_root}/info.json").decode("utf-8")
        )
        if (
            archived_info.get("name") != EXPECTED_NAME
            or archived_info.get("version") != EXPECTED_VERSION
        ):
            raise ValueError("archive metadata does not match the 2.0 release")


def main() -> None:
    archive_path = build_archive()

    print(f"Packaged {archive_path}")


if __name__ == "__main__":
    main()
