"""Regression tests for BYOD name cells and NFKC-compatibility characters.

from_records with an empty or whitespace name cell raises a ValueError naming
the record index and column.

Labels containing NFKC-compatibility characters (™, ℠, №, ²) are reachable
because build time and query time both normalize with NFC and casefold.
"""

from __future__ import annotations

import pytest

from resolvekit._core.api.resolver import Resolver


class TestEmptyNameCell:
    def test_empty_string_raises_value_error(self) -> None:
        """from_records where the name column is '' raises ValueError naming row 1."""
        with pytest.raises(ValueError, match="record 1") as exc_info:
            Resolver.from_records(
                [{"id": "a", "label": "Alpha"}, {"id": "b", "label": ""}],
                domain="custom",
                name="label",
                id="id",
                cache=False,
            )
        assert "label" in str(exc_info.value)

    def test_whitespace_only_raises_value_error(self) -> None:
        """from_records where the name column is '   ' (whitespace) raises ValueError."""
        with pytest.raises(ValueError, match="record 0"):
            Resolver.from_records(
                [{"id": "a", "label": "   "}],
                domain="custom",
                name="label",
                id="id",
                cache=False,
            )

    def test_error_is_not_runtime_error(self) -> None:
        """The error must be ValueError, not RuntimeError (internal builder type)."""
        with pytest.raises(ValueError):
            Resolver.from_records(
                [{"id": "x", "label": ""}],
                domain="custom",
                name="label",
                id="id",
                cache=False,
            )

    def test_valid_records_unaffected(self) -> None:
        """Non-empty names still build and resolve normally."""
        r = Resolver.from_records(
            [{"id": "w1", "label": "Widget"}],
            domain="custom",
            name="label",
            id="id",
            cache=False,
        )
        result = r.resolve("Widget")
        assert result.entity_id == "custom/w1"

    def test_error_message_names_the_column(self) -> None:
        """The ValueError message must mention the name column used."""
        with pytest.raises(ValueError, match="my_name_col") as exc_info:
            Resolver.from_records(
                [{"id": "a", "my_name_col": ""}],
                domain="custom",
                name="my_name_col",
                id="id",
                cache=False,
            )
        _ = exc_info  # accessed above via match=


class TestNfkcCompatibilityRoundtrip:
    @pytest.mark.parametrize("domain", ["custom", "geo", "org"])
    @pytest.mark.parametrize("label", ["Acme™ Corp", "Zuri Ward №5", "Zuri Post…"])
    def test_exact_label_resolves(self, domain: str, label: str) -> None:
        r = Resolver.from_records(
            [{"id": "w1", "label": label}],
            domain=domain,
            name="label",
            id="id",
            cache=False,
        )
        result = r.resolve(label)
        assert result.entity_id == f"{domain}/w1", (
            f"exact stored label should resolve; status={result.status}"
        )

    def test_place_links_under_the_key_of_queries(self) -> None:
        base = Resolver.from_records(
            [
                {"id": "b", "label": "Belmora"},
                {"id": "sign", "label": "Ward №5"},
                {"id": "letters", "label": "Ward No5"},
            ],
            domain="geo",
            name="label",
            id="id",
            cache=False,
        )
        rows = [
            {"name": "*Belmora*", "tag": "b"},
            {"name": "Ward №5", "tag": "sign"},
            {"name": "Ward No5", "tag": "letters"},
        ]
        linked = base.augment(rows, link_on=["name"], add_attrs=["tag"], cache=False)
        for tag in ("b", "sign", "letters"):
            assert linked.entity(f"geo/{tag}").attributes["tag"] == tag

    def test_service_mark_symbol_resolves(self) -> None:
        """'Widget℠' stored label is reachable by its exact form."""
        r = Resolver.from_records(
            [{"id": "w1", "label": "Widget℠"}],
            domain="custom",
            name="label",
            id="id",
            cache=False,
        )
        result = r.resolve("Widget℠")
        assert result.entity_id == "custom/w1", (
            f"exact stored label should resolve; status={result.status}"
        )

    def test_plain_ascii_name_still_resolves(self) -> None:
        """A plain ASCII name round-trips."""
        r = Resolver.from_records(
            [{"id": "p1", "label": "Plain Name"}],
            domain="custom",
            name="label",
            id="id",
            cache=False,
        )
        result = r.resolve("Plain Name")
        assert result.entity_id == "custom/p1"

    def test_diacritic_name_still_resolves(self) -> None:
        """Names with diacritics (á, é, ü) are unaffected by NFC."""
        r = Resolver.from_records(
            [{"id": "d1", "label": "Café Résumé"}],
            domain="custom",
            name="label",
            id="id",
            cache=False,
        )
        result = r.resolve("Café Résumé")
        assert result.entity_id == "custom/d1"

    def test_case_insensitive_resolve_still_works(self) -> None:
        """Case-insensitive resolution is preserved under NFC."""
        r = Resolver.from_records(
            [{"id": "c1", "label": "Widget"}],
            domain="custom",
            name="label",
            id="id",
            cache=False,
        )
        result = r.resolve("widget")
        assert result.entity_id == "custom/c1"
