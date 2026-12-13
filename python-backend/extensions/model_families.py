"""
Teach kiro's model-name normalizer about Claude families it doesn't know yet.

kiro/model_resolver.py hardcodes the Claude family list as ``haiku|sonnet|opus``
in every normalization regex and in extract_model_family(). A model from any
other family (e.g. ``claude-fable-5-2``) therefore skips normalization: the
dashed version is never converted to the dotted form Kiro expects
(``claude-fable-5.2``), date suffixes are never stripped, and the ID is passed
through verbatim. Kiro then rejects it with INVALID_MODEL_ID.

Rather than patch upstream kiro/ (kept zero-diff against kiro-gateway), this
extension wraps normalize_model_name() and extract_model_family() at runtime.
For a name in one of EXTRA_MODEL_FAMILIES, the family token is temporarily
swapped for a family upstream already handles (PROXY_FAMILY), the original
normalizer runs, and the token is swapped back. This reuses every upstream
pattern (standard, no-minor, legacy, dotted+date, inverted, [1m] suffix) so the
new families behave exactly like the built-in ones, and stays in sync if
upstream adds or changes a pattern.

To support another family later, add it to EXTRA_MODEL_FAMILIES.

normalize_model_name is imported by name into kiro.account_manager and the kiro
package, so those bindings are replaced too. get_model_id_for_kiro() and
ModelResolver look the function up through kiro.model_resolver's globals at call
time, so they pick up the wrapper automatically. Order-insensitive.
"""

import re
from typing import Any, Callable, Dict, Optional, Tuple

from loguru import logger

# Claude families missing from upstream's hardcoded ``haiku|sonnet|opus`` list.
EXTRA_MODEL_FAMILIES: Tuple[str, ...] = ("fable",)

# A family upstream already normalizes; used as a stand-in during normalization.
PROXY_FAMILY = "opus"

# Same trailing context-window marker upstream strips (e.g. [1m], [200k]).
_CONTEXT_SUFFIX_PATTERN = re.compile(r"\[\d+[mk]\]$", re.IGNORECASE)

# Modules that bind normalize_model_name by name at import time.
_NORMALIZE_NAME_IMPORTERS: Tuple[str, ...] = ("kiro", "kiro.account_manager")

_installed = False
_originals: Dict[str, Any] = {}


def _family_token_pattern(family: str) -> "re.Pattern[str]":
    """
    Build a pattern matching ``family`` as a whole dash-delimited token.

    Args:
        family: Family name, e.g. "fable".

    Returns:
        Case-insensitive compiled pattern that won't match inside longer words
        (e.g. "fable" does not match "fables" or "unfable").
    """
    return re.compile(rf"(?<![a-z0-9]){re.escape(family)}(?![a-z0-9])", re.IGNORECASE)


_EXTRA_FAMILY_PATTERNS: Dict[str, "re.Pattern[str]"] = {
    family: _family_token_pattern(family) for family in EXTRA_MODEL_FAMILIES
}
_PROXY_FAMILY_PATTERN = _family_token_pattern(PROXY_FAMILY)


def find_extra_family(model_name: str) -> Optional[str]:
    """
    Return the extra family a Claude model name belongs to, if any.

    Args:
        model_name: Model name in any client format.

    Returns:
        The matching entry of EXTRA_MODEL_FAMILIES, or None when the name is not
        a Claude model, belongs to a built-in family, or is ambiguous (also
        contains the proxy family token, so the swap couldn't be reversed).
    """
    if not model_name or not model_name.lower().startswith("claude-"):
        return None
    if _PROXY_FAMILY_PATTERN.search(model_name):
        return None
    for family, pattern in _EXTRA_FAMILY_PATTERNS.items():
        if pattern.search(model_name):
            return family
    return None


def normalize_with_extra_families(
    name: str, original: Callable[[str], str]
) -> str:
    """
    Normalize ``name`` with upstream rules, extended to EXTRA_MODEL_FAMILIES.

    Args:
        name: External model name from the client.
        original: Upstream normalize_model_name().

    Returns:
        Normalized model name. Names outside the extra families, and extra-family
        names no upstream pattern matches, get exactly upstream's result.

    Examples:
        >>> normalize_with_extra_families("claude-fable-5-2", upstream)
        'claude-fable-5.2'
        >>> normalize_with_extra_families("claude-fable-5-2-20261101", upstream)
        'claude-fable-5.2'
    """
    family = find_extra_family(name)
    if family is None:
        return original(name)

    proxy_name = _EXTRA_FAMILY_PATTERNS[family].sub(PROXY_FAMILY, name)
    proxy_result = original(proxy_name)

    # Upstream returns its (suffix-stripped) input untouched when no pattern
    # matches. In that case defer to upstream on the real name so the original
    # casing and passthrough behavior are preserved exactly.
    if proxy_result == _CONTEXT_SUFFIX_PATTERN.sub("", proxy_name):
        return original(name)

    normalized = _PROXY_FAMILY_PATTERN.sub(family, proxy_result)
    logger.debug(f"Normalized extra-family model '{name}' -> '{normalized}'")
    return normalized


def install_model_families() -> None:
    """Wrap kiro's model-name normalization to recognize EXTRA_MODEL_FAMILIES."""
    global _installed
    if _installed:
        return

    import importlib

    import kiro.model_resolver as model_resolver

    original_normalize = model_resolver.normalize_model_name
    original_family = model_resolver.extract_model_family
    _originals["normalize_model_name"] = original_normalize
    _originals["extract_model_family"] = original_family

    def normalize_model_name(name: str) -> str:
        return normalize_with_extra_families(name, original_normalize)

    def extract_model_family(model_name: str) -> Optional[str]:
        return original_family(model_name) or find_extra_family(model_name)

    normalize_model_name.__doc__ = original_normalize.__doc__
    extract_model_family.__doc__ = original_family.__doc__

    model_resolver.normalize_model_name = normalize_model_name
    model_resolver.extract_model_family = extract_model_family

    for module_name in _NORMALIZE_NAME_IMPORTERS:
        module = importlib.import_module(module_name)
        if getattr(module, "normalize_model_name", None) is original_normalize:
            module.normalize_model_name = normalize_model_name

    _installed = True
    logger.info(
        f"Installed model-family extension (extra families: {', '.join(EXTRA_MODEL_FAMILIES)})"
    )


def uninstall_model_families() -> None:
    """Restore the original functions everywhere they were replaced. For tests."""
    global _installed
    if _originals:
        import importlib

        import kiro.model_resolver as model_resolver

        patched_normalize = model_resolver.normalize_model_name
        model_resolver.normalize_model_name = _originals["normalize_model_name"]
        model_resolver.extract_model_family = _originals["extract_model_family"]

        for module_name in _NORMALIZE_NAME_IMPORTERS:
            module = importlib.import_module(module_name)
            if getattr(module, "normalize_model_name", None) is patched_normalize:
                module.normalize_model_name = _originals["normalize_model_name"]

    _originals.clear()
    _installed = False
