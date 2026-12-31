"""Records without a declared ID remain unverified across independent opens."""

import pytest

from resolvekit import Resolver
from resolvekit.errors import FingerprintError, ResolvekitWarning


@pytest.mark.parametrize(
    "row", [{"name": "Copper Finch"}, {"name": "Copper Finch", "key": None}]
)
def test_missing_declared_id_is_recorded_in_cached_datapack(tmp_path, monkeypatch, row):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    rows = [row, {"name": "Grey Heron", "key": "h1"}]
    for _ in range(2):
        with (
            pytest.warns(ResolvekitWarning, match="ID column 'key'") as caught,
            Resolver.from_records(
                rows, id="key", name="name", cache=True, warm=False
            ) as base,
        ):
            assert caught[0].filename == __file__
            path = base._selection.bases[0].load_path
            assert base.resolve_id("Copper Finch") == "custom/0"
            with pytest.raises(FingerprintError, match="missing or null declared IDs"):
                base.fingerprint()

        with Resolver.from_datapacks(datapack_paths=[path], warm=False) as reopened:
            assert reopened.resolve_id("Copper Finch") == "custom/0"
            with pytest.raises(FingerprintError, match="missing or null declared IDs"):
                reopened.fingerprint()

    with Resolver.from_records(rows, name="name", cache=True, warm=False) as automatic:
        assert automatic.resolve_id("Copper Finch") == "custom/0"
        assert automatic.fingerprint()
