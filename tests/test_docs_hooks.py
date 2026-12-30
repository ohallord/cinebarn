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
            description = fields["description"].strip("\"'")
            self.assertLessEqual(len(description), 160, f"{uri} description is {len(description)} characters")

    def test_overview_titles_are_specific(self):
        expected = {
            "FEATURES.md": "Feature list: library scan, duplicates, requests and H.265",
            "INSTALL.md": "Install with Docker, Helm or systemd",
            "SYSTEM_DESIGN.md": "System design: portal, watcher, worker and data model",
            "THREAT_MODEL.md": "Threat model: protections, trust and out of scope",
            "faq.md": "FAQ: downloads, media servers, GPU and file deletion",
            "getting-started.md": "Quick start: install, sign in and run a library scan",
            "admin-guide/index.md": "Admin guide: connect services, users and daily operation",
            "user-guide/index.md": "User guide: browse, search and request titles",
            "user-guide/library-and-search.md": "Library and search: filter, sort and find titles",
            "admin-guide/users-and-security.md": "Users and security: accounts, 2FA and HTTPS",
        }
        for uri, title in expected.items():
            block = hooks._FRONT_MATTER.match((ROOT / "docs" / uri).read_text(encoding="utf-8"))
            self.assertIsNotNone(block, uri)
            fields = dict(line.split(": ", 1) for line in block.group(0).splitlines() if ": " in line)
            self.assertEqual(fields.get("title", "").strip("\"'"), title, uri)

    def test_how_to_titles_stay_search_specific(self):
        expected = {
            "admin-guide/find-duplicate-movies.md":
                "Find and remove duplicate movies in Plex, Jellyfin and Radarr",
            "user-guide/overseerr-alternatives.md":
                "Overseerr alternatives for Plex, Jellyfin and Emby",
        }
        for uri, title in expected.items():
            block = hooks._FRONT_MATTER.match((ROOT / "docs" / uri).read_text(encoding="utf-8"))
            fields = dict(line.split(": ", 1) for line in block.group(0).splitlines() if ": " in line)
            self.assertEqual(fields.get("title", "").strip("\"'"), title, uri)

    def test_homepage_links_the_ranking_guides(self):
        home = (ROOT / "docs" / "index.md").read_text(encoding="utf-8")
        for href in (
            "admin-guide/radarr-sonarr-hardlinks.md",
            "admin-guide/find-duplicate-movies.md",
            "admin-guide/delete-unwatched.md",
            "admin-guide/h265-migration.md",
        ):
            self.assertIn(href, home)

    def test_hardlink_guide_answers_the_search_in_the_opening(self):
        text = (ROOT / "docs" / "admin-guide" / "radarr-sonarr-hardlinks.md").read_text(encoding="utf-8")
        opening = text.split("## Check whether a file is hardlinked", 1)[0].lower()
        for phrase in ("same filesystem", "one parent folder", "matching paths", "write permission"):
            self.assertIn(phrase, opening)
        block = hooks._FRONT_MATTER.match(text)
        fields = dict(line.split(": ", 1) for line in block.group(0).splitlines() if ": " in line)
        self.assertEqual(
            fields.get("title", "").strip("\"'"),
            "Radarr or Sonarr hardlinks not working: how to fix it",
        )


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

    def test_later_screenshots_are_lazy_loaded(self):
        html = (
            '<img alt="logo" src="assets/logo.svg">'
            '<img alt="Library view with movie cards" src="screenshots/library.png">'
            '<img alt="Duplicates ranked by quality score" src="screenshots/duplicates.png">'
            '<img src="screenshots/mobile-library.png" width="280" alt="Library on a phone">'
        )
        out = hooks.lazy_load_screenshots(html)
        self.assertIn('src="screenshots/library.png"', out)
        self.assertNotIn('src="screenshots/library.png" loading="lazy"', out)
        self.assertIn('src="screenshots/duplicates.png" loading="lazy"', out)
        self.assertIn('alt="Library on a phone" loading="lazy"', out)
        self.assertNotIn("assets/logo.svg\" loading=", out)

    def test_lowercase_aliases_keep_the_uppercase_canonical(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            original = site / "FEATURES" / "index.html"
            original.parent.mkdir()
            original.write_text("<html>Features</html>", encoding="utf-8")
            hooks.write_case_aliases(site, "https://docs.cinebarn.io/")
            alias = (site / "features" / "index.html").read_text(encoding="utf-8")
            self.assertTrue(original.is_file())
            self.assertIn('rel="canonical" href="https://docs.cinebarn.io/FEATURES/"', alias)
            self.assertIn("url=https://docs.cinebarn.io/FEATURES/", alias)
            self.assertFalse((site / "install").exists())


class DocsScreenshotSizeTest(unittest.TestCase):
    def test_published_screenshots_stay_small_and_keep_png_paths(self):
        shots = ROOT / "docs" / "screenshots"
        limits = {
            "library.png": 160_000,
            "mobile-library.png": 120_000,
            "logs.png": 130_000,
        }
        for path in sorted(shots.glob("*.png")):
            self.assertTrue(path.is_file(), path.name)
            limit = limits.get(path.name, 90_000)
            self.assertLessEqual(path.stat().st_size, limit, path.name)


if __name__ == "__main__":
    unittest.main()
