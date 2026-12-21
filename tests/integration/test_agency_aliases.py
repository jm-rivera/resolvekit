"""Short national agency aliases require the corresponding donor."""

from resolvekit import Resolver


def test_agency_abbreviation_must_match_country_or_parent() -> None:
    with Resolver.from_modules(module_ids=["org.governments"]) as resolver:
        for query, donor, iso2, agency in [
            ("IN", "NOR", "NO", "7"),
            ("DC", "ARE", "AE", "21"),
        ]:
            expected = f"org/oecd:agency:{donor}:{agency}"
            for hint in ({"country": "FR"}, {"parent_ids": ["bogus"]}, {}):
                assert (
                    resolver.resolve(query, context=hint, as_result=True).entity_id
                    != expected
                )
            for hint in (
                {"country": iso2},
                {"country": donor},
                {"parent_ids": [f"country/{donor}"]},
            ):
                assert (
                    resolver.resolve(query, context=hint, as_result=True).entity_id
                    == expected
                )


def test_explicit_overlay_aliases_are_not_scoped_as_agency_codes() -> None:
    from resolvekit.core.model import MatchTier

    with (
        Resolver.from_modules(module_ids=["org.governments"]) as base,
        base.augment(
            [{"oecd:agency": "NOR:7", "labels": ["ZQ", "987654"]}],
            link_on=["oecd:agency"],
            add_aliases="labels",
            cache=False,
            on_miss="error",
        ) as augmented,
    ):
        for query in ("ZQ", "987654"):
            result = augmented.resolve(query, as_result=True)
            assert result.entity_id == "org/oecd:agency:NOR:7"
            assert result.match_tier == MatchTier.EXACT_NAME
