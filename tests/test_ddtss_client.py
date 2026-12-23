import importlib.util
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ddtp_translate.ddtss_client import (
    DDTSSClient, DDTSSError, DDTSSNotFoundError, DDTSSValidationError,
)
from ddtp_translate.settings import save_settings


class DDTSSClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = patch("ddtp_translate.ddtss_client._XDG", Path(self.tmp.name))
        self.config.start()
        self.addCleanup(self.config.stop)
        self.client = DDTSSClient()

    def test_stats_from_current_headings_without_unbounded_search(self):
        body = ("<h2>Pending translation (0)</h2>"
                "<h2>Pending review (3820)</h2>"
                "<h2>Recently translated (20)</h2>" + "x" * 400_000)
        with patch.object(self.client, "_request", return_value=(200, body)):
            start = time.monotonic()
            self.assertEqual(self.client.get_stats(), {
                "pending_translation": 0, "pending_review": 3820, "sent": 20,
            })
            self.assertLess(time.monotonic() - start, 1)

    def test_review_page_reads_current_source_and_translation_fields(self):
        body = '''<form><h5>Short description</h5>
        <li>Untranslated: <span><tt>commandline package manager</tt></span></li>
        <input name="short" value="kommandoradsbaserad pakethanterare">
        <textarea name="long">Svensk text.</textarea>
        <pre id="ddtss-english-long" class="ddtss-english" hidden> English text.
 .
 More text.</pre>
        Note: the owner is: <b>yeager</b></form>'''
        with patch.object(self.client, "_request", return_value=(200, body)):
            page = self.client.get_review_page("apt")
        self.assertEqual(page["short_orig"], "commandline package manager")
        self.assertEqual(page["long_orig"], "English text.\n .\n More text.")
        self.assertEqual(page["short_trans"], "kommandoradsbaserad pakethanterare")
        self.assertEqual(page["long_trans"], "Svensk text.")
        self.assertEqual(page["owner"], "yeager")

    def test_review_page_rejects_error_page(self):
        with patch.object(self.client, "_request", return_value=(200, "<h1>DDTSS Error</h1>")):
            with self.assertRaises(DDTSSNotFoundError):
                self.client.get_review_page("apt")

    def test_accept_requires_current_queue_confirmation(self):
        self.client._alias = "malin"
        queue = {"pending_review": [{"package": "apt", "reviewed_by_you": False}]}
        with patch.object(self.client, "_request", return_value=(200, "<html>OK</html>")), \
             patch.object(self.client, "get_package_statuses", return_value=queue):
            with self.assertRaises(DDTSSError):
                self.client.submit_review("apt", action="accept")

    def test_accept_rejects_repeat_review(self):
        self.client._alias = "malin"
        queue = {"pending_review": [{"package": "apt", "reviewed_by_you": True}]}
        with patch.object(self.client, "get_package_statuses", return_value=queue):
            with self.assertRaises(DDTSSValidationError):
                self.client.submit_review("apt", action="accept")

    def test_accept_allows_new_revision_despite_old_log_entry(self):
        self.client._alias = "malin"
        before = {"pending_review": [{"package": "apt", "reviewed_by_you": False}]}
        after = {"pending_review": [{"package": "apt", "reviewed_by_you": True}]}
        with patch.object(self.client, "_request", return_value=(200, "reviewed by malin")), \
             patch.object(self.client, "get_package_statuses", side_effect=[before, after]):
            self.assertTrue(self.client.submit_review("apt", action="accept"))

    def test_accept_recognizes_count_increase_for_former_owner(self):
        self.client._alias = "yeager"
        before = {"pending_review": [{"package": "apt", "note": "needs review, had 1",
                                       "reviewed_by_you": False}]}
        after = {"pending_review": [{"package": "apt", "note": "reviewed, had 2",
                                      "reviewed_by_you": False}]}
        with patch.object(self.client, "_request", return_value=(200, "reviewed by yeager")), \
             patch.object(self.client, "get_package_statuses", side_effect=[before, after]):
            self.assertTrue(self.client.submit_review("apt", action="accept"))

    def test_submit_checks_saved_translation(self):
        self.client._alias = "yeager"
        requests = [(200, "Fetched"), (200, "<textarea name=\"long\"></textarea>"),
                    (200, "Submitted")]
        saved = {"short_trans": "korttext", "long_trans": " första raden\n andra raden\n .\n tredje raden"}
        with patch.object(self.client, "_request", side_effect=requests), \
             patch.object(self.client, "get_review_page", return_value=saved):
            self.assertTrue(self.client.submit_translation(
                "testpkg", "korttext", "första raden andra raden\n .\n tredje raden"))

    def test_submit_rejects_different_saved_translation(self):
        self.client._alias = "yeager"
        requests = [(200, "Fetched"), (200, "<textarea name=\"long\"></textarea>"),
                    (200, "Submitted")]
        saved = {"short_trans": "korttext", "long_trans": "fel text"}
        with patch.object(self.client, "_request", side_effect=requests), \
             patch.object(self.client, "get_review_page", return_value=saved):
            with self.assertRaises(DDTSSError):
                self.client.submit_translation("testpkg", "korttext", "rätt text")

    def test_settings_file_is_private_without_keyring(self):
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": self.tmp.name}):
            with patch("ddtp_translate.settings._get_keyring", return_value=None):
                save_settings({"ddtss_alias": "example", "ddtss_password": "test-secret"})
        path = Path(self.tmp.name) / "ddtp-translate" / "settings.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    @unittest.skipUnless(importlib.util.find_spec("gi"), "PyGObject is unavailable")
    def test_review_view_receives_source_and_translation(self):
        from ddtp_translate.main import MainWindow

        class View:
            def __init__(self):
                self.text = None

            def get_buffer(self):
                return self

            def set_text(self, text):
                self.text = text

        window = SimpleNamespace(_review_orig_view=View(), _review_trans_view=View())
        MainWindow._show_review_detail(window, {
            "short_orig": "English short", "long_orig": "English long",
            "short_trans": "Svensk korttext", "long_trans": "Svensk långtext",
        })
        self.assertEqual(window._review_orig_view.text, "English short\nEnglish long")
        self.assertEqual(window._review_trans_view.text, "Svensk korttext\nSvensk långtext")


if __name__ == "__main__":
    unittest.main()
