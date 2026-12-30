"""Test schema inference across ragged input rows."""

from __future__ import annotations

from resolvekit._core.byod.intake import RecordSchema


class TestRaggedLinkColPresentInRow0AbsentLater:
    """Row 0 has the link column and a later row does not.

    The build loop's link_keys filter sends rows without it to on_miss.
    """

    def test_schema_allows_col_missing_from_later_row(self) -> None:
        rows = [
            {"name": "Alpha", "iso3": "AAA"},
            {"name": "Beta", "iso3": "BBB"},
            {"name": "Gamma"},  # no iso3
        ]
        schema = RecordSchema.resolve(rows, name="name", codes=["iso3"])
        assert schema.codes == {"iso3": "iso3"}

    def test_record_without_link_col_has_empty_codes(self) -> None:
        rows = [
            {"name": "Alpha", "iso3": "AAA"},
            {"name": "Gamma"},  # iso3 absent
        ]
        schema = RecordSchema.resolve(rows, name="name", codes=["iso3"])
        record_with = schema.row_to_record(rows[0])
        record_without = schema.row_to_record(rows[1])
        assert record_with.codes == {"iso3": "AAA"}
        # The build loop sends a row with no iso3 code to on_miss.
        assert "iso3" not in record_without.codes

    def test_known_systems_inference_allows_later_only_col(self) -> None:
        rows = [
            {"name": "Alpha"},  # iso3 absent in row 0
            {"name": "Beta", "iso3": "BBB"},
        ]
        schema = RecordSchema.resolve(
            rows,
            name="name",
            known_systems=frozenset({"iso3"}),
        )
        assert "iso3" in schema.codes


class TestRaggedLinkColAbsentInRow0PresentLater:
    """Row 0 lacks the link column and a later row has it.

    The schema takes its columns from all rows, so row 0 has no iso3 code and
    goes to on_miss.
    """

    def test_schema_recognises_col_only_in_later_row(self) -> None:
        rows = [
            {"name": "Unknown"},  # iso3 absent in row 0
            {"name": "France", "iso3": "FRA"},
        ]
        schema = RecordSchema.resolve(rows, name="name", codes=["iso3"])
        assert "iso3" in schema.codes

    def test_row0_without_col_has_empty_codes(self) -> None:
        rows = [
            {"name": "Unknown"},
            {"name": "France", "iso3": "FRA"},
        ]
        schema = RecordSchema.resolve(rows, name="name", codes=["iso3"])
        rec_ragged = schema.row_to_record(rows[0])
        rec_with = schema.row_to_record(rows[1])
        assert "iso3" not in rec_ragged.codes
        assert rec_with.codes == {"iso3": "FRA"}

    def test_known_systems_inference_union(self) -> None:
        rows = [
            {"name": "Unknown"},  # iso3 absent in row 0
            {"name": "France", "iso3": "FRA"},
        ]
        schema = RecordSchema.resolve(
            rows,
            name="name",
            known_systems=frozenset({"iso3"}),
        )
        assert "iso3" in schema.codes

    def test_dict_form_codes_also_uses_union(self) -> None:
        rows = [
            {"name": "Unknown"},
            {"name": "France", "country_code": "FRA"},
        ]
        schema = RecordSchema.resolve(rows, name="name", codes={"iso3": "country_code"})
        assert schema.codes == {"iso3": "country_code"}
        rec_ragged = schema.row_to_record(rows[0])
        rec_france = schema.row_to_record(rows[1])
        assert "iso3" not in rec_ragged.codes
        assert rec_france.codes == {"iso3": "FRA"}

    def test_empty_rows_avail_stays_empty(self) -> None:
        schema = RecordSchema.resolve([], name="name")
        assert schema.names == ["name"]

    def test_all_rows_ragged_different_columns(self) -> None:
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
        assert "iso3" in schema.codes
        assert "iso2" in schema.codes
        assert "wikidata" in schema.codes
