"""How a resolver opens, shares and closes capabilities of your own."""

import pickle
import subprocess
import sys
import warnings
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date
from textwrap import dedent
from threading import Barrier

import pytest

from resolvekit import ResolutionContext, Resolver, ResolverClosedError
from resolvekit.capabilities import (
    Capability,
    Catalogue,
    DefaultMatching,
    ForDomain,
    Match,
    PreferTypes,
    Question,
)

ROWS = [
    {"id": "A17", "name": "Aster Marine", "size": 3},
    {"id": "B28", "name": "Beetle Tools", "size": 4},
]


def companies(*capabilities, rows=ROWS) -> Resolver:
    return Resolver.from_records(
        rows,
        id="id",
        name="name",
        attrs=["size"],
        capabilities=capabilities,
        cache=False,
        warm=False,
    )


@dataclass(frozen=True, eq=False)
class Opened(Capability):
    """Records when it is opened and closed, and answers only while it is open."""

    name: str
    log: list[str]
    fails: str = ""
    suppresses: bool = False

    @contextmanager
    def open(self, catalogue: Catalogue) -> Iterator[Capability]:
        if self.fails == "open":
            raise ConnectionError("no index")
        self.log.append(f"open {self.name}")
        try:
            yield Answers(self, dict(catalogue.names()))
        except ConnectionError:
            if not self.suppresses:
                raise
        finally:
            self.log.append(f"close {self.name}")
            if self.fails == "close":
                raise ConnectionError("lost")


@dataclass(frozen=True, eq=False)
class Answers(Capability):
    # What open() yields has a name of its own, which counts for nothing.
    declared: Opened
    ids: dict[str, str]

    def match(self, question: Question) -> Match | None:
        text = question.text.removeprefix(f"{self.declared.name}: ")
        return Match(id=self.ids[text]) if text != question.text else None


def test_open_is_entered_before_use_and_left_in_reverse_order():
    log: list[str] = []
    first, second = Opened("first", log), Opened("second", log)
    with companies(first, DefaultMatching(), second) as resolver:
        assert log == ["open first", "open second"]
        assert resolver.resolve_id("first: Aster Marine") == "custom/A17"
        assert resolver.resolve_id("second: Beetle Tools") == "custom/B28"
        [use, _] = resolver.profile.for_domain("custom").custom
        assert (use.name, use.methods) == ("first", ("match",))
        assert pickle.loads(pickle.dumps(resolver.profile)) == resolver.profile
        assert len(log) == 2
    assert log[2:] == ["close second", "close first"]
    resolver.close()
    assert len(log) == 4


@pytest.mark.parametrize("suppresses", [False, True])
def test_an_error_in_open_stops_the_resolver_and_closes_the_others(suppresses):
    log: list[str] = []
    first = Opened("first", log, suppresses=suppresses)
    with pytest.raises(ConnectionError, match="no index"):
        companies(first, Opened("second", log, fails="open"))
    assert log == ["open first", "close first"]


def test_an_error_after_open_closes_the_capabilities_before_the_data():
    log: list[str] = []

    class ReadsOnClose(Opened):
        @contextmanager
        def open(self, catalogue):
            with super().open(catalogue) as answers:
                try:
                    yield answers
                finally:
                    log.append(f"{self.name} read {len(dict(catalogue.names()))}")

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(UserWarning, match="PreferTypes"):
            companies(
                ReadsOnClose("first", log),
                ReadsOnClose("second", log),
                DefaultMatching(),
                PreferTypes("custom.unknown"),
            )
    assert log == [
        "open first",
        "open second",
        "second read 2",
        "close second",
        "first read 2",
        "close first",
    ]


def test_an_error_on_closing_is_raised_after_the_others_are_closed():
    log: list[str] = []
    resolver = companies(Opened("first", log), Opened("second", log, fails="close"))
    path = resolver._selection.bases[0].load_path
    with pytest.raises(ConnectionError, match="lost"):
        resolver.close()
    assert log[2:] == ["close second", "close first"]
    assert not path.exists()


class YieldsNoCapability(Opened):
    @contextmanager
    def open(self, catalogue):
        yield dict(catalogue.names())


class YieldsNoMethod(Opened):
    @contextmanager
    def open(self, catalogue):
        yield Capability()


@pytest.mark.parametrize("kind", [YieldsNoCapability, YieldsNoMethod])
def test_open_must_yield_a_capability_that_answers(kind):
    log: list[str] = []
    with pytest.raises(TypeError):
        companies(Opened("first", log), kind("second", log))
    assert log == ["open first", "close first"]


def test_an_overriding_class_needs_a_match():
    @dataclass(frozen=True, eq=False)
    class OnlySearches(Capability):
        overrides_stored = True

        def search(self, question):
            return []

    with pytest.raises(TypeError, match="overrides_stored"):
        companies(OnlySearches())


def test_the_declared_object_describes_the_capability():
    @dataclass(frozen=True, eq=False)
    class Inner(Capability):
        version = "inner"
        batch_size = 1
        hint_keys = frozenset({"inner"})
        overrides_stored = True
        calls: list[int]

        def match_bulk(self, questions):
            self.calls.append(len(questions))
            return {q: Match(id="custom/B28") for q in questions}

    @dataclass(frozen=True, eq=False)
    class Outer(Capability):
        version = "outer"
        hint_keys = frozenset({"outer"})
        calls: list[int]

        @contextmanager
        def open(self, catalogue):
            yield Inner(self.calls)

    outer = Outer([])
    with companies(outer) as resolver:
        rows = resolver.bulk(
            values=["zzqx", "Aster Marine"], context={"hints": {"outer": 1}}, to=None
        )
        assert outer.calls == [2]
        # It does not override the stored name, as Inner would.
        assert [row.status for row in rows] == ["resolved", "ambiguous"]
        [profile] = resolver.profile.for_domain("custom").custom
        assert (profile.name, profile.version) == ("Outer", "outer")
        assert not profile.overrides_stored
        assert (profile.batch_size, profile.hint_keys) == (256, {"outer"})


@pytest.mark.parametrize("change", ["variant", "augment"])
def test_a_resolver_made_from_another_opens_its_own(change):
    log: list[str] = []
    base = companies(Opened("one", log))
    if change == "variant":
        other = base.variant(capabilities=base.capabilities)
    else:
        other = base.augment(
            [{"name": "Aster Marine", "alias": "Trawler"}],
            link_on=["name"],
            add_aliases="alias",
            cache=False,
        )
    assert log == ["open one"] * 2
    base.close()
    assert log == [*["open one"] * 2, "close one"]
    with other:
        assert other.resolve_id("one: Aster Marine") == "custom/A17"
        if change == "augment":
            assert other.resolve_id("one: Trawler") == "custom/A17"
    assert log[3:] == ["close one"]


def test_a_running_call_keeps_the_capability_open():
    inside, closed = Barrier(2, timeout=10), Barrier(2, timeout=10)
    log: list[str] = []

    @dataclass(frozen=True, eq=False)
    class Slow(Capability):
        @contextmanager
        def open(self, catalogue):
            yield Uses(catalogue)
            log.append("closed")

    @dataclass(frozen=True, eq=False)
    class Uses(Capability):
        catalogue: Catalogue

        def match(self, question):
            inside.wait()
            closed.wait()
            assert not log
            [record, _] = sorted(self.catalogue.entities(), key=lambda e: e.entity_id)
            [name] = {n for n, eid in self.catalogue.names() if eid == record.entity_id}
            assert self.catalogue.get([record.entity_id]) == {"custom/A17": record}
            assert self.catalogue.allowed(question) is None
            return Match(name=name)

    resolver = companies(Slow())
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(resolver.resolve_id, "zzqx")
        inside.wait()
        resolver.close()
        closed.wait()
        assert running.result() == "custom/A17"
    assert log == ["closed"]
    with pytest.raises(ResolverClosedError):
        resolver.resolve_id("zzqx")


def test_several_threads_use_one_opened_object():
    together = Barrier(4, timeout=10)
    log: list[str] = []

    @dataclass(frozen=True, eq=False)
    class Shared(Opened):
        def match(self, question):
            together.wait()  # Fails unless four calls run at once.
            return Match(id="custom/A17")

        @contextmanager
        def open(self, catalogue):
            self.log.append("open")
            yield self

    with companies(Shared("shared", log)) as resolver, ThreadPoolExecutor(4) as pool:
        found = list(pool.map(resolver.resolve_id, ["zzqa", "zzqb", "zzqc", "zzqd"]))
    assert found == ["custom/A17"] * 4
    assert log == ["open"]


FORK = dedent(
    """
    import os, sys
    from contextlib import contextmanager
    from resolvekit import Resolver
    from resolvekit.capabilities import Capability, Match

    parent = os.getpid()

    def say(what):
        who = "parent" if os.getpid() == parent else "child"
        os.write(1, f"{who} {what}\\n".encode())

    class Service(Capability):
        @contextmanager
        def open(self, catalogue):
            say("open")
            if os.getpid() != parent and case == "fails":
                raise ConnectionError("no service")
            try:
                yield Client(os.getpid())
            finally:
                say("close")

    class Client(Capability):
        def __init__(self, pid):
            self.pid = pid
        def match(self, question):
            say("asked" if self.pid == os.getpid() else "asked with a foreign client")
            return Match(id="custom/A17")

    case = sys.argv[1]
    resolver = Resolver.from_records(
        [{"id": "A17", "name": "Aster Marine", "reg": "777"}],
        id="id", name="name", codes=["reg"],
        capabilities=[Service()], cache=False, warm=False,
    )
    resolver.resolve_id("first text")
    if not (child := os.fork()):
        if case == "fails":
            for _ in range(2):
                try:
                    resolver.resolve("second text")
                except ConnectionError:
                    say("raised")
        elif case == "not asked":
            resolver.resolve("unknown")
            resolver.resolve("777", from_system="reg")
            resolver.bulk(values=["777"], from_system="reg")
        elif case != "unused":
            resolver.resolve_id("second text")
        if case != "used":
            resolver.close()
        # Runs what is left at the end of a process, unlike os._exit().
        sys.exit(0)
    assert os.waitpid(child, 0)[1] == 0
    resolver.resolve_id("third text")
    resolver.close()
    """
)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no fork")
@pytest.mark.parametrize(
    ("case", "child"),
    [
        ("closed", ["open", "asked", "close"]),
        ("unused", []),
        ("not asked", []),
        ("fails", ["open", "raised"] * 2),
    ],
)
def test_a_forked_child_opens_its_own_and_leaves_that_of_its_parent(case, child):
    done = subprocess.run(
        [sys.executable, "-W", "ignore", "-c", FORK, case],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    said = {"parent": [], "child": []}
    for line in done.stdout.splitlines():
        who, what = line.split(" ", 1)
        said[who].append(what)
    assert said == {"parent": ["open", "asked", "asked", "close"], "child": child}


# The catalogue


@dataclass(frozen=True, eq=False)
class Reads(Capability):
    """Hands out its catalogue."""

    given: list[Catalogue]
    name: str = "reads"
    version: str | None = None

    @contextmanager
    def open(self, catalogue):
        self.given.append(catalogue)
        yield self

    def match(self, question):
        return None


@contextmanager
def catalogue_of(capability=None, *, rows=ROWS):
    given: list[Catalogue] = []
    with companies(capability or Reads(given), rows=rows):
        yield (given or capability.given)[-1]


def test_catalogue_reads_the_records():
    with catalogue_of() as catalogue:
        assert catalogue.domains == {"custom"}
        names = [("Aster Marine", "custom/A17"), ("Beetle Tools", "custom/B28")]
        assert sorted(catalogue.names()) == names
        records = {one.entity_id: one for one in catalogue.entities()}
        assert {eid: one.attributes["size"] for eid, one in records.items()} == {
            "custom/A17": 3,
            "custom/B28": 4,
        }
        assert catalogue.get(["custom/A17", "nowhere/1"]) == {
            "custom/A17": records["custom/A17"]
        }


def test_catalogue_covers_the_domains_of_the_capability():
    everywhere, scoped = Reads([]), Reads([], name="scoped")
    with Resolver.auto(
        domains=["geo", "org"],
        warm=False,
        capabilities=[everywhere, ForDomain("geo", [scoped])],
    ):
        [both], [geo] = everywhere.given, scoped.given
        assert both.domains == {"geo", "org"}
        assert geo.domains == {"geo"}
        for read in (
            lambda c: {eid for _, eid in c.names()},
            lambda c: {one.entity_id for one in c.entities()},
            lambda c: set(c.get(["country/KEN", "org/oecd:provider:963"])),
        ):
            assert read(geo) < read(both)
            assert "country/KEN" in read(geo)
            assert "org/oecd:provider:963" in read(both) - read(geo)


def test_cache_dir_depends_on_what_changes_the_files(tmp_path, monkeypatch):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))

    def directory(*depends_on, rows=ROWS, **fields):
        with catalogue_of(replace(Reads([]), **fields), rows=rows) as catalogue:
            return catalogue.cache_dir(*depends_on)

    first = directory("minilm")
    (first / "vectors").write_text("saved")
    again = directory("minilm")
    assert (again / "vectors").read_text() == "saved"
    assert tmp_path in first.parents
    others = [
        directory(),
        directory("mpnet"),
        directory("minilm", "2"),
        directory("minilm", name="a/../b"),
        directory("minilm", version="2"),
        directory("minilm", rows=[*ROWS, {"id": "C", "name": "Cobalt"}]),
    ]
    assert len({first, *others}) == 7
    assert all(tmp_path in other.resolve().parents for other in others)


@pytest.fixture(scope="module")
def both() -> Iterator[tuple[Resolver, Catalogue, Catalogue]]:
    everywhere, scoped = Reads([]), Reads([], name="scoped")
    with Resolver.auto(
        domains=["geo", "org"],
        warm=False,
        capabilities=[everywhere, ForDomain("org", [scoped])],
    ) as resolver:
        yield resolver, everywhere.given[0], scoped.given[0]


CONTEXTS = [
    ResolutionContext(**fields)
    for fields in (
        {},
        {"hints": {"year": 1}},
        {"entity_types": ["geo.country"]},
        {"entity_types": ["geo.city", "org.agency"]},
        {"entity_types": ["org.nothing"]},
        {"attributes": {"region": "Africa"}},
        {"country": "FR"},
        {"country": "USA", "entity_types": ["geo.country"]},
        # No record has these codes, so they do not filter.
        {"country": "XK"},
        {"country": "ZZ"},
        {"country": "SUN"},
        {"country": "ZZ", "parent_ids": ["country/FRA"]},
        {"parent_ids": ["country/FRA"]},
        {"parent_ids": ["country/USA"]},
        {"parent_ids": ["northamerica"]},
        {"parent_ids": ["Africa", "country/KEN"]},
        {"parent_ids": ["EU"], "as_of": date(2010, 1, 1)},
        {"parent_ids": ["EU"]},
        {"parent_ids": ["OECD"], "country": "FR"},
        {"as_of": date(1970, 1, 1)},
        {"as_of": date(2020, 1, 1), "entity_types": ["geo.country"]},
        # The UN and NATO are records of geo that belong to the domain org.
        {"entity_types": ["org"]},
    )
]


@pytest.mark.parametrize("context", CONTEXTS, ids=range(len(CONTEXTS)))
def test_allowed_agrees_with_the_filter_on_answers(both, context):
    """Filter every record as the resolver filters one answer, and compare."""
    resolver, everywhere, organizations = both
    runner = resolver._runner
    # The second time, the work is shared with the first.
    for text in ("zzqx", "France", "Africa", "zzqy"):
        for catalogue, asked in (
            (everywhere, {"geo", "org"}),
            (everywhere, {"geo"}),
            (everywhere, {"org"}),
            (organizations, {"org"}),
        ):
            query, prepared = resolver._query_preparer.prepare_query(
                text, context, frozenset(asked)
            )
            stored = [
                (domain, entity_id)
                for domain in sorted((query.domains or asked) & catalogue.domains)
                for entity_id in sorted(
                    resolver._runner.store_for_domain(domain).all_entity_ids()
                )
            ]
            kept = {eid for _, eid in runner.retain_in_scope(query, prepared, stored)}
            question = Question(
                text, context, query.domains or asked, _scopes=prepared._scopes
            )
            allowed = catalogue.allowed(question)
            if allowed is None:
                assert len(kept) == len(stored)
                assert catalogue.domains <= question.domains
            else:
                assert allowed == kept


def test_allowed_has_the_bodies_and_no_place_for_the_domain_org():
    given: list[Catalogue] = []
    seen = []

    class Asks(Reads):
        def match(self, question):
            # What the call searches is no part of the context of the question.
            assert question.context == ResolutionContext()
            seen.append(given[-1].allowed(question))

    with Resolver.auto(
        domains=["geo", "org"], warm=False, capabilities=[Asks(given)]
    ) as resolver:
        resolver.resolve("zzqx", domain="org")
        resolver.bulk(["zzqx"], domain="org")
        resolver.parse("NATO met", domain="org")
    assert len(seen) == 3
    for allowed in seen:
        assert "groups/UN" in allowed
        assert "country/FRA" not in allowed


def test_allowed_is_none_without_a_filter(both):
    _, everywhere, organizations = both
    assert everywhere.allowed(Question("France")) is None
    hinted = ResolutionContext(hints={"year": 1})
    assert everywhere.allowed(Question("France", hinted)) is None
    # The domains of a row are a filter for a capability that covers more.
    one = frozenset({"org"})
    assert everywhere.allowed(Question("France", domains=one))
    assert organizations.allowed(Question("France", domains=one)) is None


def test_allowed_compares_attributes_as_the_filter_does():
    rows = [
        {"id": "a", "name": "Aa", "size": 1},
        {"id": "b", "name": "Bb", "size": 1.5},
        {"id": "c", "name": "Cc", "size": True},
        {"id": "d", "name": "Dd", "size": "1"},
        {"id": "e", "name": "Ee"},
    ]
    with catalogue_of(rows=rows) as catalogue:
        for wanted, kept in ((1, "a"), (True, "c"), ("1", "d"), ((1.5, "1"), "bd")):
            context = ResolutionContext(attributes={"size": wanted})
            allowed = catalogue.allowed(Question("zzqx", context))
            assert allowed == {f"custom/{one}" for one in kept}
