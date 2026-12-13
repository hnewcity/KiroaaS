"""
Tests for the model-family extension.

Upstream kiro/model_resolver.py only normalizes the haiku/sonnet/opus families,
so claude-fable-5-2 used to reach Kiro verbatim and fail with INVALID_MODEL_ID.
The extension wraps normalize_model_name() / extract_model_family() so extra
families get the same treatment as the built-in ones.
"""

from unittest.mock import MagicMock

import pytest

import kiro
import kiro.account_manager as account_manager
import kiro.model_resolver as model_resolver
from extensions.model_families import (
    find_extra_family,
    install_model_families,
    uninstall_model_families,
)

UPSTREAM_NORMALIZE = model_resolver.normalize_model_name
UPSTREAM_FAMILY = model_resolver.extract_model_family


@pytest.fixture(autouse=True)
def installed_extension():
    uninstall_model_families()
    install_model_families()
    yield
    uninstall_model_families()


class TestFableNormalization:
    @pytest.mark.parametrize(
        "client_id, expected",
        [
            ("claude-fable-5-2", "claude-fable-5.2"),
            ("claude-fable-5-2-20261101", "claude-fable-5.2"),
            ("claude-fable-5-2-latest", "claude-fable-5.2"),
            ("claude-fable-5", "claude-fable-5"),
            ("claude-fable-5-20261101", "claude-fable-5"),
            ("claude-fable-5.2-20261101", "claude-fable-5.2"),
            ("claude-5-2-fable", "claude-5.2-fable"),
            ("claude-5.2-fable-high", "claude-fable-5.2"),
            ("claude-5.2-fable-high-thinking", "claude-fable-5.2"),
            ("claude-fable-5-2[1m]", "claude-fable-5.2"),
            ("claude-fable-5-2[200K]", "claude-fable-5.2"),
            ("Claude-Fable-5-2", "claude-fable-5.2"),
            ("CLAUDE-FABLE-5-2-20261101", "claude-fable-5.2"),
        ],
    )
    def test_fable_ids_normalize_like_builtin_families(self, client_id, expected):
        assert model_resolver.normalize_model_name(client_id) == expected

    def test_already_normalized_fable_id_is_unchanged(self):
        assert model_resolver.normalize_model_name("claude-fable-5.2") == "claude-fable-5.2"

    def test_already_normalized_fable_id_drops_context_suffix(self):
        assert model_resolver.normalize_model_name("claude-fable-5.2[1m]") == "claude-fable-5.2"

    def test_unmatched_fable_name_passes_through_with_original_case(self):
        # No upstream pattern matches -> exact upstream passthrough, casing kept.
        assert model_resolver.normalize_model_name("Claude-Fable-Preview") == "Claude-Fable-Preview"

    def test_unmatched_fable_name_matches_upstream_passthrough(self):
        name = "claude-fable-experimental-x[1m]"
        assert model_resolver.normalize_model_name(name) == UPSTREAM_NORMALIZE(name)


class TestBuiltinFamiliesUnchanged:
    @pytest.mark.parametrize(
        "name",
        [
            "claude-haiku-4-5-20251001",
            "claude-sonnet-4-6",
            "claude-opus-5-5",
            "claude-sonnet-4-20250514",
            "claude-3-7-sonnet-20250219",
            "claude-4.5-opus-high",
            "claude-opus-4.7[1m]",
            "auto",
            "gpt-4o",
            "deepseek-3.2",
            "",
        ],
    )
    def test_matches_upstream_result(self, name):
        assert model_resolver.normalize_model_name(name) == UPSTREAM_NORMALIZE(name)

    def test_none_passes_through(self):
        assert model_resolver.normalize_model_name(None) is None


class TestFindExtraFamily:
    @pytest.mark.parametrize(
        "name",
        [
            "gpt-fable-1",          # not a Claude model
            "claude-fables-5-2",    # family must be a whole token
            "claude-unfable-5-2",
            "claude-fable2-5-2",
            "claude-opus-fable-5",  # ambiguous: swap couldn't be reversed
            "claude-sonnet-4-6",
            "",
            None,
        ],
    )
    def test_rejects_non_matching_names(self, name):
        assert find_extra_family(name) is None

    def test_ambiguous_name_falls_back_to_upstream(self):
        name = "claude-opus-fable-5-2"
        assert model_resolver.normalize_model_name(name) == UPSTREAM_NORMALIZE(name)

    def test_whole_token_match(self):
        assert find_extra_family("claude-fable-5-2") == "fable"
        assert find_extra_family("claude-5.2-fable-high") == "fable"


class TestExtractModelFamily:
    def test_fable_family_detected(self):
        assert model_resolver.extract_model_family("claude-fable-5.2") == "fable"
        assert model_resolver.extract_model_family("claude-fable-5-2") == "fable"

    def test_builtin_family_unchanged(self):
        assert model_resolver.extract_model_family("claude-opus-4.7") == "opus"
        assert model_resolver.extract_model_family("gpt-4") is None

    def test_suggestions_stay_within_fable_family(self):
        cache = MagicMock()
        cache.get_all_model_ids.return_value = [
            "claude-fable-5.2", "claude-opus-4.7", "claude-sonnet-4.6",
        ]
        resolver = model_resolver.ModelResolver(cache)
        assert resolver.get_suggestions_for_model("claude-fable-6") == ["claude-fable-5.2"]


class TestCallSites:
    def test_get_model_id_for_kiro_uses_extension(self):
        assert model_resolver.get_model_id_for_kiro("claude-fable-5-2", {}) == "claude-fable-5.2"

    def test_resolver_finds_fable_in_cache(self):
        cache = MagicMock()
        cache.is_valid_model.side_effect = lambda m: m == "claude-fable-5.2"
        resolution = model_resolver.ModelResolver(cache).resolve("claude-fable-5-2-20261101")
        assert resolution.internal_id == "claude-fable-5.2"
        assert resolution.source == "cache"
        assert resolution.is_verified is True

    def test_name_imported_bindings_are_replaced(self):
        assert account_manager.normalize_model_name("claude-fable-5-2") == "claude-fable-5.2"
        assert kiro.normalize_model_name("claude-fable-5-2") == "claude-fable-5.2"


class TestInstallLifecycle:
    def test_install_is_idempotent(self):
        install_model_families()
        assert model_resolver.normalize_model_name("claude-fable-5-2") == "claude-fable-5.2"

    def test_uninstall_restores_upstream_everywhere(self):
        uninstall_model_families()
        assert model_resolver.normalize_model_name is UPSTREAM_NORMALIZE
        assert model_resolver.extract_model_family is UPSTREAM_FAMILY
        assert account_manager.normalize_model_name is UPSTREAM_NORMALIZE
        assert kiro.normalize_model_name is UPSTREAM_NORMALIZE
        assert model_resolver.normalize_model_name("claude-fable-5-2") == "claude-fable-5-2"

    def test_uninstall_without_install_is_safe(self):
        uninstall_model_families()
        uninstall_model_families()
        assert model_resolver.normalize_model_name is UPSTREAM_NORMALIZE
