import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.package_mod import build_archive, validate_archive


class PackageValidationTests(unittest.TestCase):
    def test_release_archive_contains_only_the_production_mod(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            archive_path = build_archive(Path(temporary_directory))
            validate_archive(archive_path)
            with zipfile.ZipFile(archive_path) as archive:
                names = archive.namelist()

        self.assertTrue(names)
        self.assertTrue(
            all(name.startswith("factorio-companion_2.0.0/") for name in names)
        )
        self.assertFalse(any("test-helper" in name for name in names))
        self.assertFalse(any("fresh-test-marker" in name for name in names))


if __name__ == "__main__":
    unittest.main()
