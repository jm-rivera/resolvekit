# Advanced

These modules build the data packs that ship with resolvekit. Most users never import them. They require the `[data]` and `[calibration]` extras.

!!! info "Why"
    The core Resolver loads pre-built, bundled data. The builder rebuilds the `geo` and `org` packs from their sources, and supports no other domain. The calibration module fits a curve that turns scores into probabilities, from labelled examples. The data packs of resolvekit have no such curve. To load data of your own, use [`Resolver.from_records()`](../how-to/bring-your-own-data.md) or [`augment()`](../how-to/bring-your-own-data.md).

## Data builder

::: resolvekit.builder

## Calibration

::: resolvekit.calibration

---

## Next

[Module-level API](api.md) — The convenience functions (`rk.resolve`, `rk.bulk`, `rk.entity`, etc.) for day-to-day resolution without touching builder or calibration.

[Scores](../explanation/scores.md) — What the scores mean.
