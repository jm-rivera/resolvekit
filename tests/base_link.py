"""Link a pack builder to a base pack on disk."""

from resolvekit.core.sqlite_snapshot import SQLiteSnapshot


def link_to_base(builder, base_dir, normalizer):
    builder.configure_byod(
        "legacy",
        normalizer=normalizer,
        base_snapshots=[SQLiteSnapshot.capture(base_dir / "entities.sqlite")],
    )
