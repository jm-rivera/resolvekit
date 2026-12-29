"""Check an installed wheel from named records through offline CLI replay."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        os.environ["RESOLVEKIT_OFFLINE"] = "1"
        os.environ["RESOLVEKIT_CACHE_DIR"] = str(root / "cache")

        from resolvekit import Resolver, ResolverSpec
        from resolvekit.capabilities import ExactMatching
        from resolvekit.evals import Case, Dataset
        from resolvekit.specs import RecordSource

        recipe = ResolverSpec(
            sources=[RecordSource("companies", name="name", id="key", cache=False)],
            capabilities=[ExactMatching()],
        )
        inputs = {"companies": [{"key": "A17", "name": "Aster Marine"}]}
        restored = ResolverSpec.model_validate_json(recipe.model_dump_json())
        with Resolver.from_spec(restored, inputs=inputs) as resolver:
            snapshot = resolver.snapshot()

        query = "Aster Marine"
        entity_id = "custom/A17"
        with snapshot:
            checks = Dataset(
                cases=[Case(query, id="a", expected=entity_id)], pack_id="custom"
            )
            checks.evaluate(snapshot).assert_passed()
            bundle = snapshot.export(root / "release")

        labels = root / "labels.json"
        labels.write_text(
            json.dumps(
                {
                    "pack_id": "custom",
                    "cases": [{"id": "a", "input": query, "expected": entity_id}],
                }
            ),
            encoding="utf-8",
        )
        report = root / "report.json"
        cli = [sys.executable, "-I", "-m", "resolvekit.evals"]
        subprocess.run(
            [*cli, "run", labels, "--bundle", bundle, "--output", report], check=True
        )
        subprocess.run([*cli, "check", report], check=True)


if __name__ == "__main__":
    main()
