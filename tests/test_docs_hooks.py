"""The docs-site hooks (scripts/docs_hooks.py): llms.txt and structured data."""
import importlib.util
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("docs_hooks", ROOT / "scripts" / "docs_hooks.py")
hooks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hooks)


def page(uri, title, description=""):
    meta = {"description": description} if description else {}
    return SimpleNamespace(file=SimpleNamespace(src_uri=uri), title=title, meta=meta)


class DocsFrontMatterTest(unittest.TestCase):
    def test_plain_values_hold_no_yaml_mapping_marker(self):
        # An unquoted ": " makes the block invalid YAML, and MkDocs then silently
        # drops the page's title and description.
        bad = []
        for path in sorted((ROOT / "docs").rglob("*.md")):
            block = hooks._FRONT_MATTER.match(path.read_text(encoding="utf-8"))
            for line in block.group(0).splitlines() if block else []:
                _, sep, value = line.partition(": ")
                if sep and ": " in value and not value.startswith(('"', "'")):
                    bad.append(f"{path.relative_to(ROOT)}: {line[:60]}")
        self.assertEqual(bad, [])


class DocsSearchMetadataTest(unittest.TestCase):
    def test_every_nav_page_has_its_own_title_and_description(self):
        # A page without a description falls back to the site-wide one, so search
        # results show the same snippet for several pages.
        nav = (ROOT / "mkdocs.yml").read_text(encoding="utf-8").split("\nnav:\n", 1)[1]
        uris = re.findall(r": (\S+\.md)$", nav, flags=re.M)
        self.assertGreater(len(uris), 20)
        seen = {"title": {}, "description": {}}
        for uri in uris:
            block = hooks._FRONT_MATTER.match((ROOT / "docs" / uri).read_text(encoding="utf-8"))
            self.assertIsNotNone(block, uri)
            fields = dict(line.split(": ", 1) for line in block.group(0).splitlines() if ": " in line)
            self.assertIn("description", fields, uri)
            for key in seen:
                value = fields.get(key, uri).strip("\"'")
                self.assertNotIn(value, seen[key], f"{uri} repeats the {key} of {seen[key].get(value)}")
                seen[key][value] = uri

    def test_rendered_titles_are_short_enough_for_search_results(self):
        # Bing flags a <title> over 70 characters. The theme adds the site name to
        # every page except the home page, so the suffix counts too.
        long = []
        for path in sorted((ROOT / "docs").rglob("*.md")):
            block = hooks._FRONT_MATTER.match(path.read_text(encoding="utf-8"))
            title = re.search(r"^title: (.+)$", block.group(0), flags=re.M) if block else None
            if not title:
                continue
            uri = path.relative_to(ROOT / "docs").as_posix()
            rendered = title.group(1).strip("\"'") + ("" if uri == "index.md" else " - Cinebarn")
            if len(rendered) >= 70:
                long.append(f"{uri}: {len(rendered)}")
        self.assertEqual(long, [])


class DocsSiteUrlTest(unittest.TestCase):
    def test_robots_sitemap_matches_site_url(self):
        config = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
        site_url = next(line.split(" ", 1)[1] for line in config.splitlines()
                        if line.startswith("site_url: "))
        robots = (ROOT / "docs" / "robots.txt").read_text(encoding="utf-8")
        self.assertIn(f"Sitemap: {site_url}sitemap.xml", robots.splitlines())


class DocsHooksTest(unittest.TestCase):
    def test_build_writes_llms_files_in_nav_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = {"site_dir": tmp, "site_name": "Cinebarn", "site_description": "Summary.",
                      "site_url": "https://example.test/", "nav": [
                          {"Home": "index.md"}, {"Admin": [{"Mover": "admin/mover.md"}]}]}
            hooks.on_pre_build(config)
            hooks.on_page_markdown("Move it.\n", page("admin/mover.md", "Mover"), config, None)
            hooks.on_page_markdown("---\ntitle: x\n---\n# Home\n",
                                   page("index.md", "Home", "Start here."), config, None)
            hooks.on_post_build(config)
            index = (Path(tmp) / "llms.txt").read_text()
            self.assertIn("> Summary.", index)
            self.assertIn("- [Home](https://example.test/index.md): Start here.", index)
            self.assertLess(index.index("index.md)"), index.index("admin/mover.md)"))
            self.assertEqual((Path(tmp) / "index.md").read_text(), "# Home\n")
            self.assertIn("Move it.", (Path(tmp) / "llms-full.txt").read_text())

    def test_faq_jsonld_is_plain_text_and_script_safe(self):
        faq = page("faq.md", "FAQ")
        hooks.on_page_markdown("# FAQ\n\n## Is it **safe**?\n\nSee [the mover](m.md) "
                               "and `</script>`.\n", faq, {}, None)
        raw = faq.meta["faq_jsonld"]
        self.assertNotIn("<", raw)
        answer = json.loads(raw)["mainEntity"][0]["acceptedAnswer"]["text"]
        self.assertEqual(answer, "See the mover and </script>.")


if __name__ == "__main__":
    unittest.main()
