"""Output pivots for relation queries and parsed mentions."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from resolvekit.core.errors import UnknownCodeSystemError
from resolvekit.core.model.entity_attributes import KNOWN_PIVOTS
from resolvekit.core.model.name_grammar import parse_name_grammar

if TYPE_CHECKING:
    from resolvekit.core.engine.interfaces import ResolverBackend
    from resolvekit.core.model import EntityRecord
    from resolvekit.core.parse.result import ParsedEntity

# Non-scalar KNOWN_PIVOTS that return a list rather than a single string.
_NON_SCALAR_PIVOTS: frozenset[str] = frozenset({"aliases"})


def validate_scalar_pivot(
    to: str,
    *,
    available_code_systems: frozenset[str],
) -> None:
    """Raise ``UnknownCodeSystemError`` if *to* is not a scalar pivot.

    Mirrors the validation in ``Resolver.related()``: rejects non-scalar
    KNOWN_PIVOTS (e.g. ``"aliases"``), validates
    ``name:<...>`` grammar, and rejects unknown code systems.

    Args:
        to: The requested pivot target (e.g. ``"iso3"``, ``"name:fr"``).
        available_code_systems: Code systems declared by the loaded packs.

    Raises:
        UnknownCodeSystemError: *to* is non-scalar, malformed, or unknown.
    """
    scalar_pivots = KNOWN_PIVOTS - _NON_SCALAR_PIVOTS
    if to in _NON_SCALAR_PIVOTS:
        available = sorted(available_code_systems | scalar_pivots)
        raise UnknownCodeSystemError(
            to,
            available,
            hint=f"{to!r} returns a list, not a scalar; available scalars: {available}",
        )
    # name / name:<lang|kind>[:<script>] tokens are scalar; validate grammar.
    _is_name_token = to == "name" or to.startswith("name:")
    if _is_name_token:
        parse_name_grammar(to)  # raises UnknownOutputError on bad grammar
    elif to not in scalar_pivots and to not in available_code_systems:
        available = sorted(available_code_systems | scalar_pivots)
        raise UnknownCodeSystemError(to, available)


def pivot_entities(
    entities: list[EntityRecord],
    to: str,
) -> list[str | None]:
    """Apply a scalar *to* pivot to each entity, returning ``None`` where absent.

    Args:
        entities: Hydrated entity records to pivot.
        to: Scalar pivot target (must already be validated by
            :func:`validate_scalar_pivot`).

    Returns:
        ``list[str | None]`` — one entry per input entity; ``None`` when the
        entity lacks the requested code or attribute.
    """
    return cast(
        "list[str | None]",
        [entity.to(to) for entity in entities],
    )


def apply_to_pivot(
    entities: list[ParsedEntity],
    to: str | list[str] | None,
    *,
    runner: ResolverBackend,
    code_systems: frozenset[str],
) -> list[ParsedEntity]:
    """Apply a ``to=`` output pivot to each RESOLVED entity in *entities*.

    Hydrates distinct entities within their own pack and applies
    the compiled ``OutputSpec``.  NIL spans (``status != RESOLVED``) get
    ``output=None`` regardless.  When ``to`` is ``None``, returns *entities*
    unchanged.

    The bulk-fetch path uses ``runner.store_for_domain``; the ``except
    (ValueError, AttributeError)`` fallback handles packs where the store
    seam is unavailable and falls back to per-entity ``runner.get_entity``.

    Args:
        entities: List of ``ParsedEntity`` objects from the engine.
        to: Raw output spec (e.g. ``"iso3"``), or ``None`` for no pivot.
        runner: ``ResolverBackend`` supplying ``store_for_domain`` /
            ``get_entity``.
        code_systems: Frozenset of code systems known to the resolver scope,
            used to validate the output spec.

    Returns:
        Same list with ``output`` field populated via ``dataclasses.replace``.
    """
    if to is None:
        return entities

    import dataclasses

    from resolvekit.core.api.output_spec import apply_output, compile_output_spec
    from resolvekit.core.model.result import ResolutionStatus

    spec = compile_output_spec(to, "null", known_systems=code_systems)

    # Collect all resolved entity_ids that need hydration, keyed by pack_id.
    ids_by_pack: dict[str, dict[str, None]] = {}
    for e in entities:
        if e.status == ResolutionStatus.RESOLVED and e.entity_id is not None:
            pack = e.pack_id or ""
            ids_by_pack.setdefault(pack, {})[e.entity_id] = None

    # Bulk-fetch per pack using the public store_for_domain seam.
    records: dict[str, dict[str, EntityRecord]] = {}
    for pack, eids in ids_by_pack.items():
        try:
            store = runner.store_for_domain(pack)
            records[pack] = store.bulk_get_entities(list(eids))
        except (ValueError, AttributeError):
            # Pack not found via store_for_domain — fall back per-entity.
            records[pack] = {}
            for eid in eids:
                rec = runner.get_entity(eid)
                if rec is not None:
                    records[pack][eid] = rec

    result: list[ParsedEntity] = []
    for e in entities:
        if e.status != ResolutionStatus.RESOLVED or e.entity_id is None:
            result.append(e)
            continue
        entity_record = records[e.pack_id or ""].get(e.entity_id)
        if entity_record is None:
            result.append(e)
            continue
        output_val = apply_output(entity_record, spec, scalar=True)
        result.append(dataclasses.replace(e, output=output_val))
    return result
