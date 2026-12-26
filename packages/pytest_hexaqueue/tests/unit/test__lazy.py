"""Unit tests for pure-stdlib PEP 562 lazy export resolution."""

import pytest
from pytest_hexaqueue._lazy import get_lazy_dir, resolve_lazy_export


def test_resolve_lazy_export_submodule_and_caching() -> None:
    """Verify resolving a submodule returns it and caches it in namespace."""
    namespace: dict[str, object] = {}
    exports: dict[str, tuple[str, str | None]] = {"json_mod": ("json", None)}

    loaded = resolve_lazy_export("json_mod", exports, "pkg.test", namespace)
    assert loaded.__name__ == "json"
    assert namespace["json_mod"] is loaded


def test_resolve_lazy_export_attribute_and_caching() -> None:
    """Verify resolving a module attribute returns it and caches it in namespace."""
    namespace: dict[str, object] = {}
    exports: dict[str, tuple[str, str | None]] = {"dumps": ("json", "dumps")}

    loaded = resolve_lazy_export("dumps", exports, "pkg.test", namespace)
    assert callable(loaded)
    assert namespace["dumps"] is loaded


def test_resolve_lazy_export_unknown_raises_attribute_error() -> None:
    """Verify unknown attribute names raise AttributeError naming the module."""
    with pytest.raises(
        AttributeError, match="module 'pkg.test' has no attribute 'missing'"
    ):
        resolve_lazy_export("missing", {}, "pkg.test", {})


def test_get_lazy_dir_includes_globals_and_exports() -> None:
    """Verify get_lazy_dir returns sorted union of namespace and lazy exports."""
    result = get_lazy_dir({"b_export": ("json", None)}, {"a_local": 1})
    assert result == ["a_local", "b_export"]
