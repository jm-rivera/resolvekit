"""Test schema inference across ragged input rows."""

from __future__ import annotations

from dataclasses import dataclass

from resolvekit.core.byod.intake import RecordSchema

# ---------------------------------------------------------------------------
# Minimal stub normalizer (mirrors test_byod_intake.py)
# ---------------------------------------------------------------------------


@dataclass
class _IdentityNormalizer:
    """Normalizer that lower-cases values unchanged."""

    def normalize_name(self, name: str) -> str:
        return name.lower()

    def normalize_code(self, system: str, value: str) -> str:
        return value.lower()


_NORM = _IdentityNormalizer()


# ---------------------------------------------------------------------------
# 1a — link column present in row 0, absent in row 2 → row 2 routes to on_miss
# ---------------------------------------------------------------------------


class TestRaggedLinkColPresentInRow0AbsentLater:
    """Row 0 has the link column; a later row does not.

    The avail-union change must not break this already-working case: schema
    validation passed (row 0 had the column) and per-record extraction already
    routed rows lacking the column to on_miss via the build-loop's link_keys
    filter.  Test confirms no regression from the union-avail change.
    """

    def test_schema_allows_col_missing_from_later_row(self) -> None:
        """avail union must not REJECT a column that a later row happens to omit."""
        rows = [
            {"name": "Alpha", "iso3": "AAA"},
            {"name": "Beta", "iso3": "BBB"},
            {"name": "Gamma"},  # iso3 absent — ragged
        ]
        # Must not raise even though row 2 lacks iso3.
        schema = RecordSchema.resolve(rows, name="name", codes=["iso3"])
        assert schema.codes == {"iso3": "iso3"}

    def test_record_without_link_col_has_empty_codes(self) -> None:
        """row_to_record for the ragged row produces no iso3 code."""
        rows = [
            {"name": "Alpha", "iso3": "AAA"},
            {"name": "Gamma"},  # iso3 absent
        ]
        schema = RecordSchema.resolve(rows, name="name", codes=["iso3"])
        record_with = schema.row_to_record(rows[0], normalizer=_NORM)
        record_without = schema.row_to_record(rows[1], normalizer=_NORM)
        assert record_with.codes == {"iso3": "AAA"}
        # Row without iso3 gets empty codes — the build loop routes it to on_miss.
        assert "iso3" not in record_without.codes

    def test_known_systems_inference_allows_later_only_col(self) -> None:
        """Inferred codes via known_systems work for columns absent in row 0."""
        rows = [
            {"name": "Alpha"},  # iso3 absent in row 0
            {"name": "Beta", "iso3": "BBB"},
        ]
        # Old code: avail = {"name"} → iso3 not inferred.
        # New code: avail = {"name", "iso3"} → iso3 inferred as a code.
        schema = RecordSchema.resolve(
            rows,
            name="name",
            known_systems=frozenset({"iso3"}),
        )
        assert "iso3" in schema.codes


# ---------------------------------------------------------------------------
# 1b — link column absent in row 0, present in row 2 → union fires, col recognised
# ---------------------------------------------------------------------------


class TestRaggedLinkColAbsentInRow0PresentLater:
    """Row 0 lacks the link column; a later row has it.

    Old behaviour: ``avail = set(rows[0].keys())`` → iso3 not in avail →
    ``RecordSchema.resolve`` raised ``ValueError: codes column 'iso3' not found``
    even though iso3 was present in later rows.

    New behaviour: avail is the union of all rows → iso3 is found → schema
    resolves; row 0 produces no iso3 code and routes to on_miss; later rows link.
    """

    def test_schema_recognises_col_only_in_later_row(self) -> None:
        """The union-avail fix must NOT raise when the column appears only after row 0."""
        rows = [
            {"name": "Unknown"},  # iso3 absent in row 0
            {"name": "France", "iso3": "FRA"},
        ]
        # Old code raised ValueError here; new code must succeed.
        schema = RecordSchema.resolve(rows, name="name", codes=["iso3"])
        assert "iso3" in schema.codes

    def test_row0_without_col_has_empty_codes(self) -> None:
        """row_to_record for the leading ragged row produces no iso3 code."""
        rows = [
            {"name": "Unknown"},
            {"name": "France", "iso3": "FRA"},
        ]
        schema = RecordSchema.resolve(rows, name="name", codes=["iso3"])
        rec_ragged = schema.row_to_record(rows[0], normalizer=_NORM)
        rec_with = schema.row_to_record(rows[1], normalizer=_NORM)
        assert "iso3" not in rec_ragged.codes
        assert rec_with.codes == {"iso3": "FRA"}

    def test_known_systems_inference_union(self) -> None:
        """Inferred codes (via known_systems) also use the union of all rows."""
        rows = [
            {"name": "Unknown"},  # iso3 absent in row 0
            {"name": "France", "iso3": "FRA"},
        ]
        schema = RecordSchema.resolve(
            rows,
            name="name",
            known_systems=frozenset({"iso3"}),
        )
        # iso3 must be inferred as a code despite being absent from row 0.
        assert "iso3" in schema.codes

    def test_dict_form_codes_also_uses_union(self) -> None:
        """dict-form codes= also benefit from the union avail."""
        rows = [
            {"name": "Unknown"},
            {"name": "France", "country_code": "FRA"},
        ]
        # dict-form: {system: actual_column}; column is "country_code"
        schema = RecordSchema.resolve(rows, name="name", codes={"iso3": "country_code"})
        assert schema.codes == {"iso3": "country_code"}
        rec_ragged = schema.row_to_record(rows[0], normalizer=_NORM)
        rec_france = schema.row_to_record(rows[1], normalizer=_NORM)
        assert "iso3" not in rec_ragged.codes
        assert rec_france.codes == {"iso3": "FRA"}

    def test_empty_rows_avail_stays_empty(self) -> None:
        """Empty row list still produces an empty avail (no KeyError)."""
        schema = RecordSchema.resolve([], name="name")
        assert schema.names == ["name"]

    def test_all_rows_ragged_different_columns(self) -> None:
        """When every row has a different column set, union covers all."""
        rows = [
            {"name": "Alpha", "iso3": "AAA"},
            {"name": "Beta", "iso2": "BB"},
            {"name": "Gamma", "wikidata": "Q999"},
        ]
        schema = RecordSchema.resolve(
            rows,
            name="name",
            known_systems=frozenset({"iso3", "iso2", "wikidata"}),
        )
        # All three systems must be inferred via the union.
        assert "iso3" in schema.codes
        assert "iso2" in schema.codes
        assert "wikidata" in schema.codes
