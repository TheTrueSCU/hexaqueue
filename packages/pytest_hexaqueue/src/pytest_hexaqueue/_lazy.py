"""Pure-stdlib PEP 562 lazy re-export helper for pytest-hexaqueue packages.

Notes/Architectural Intent:
    Kept free of ``hexaqueue_core`` and ``hexastack_core`` imports so loading
    the ``pytest11`` entry point never pre-imports heavy workspace dependencies
    before ``pytest-cov`` initializes coverage tracing.
"""

from importlib import import_module
from typing import Any


def resolve_lazy_export(
    name: str,
    exports: dict[str, tuple[str, str | None]],
    module_name: str,
    namespace: dict[str, Any],
) -> Any:
    """Resolve and cache a lazily re-exported symbol or submodule.

    Args:
        name: Requested attribute name from module ``__getattr__``.
        exports: Mapping of export name to ``(target_module, attr_name)``.
            When ``attr_name`` is ``None``, the target module itself is returned.
        module_name: Fully qualified name of the owning module for error messages.
        namespace: Module ``globals()`` dict used to cache resolved attributes.

    Returns:
        The resolved module or attribute object.

    Raises:
        AttributeError: If ``name`` is not declared in ``exports``.

    Notes/Architectural Intent:
        Caches resolved symbols into ``namespace`` so subsequent lookups bypass
        ``__getattr__`` with zero runtime overhead.
    """
    target = exports.get(name)
    if target is None:
        msg = f"module {module_name!r} has no attribute {name!r}"
        raise AttributeError(msg)

    target_module, attr_name = target
    loaded = import_module(target_module)
    value: Any = loaded if attr_name is None else getattr(loaded, attr_name)
    namespace[name] = value
    return value


def get_lazy_dir(
    exports: dict[str, tuple[str, str | None]],
    namespace: dict[str, Any],
) -> list[str]:
    """Return sorted module attributes including lazily declared exports.

    Args:
        exports: Mapping of lazy export names declared by the module.
        namespace: Module ``globals()`` dict.

    Returns:
        Sorted list of available attribute names for ``dir(module)``.
    """
    return sorted(set(namespace) | set(exports))


__all__ = [
    "get_lazy_dir",
    "resolve_lazy_export",
]
