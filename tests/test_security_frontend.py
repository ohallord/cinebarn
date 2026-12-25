"""Stored/reflected XSS regressions: log viewer parsing and unescaped template values."""
import os
import unittest
from unittest.mock import mock_open, patch

from media_manager.web.api.logs import get_recent_log_file_lines

JS_DIR = os.path.join(os.path.dirname(__file__), "..", "media_manager", "web", "static", "js")


def _read(name):
    with open(os.path.join(JS_DIR, name), encoding="utf-8") as f:
        return f.read()


RAW_SINKS = [
    ("logs.js", "[${timeStr}]</span>"),
    ("logs.js", "[${logItem.level || 'INFO'}]</span>"),
    ("logs.js", "${logItem.event_tag || ''}</span>"),
    ("admin_integrations.js", 'value="${smtpHost}"'),
    ("admin_integrations.js", 'value="${smtpPort}"'),
    ("admin_integrations.js", 'value="${smtpSender}"'),
    ("admin_integrations.js", "value=\"${conf.api_key || ''}\""),
    ("admin_integrations.js", 'value="${displayUrl}"'),
    ("admin_integrations.js", ".map(p => p.name).join"),
    ("admin_integrations.js", ".map(f => f.path).join"),
    ("admin_integrations.js", "`: ${data.error}`"),
    ("downloads.js", 'title="${fullTimeStr}">'),
    ("downloads.js", ">${s.size}<"),
    ("downloads.js", ">${s.status}<"),
    ("downloads.js", "${queueData.speed || '0 B/s'}"),
    ("downloads.js", "${queueData.size_remaining || '0 MB'}"),
    ("downloads.js", "${item.percentage}%</b> (${item.size})"),
    ("downloads.js", "<b>${item.timeleft}</b>"),
    ("inventory.js", 'href="${meta.trailer_url}"'),
    ("media_detail.js", "url('${data.backdrop_url}')"),
    ("media_detail.js", 'src="${data.poster_url}"'),
    ("media_detail.js", "${data.release_date || ''}${"),
    ("media_detail.js", 'href="${data.trailer_url}"'),
    ("media_search.js", 'src="${posterUrl}"'),
    ("calendar.js", 'src="${ev.poster_url}"'),
    ("calendar.js", 'data-type="${ev.type}"'),
    ("utils.js", "src=\"${item.poster_url || ''}\""),
]


class TestEscaping(unittest.TestCase):
    def test_reported_sinks_are_escaped(self):
        leftovers = [f"{f}: {pat}" for f, pat in RAW_SINKS if pat in _read(f)]
        self.assertEqual(leftovers, [])

    def test_external_links_are_limited_to_http(self):
        self.assertIn("function safeHttpUrl", _read("utils.js"))
        for name in ("inventory.js", "media_detail.js"):
            self.assertIn("safeHttpUrl(", _read(name), name)


class TestLogLineParsing(unittest.TestCase):
    def _parse(self, text):
        with patch("os.path.exists", return_value=True), patch("builtins.open", mock_open(read_data=text)):
            return get_recent_log_file_lines(10)

    def test_prefix_that_is_not_a_timestamp_is_never_returned_as_one(self):
        row = self._parse("<img src=x onerror=alert(1)> - ERROR - boom\n")[0]
        self.assertNotIn("<img", row["created_at"])
        self.assertIn("<img", row["message"])

    def test_real_log_line_still_parses(self):
        row = self._parse("2026-01-02 03:04:05,678 - WARNING - [TAG] a - ERROR - b\n")[0]
        self.assertEqual((row["level"], row["event_tag"]), ("WARNING", "[TAG]"))
        self.assertEqual(row["message"], "[TAG] a - ERROR - b")
        self.assertTrue(row["created_at"].startswith("2026-01-02T03:04:05"))


if __name__ == "__main__":
    unittest.main()
