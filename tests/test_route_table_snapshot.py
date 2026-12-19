"""Snapshot of the app's route table (path and methods, from the OpenAPI schema).

Guards pure-move refactors of the API modules: moving handlers between files
must not change what the app serves. Regenerate deliberately with
`UPDATE_ROUTE_SNAPSHOT=1 bash scripts/run_tests.sh` after an intended route change.
"""
import json
import os
import unittest

from media_manager.web.app import app

SNAPSHOT = os.path.join(os.path.dirname(__file__), "route_table_snapshot.json")
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}


def current_route_table():
    """(path, methods) for every route in the OpenAPI schema.

    Reads the schema rather than ``app.routes``: newer FastAPI wraps included
    routers in opaque objects, so walking ``app.routes`` differs by version.
    """
    rows = []
    for path, ops in app.openapi()["paths"].items():
        methods = sorted(m.upper() for m in ops if m in HTTP_METHODS)
        rows.append({"path": path, "methods": methods})
    rows.sort(key=lambda r: (r["path"], r["methods"]))
    return rows


class TestRouteTableSnapshot(unittest.TestCase):
    def test_route_table_matches_snapshot(self):
        table = current_route_table()
        if os.environ.get("UPDATE_ROUTE_SNAPSHOT") == "1":
            with open(SNAPSHOT, "w") as fh:
                json.dump(table, fh, indent=1, sort_keys=True)
                fh.write("\n")
        with open(SNAPSHOT) as fh:
            expected = json.load(fh)
        self.assertEqual(table, expected)


if __name__ == "__main__":
    unittest.main()
