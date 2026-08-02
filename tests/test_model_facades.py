from __future__ import annotations

import factorio_companion.contracts.models as canonical_models
import factorio_companion.copilot_models as compatibility_models


def test_copilot_model_facade_exports_only_canonical_models() -> None:
    assert compatibility_models.__all__ == canonical_models.__all__

    for name in compatibility_models.__all__:
        assert getattr(compatibility_models, name) is getattr(canonical_models, name)


def test_copilot_model_facade_has_no_undeclared_public_symbols() -> None:
    public_symbols = {
        name
        for name in vars(compatibility_models)
        if not name.startswith("_") and name != "annotations"
    }

    assert public_symbols == set(compatibility_models.__all__)
