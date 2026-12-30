"""Tests for per-call ``to=`` name grammar and list chains."""

from __future__ import annotations

import pytest

from resolvekit import OutputMissingError, Resolver
from resolvekit._core.errors import UnknownOutputError
from resolvekit._core.model.entity import CodeRecord, EntityRecord, NameRecord


@pytest.fixture(scope="module")
def r_geo() -> Resolver:
    """Resolver over geo.countries with no default output."""
    return Resolver.from_modules(module_ids=["geo.countries"])


def _make_entity(
    *,
    entity_id: str = "country/TEST",
    canonical_name: str = "Test",
    codes: list[tuple[str, str]] | None = None,
    names: list[NameRecord] | None = None,
) -> EntityRecord:
    code_records = [
        CodeRecord(system=sys, value=val, value_norm=val.lower())
        for sys, val in (codes or [])
    ]
    return EntityRecord(
        entity_id=entity_id,
        entity_type="geo.country",
        canonical_name=canonical_name,
        canonical_name_norm=canonical_name.lower(),
        names=names or [],
        codes=code_records,
    )


def _name(
    value: str,
    *,
    kind: str = "alias",
    lang: str | None = None,
    script: str | None = None,
    is_preferred: bool = False,
) -> NameRecord:
    return NameRecord(
        value=value,
        value_norm=value.lower(),
        kind=kind,
        lang=lang,
        script=script,
        is_preferred=is_preferred,
    )


class TestResolveNameGrammarPerCall:
    def test_germany_french_name(self, r_geo: Resolver) -> None:
        result = r_geo.resolve("Germany", to="name:fr")
        assert result == "Allemagne"

    def test_spain_spanish_name(self, r_geo: Resolver) -> None:
        result = r_geo.resolve("Spain", to="name:es")
        assert result == "España"

    def test_no_match_returns_none(self, r_geo: Resolver) -> None:
        result = r_geo.resolve("zzz_not_a_place_xyzzy", to="name:fr")
        assert result is None

    def test_entity_lacks_lang_raises(self, r_geo: Resolver) -> None:
        """An entity without a name in the language raises, as a list does."""
        with pytest.raises(OutputMissingError):
            r_geo.resolve("Germany", to="name:da")

    @pytest.mark.parametrize(
        ("to", "use"),
        [
            ("name:fr-FR", "'name:fr'"),
            ("name:zh-Hans", "'name:zh'"),
            ("name:ko", "ja"),
            (["name:ko", "name:da-DK"], "'name:da'"),
            (["name:ko", "name:tlh"], "ja"),
        ],
    )
    def test_a_language_that_no_name_has_raises_in_every_call(
        self, r_geo: Resolver, to, use
    ) -> None:
        for call in (
            lambda: r_geo.resolve("Germany", to=to),
            lambda: r_geo.bulk(["Germany"], to=to),
            lambda: r_geo.snap(query="Germany", candidates=["Germany"], to=to),
            lambda: r_geo.suggest("germ", to=to),
            lambda: r_geo.parse("Germany", to=to),
            lambda: r_geo.to(to),
        ):
            with pytest.raises(UnknownOutputError) as raised:
                call()
            assert raised.value.hint is not None
            assert use in raised.value.hint

    def test_a_list_reads_past_a_language_that_no_name_has(
        self, r_geo: Resolver
    ) -> None:
        to = ["name:ko", "name"]
        assert r_geo.resolve("Germany", to=to) == "Germany"
        assert list(r_geo.bulk(["Germany"], to=to)) == ["Germany"]
        assert r_geo.suggest("germany", to=to)[0].display == "Germany"
        assert r_geo.to(["name:ko", "name:fr"]).resolve("Germany") == "Allemagne"


class TestBulkNameGrammarPerCall:
    def test_bulk_french_names_series(self, r_geo: Resolver) -> None:
        result = r_geo.bulk(values=["Germany", "France"], to="name:fr")
        values = list(result)
        assert "Allemagne" in values
        assert "France" in values  # French name of France is also "France"


class TestEntityRecordToNameGrammar:
    def test_entity_to_french_name(self, r_geo: Resolver) -> None:
        result = r_geo.resolve("Germany", to=None, include_entity=True)
        assert result.is_resolved
        entity = result.entity
        assert entity is not None
        fr_name = entity.to("name:fr")
        assert fr_name == "Allemagne"

    def test_entity_to_name_lang_miss_returns_none(self) -> None:
        entity = _make_entity(
            canonical_name="Germany",
            names=[_name("Allemagne", lang="fr")],
        )
        assert entity.to("name:tlh") is None

    def test_entity_to_name_miss_does_not_raise(self) -> None:
        entity = _make_entity(
            canonical_name="Germany",
            names=[_name("Allemagne", lang="fr")],
        )
        assert entity.to("name:zh") is None

    def test_entity_to_name_fr_hit(self) -> None:
        entity = _make_entity(
            canonical_name="Germany",
            names=[_name("Allemagne", lang="fr", is_preferred=True)],
        )
        assert entity.to("name:fr") == "Allemagne"


class TestMalformedGrammarRaises:
    def test_resolve_malformed_name_empty_middle(self, r_geo: Resolver) -> None:
        with pytest.raises(UnknownOutputError):
            r_geo.resolve("Germany", to="name:")

    def test_entity_to_malformed_name_empty_middle(self) -> None:
        entity = _make_entity(
            canonical_name="Germany",
            names=[_name("Allemagne", lang="fr")],
        )
        with pytest.raises(UnknownOutputError):
            entity.to("name:")

    def test_resolve_malformed_name_too_many_parts(self, r_geo: Resolver) -> None:
        with pytest.raises(UnknownOutputError):
            r_geo.resolve("Germany", to="name:fr:Latn:extra")


class TestPerCallChain:
    def test_resolve_and_bulk_take_the_first_name_the_entity_has(
        self, r_geo: Resolver
    ) -> None:
        chain = ["iso3", "name"]
        assert r_geo.resolve("Germany", to=chain) == "DEU"
        # The European Union has no iso3 code, so the chain reaches its name.
        with Resolver.from_modules(
            module_ids=["geo.countries", "geo.continental_unions"], warm=False
        ) as resolver:
            values = ["Germany", "European Union", "zzznotacountry"]
            assert resolver.resolve("European Union", to=chain) == "European Union"
            assert resolver.bulk(values=values, to=chain, on_no_match="null") == [
                "DEU",
                "European Union",
                None,
            ]

    def test_a_chain_miss_raises_on_resolve_and_follows_on_no_value_on_bulk(
        self,
    ) -> None:
        with Resolver.from_modules(
            module_ids=["geo.countries", "geo.continental_unions"],
            warm=False,
        ) as resolver:
            with pytest.raises(OutputMissingError):
                resolver.resolve("European Union", to=["iso3"])
            assert resolver.bulk(
                values=["European Union"], to=["iso3"], on_no_value="null"
            ) == [None]
            with pytest.raises(OutputMissingError):
                resolver.bulk(
                    values=["European Union"], to=["iso3"], on_no_value="raise"
                )

    @pytest.mark.parametrize(
        ("chain", "error"),
        [
            (["iso3", "nope"], UnknownOutputError),
            ([], ValueError),
            (["iso3", 1], TypeError),
        ],
    )
    def test_an_unusable_chain_is_rejected(
        self, r_geo: Resolver, chain: list, error: type[Exception]
    ) -> None:
        with pytest.raises(error):
            r_geo.resolve("Germany", to=chain)
        with pytest.raises(error):
            r_geo.bulk(values=["Germany"], to=chain)


class TestRegressionViewPathUnchanged:
    def test_view_name_fr_resolve(self, r_geo: Resolver) -> None:
        view = r_geo.to("name:fr")
        assert view.resolve("Germany") == "Allemagne"

    def test_view_chain_falls_through(self, r_geo: Resolver) -> None:
        view = r_geo.to(["iso3", "name"])
        result = view.resolve("Germany")
        assert result == "DEU"
