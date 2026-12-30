"""OCR uses the configured languages that are installed on the server."""

from unittest import mock

from django.test import SimpleTestCase, override_settings

from loans.services import document_auth


class OcrLanguageTests(SimpleTestCase):
    def _lang(self, installed):
        with mock.patch.object(document_auth, '_installed_ocr_langs', return_value=set(installed)):
            return document_auth._ocr_lang()

    @override_settings(DOCUMENT_OCR_LANG='eng+amh+tir')
    def test_all_installed(self):
        self.assertEqual(self._lang({'eng', 'amh', 'tir', 'osd'}), 'eng+amh+tir')

    @override_settings(DOCUMENT_OCR_LANG='eng+amh+tir')
    def test_missing_pack_skipped(self):
        self.assertEqual(self._lang({'eng', 'amh'}), 'eng+amh')

    @override_settings(DOCUMENT_OCR_LANG='tir')
    def test_nothing_usable_falls_back_to_english(self):
        self.assertEqual(self._lang({'eng'}), 'eng')

    @override_settings(DOCUMENT_OCR_LANG='eng+amh+tir')
    def test_unknown_install_passes_setting_through(self):
        self.assertEqual(self._lang(set()), 'eng+amh+tir')
