"""Shared Wikidata SPARQL HTTP request. Not public API.

Consumed by:

- ``resolvekit.calibration.adapters.wikidata`` (entity-type label sweeps)
- ``benchmarks.build.sources.wikidata`` (same sweep, for benchmark data)
- ``resolvekit.builder.sources.wikidata.sitelinks`` (sitelink-count lookups
  for the geo prominence enrichment)

Each consumer owns its own cache policy, USER_AGENT, query template, and
row-shaping logic; this module owns only the HTTP + JSON-bindings unwrap.
"""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request

WIKIDATA_SPARQL_URL = "https://query.wikidata.org/sparql"

SPARQL_TEMPLATE = """\
SELECT ?item ?itemLabel ?altLabel WHERE {{
  ?item wdt:P31/wdt:P279* wd:{entity_type} .
  OPTIONAL {{ ?item skos:altLabel ?altLabel . FILTER(LANG(?altLabel) = "{lang}") }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "{lang}" }}
}}
LIMIT {limit}
"""

GEO_ENTITY_TYPES: tuple[str, ...] = ("Q6256", "Q3624078", "Q10864048", "Q515")
ORG_ENTITY_TYPES: tuple[str, ...] = ("Q484652", "Q163740", "Q4830453", "Q7210356")


def sparql_request(
    *,
    query: str,
    user_agent: str,
    timeout: float = 30,
    max_retries: int = 3,
    initial_backoff: float = 2.0,
) -> list[dict]:
    """Run one Wikidata SPARQL query and return the result bindings.

    The query is sent by POST, because WDQS rejects long GET URLs with 414 or 431.
    Network errors, unreadable responses, 5xx and 429 are retried with exponential
    backoff, and the last error is raised. Any other 4xx is raised at once. A 200
    response with no rows returns ``[]``.
    """
    body = urllib.parse.urlencode({"query": query, "format": "json"}).encode("utf-8")
    req = urllib.request.Request(
        WIKIDATA_SPARQL_URL,
        data=body,
        headers={
            "User-Agent": user_agent,
            "Accept": "application/sparql-results+json",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    attempt = 0
    while True:
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read())["results"]["bindings"]
        except urllib.error.HTTPError as exc:
            if attempt == max_retries or (exc.code < 500 and exc.code != 429):
                raise
        except (OSError, http.client.HTTPException, ValueError):
            if attempt == max_retries:
                raise
        time.sleep(initial_backoff * (2**attempt))
        attempt += 1


def sparql_query(
    *,
    entity_type: str,
    lang: str,
    limit: int,
    user_agent: str,
) -> list[dict]:
    """Execute the entity-type/language sweep query and return bindings."""
    query = SPARQL_TEMPLATE.format(entity_type=entity_type, lang=lang, limit=limit)
    return sparql_request(query=query, user_agent=user_agent)
