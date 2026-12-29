"""Direct SPARQL fetchers for Wikidata, used by the builder pipeline.

The builder takes entity attributes from Wikidata, such as sitelink counts for
prominence. :mod:`resolvekit.calibration.adapters.wikidata` takes calibration
labels. Both share the SPARQL HTTP primitive in
``resolvekit.calibration.adapters._wikidata_client``.
"""
