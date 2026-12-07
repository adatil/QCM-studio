"""Tests unitaires pour core/elea_client.py."""

import unittest

from core.elea_client import parse_elea_url


class TestEleaClient(unittest.TestCase):
    def test_parse_course_url(self):
        res = parse_elea_url("https://elea.example.fr/course/view.php?id=42&section=3")
        self.assertEqual(res["kind"], "course")
        self.assertEqual(res["id"], "42")
        self.assertEqual(res["section"], "3")
        self.assertEqual(res["base_url"], "https://elea.example.fr")
        self.assertEqual(res["host"], "elea.example.fr")

    def test_parse_course_url_with_section_fragment(self):
        res = parse_elea_url("https://elea.example.fr/course/view.php?id=42#section-5")
        self.assertEqual(res["kind"], "course")
        self.assertEqual(res["id"], "42")
        self.assertEqual(res["section"], "5")

    def test_parse_section_php_url(self):
        res = parse_elea_url("https://elea.example.fr/course/section.php?id=24392")
        self.assertEqual(res["kind"], "section")
        self.assertEqual(res["id"], "24392")
        self.assertEqual(res["base_url"], "https://elea.example.fr")

    def test_parse_assign_url(self):
        res = parse_elea_url("https://elea.example.fr/mod/assign/view.php?id=9876")
        self.assertEqual(res["kind"], "assign")
        self.assertEqual(res["id"], "9876")
        self.assertEqual(res["base_url"], "https://elea.example.fr")

    def test_parse_invalid_url_raises(self):
        with self.assertRaises(ValueError):
            parse_elea_url("")
        with self.assertRaises(ValueError):
            parse_elea_url("https://elea.example.fr/my/")


if __name__ == "__main__":
    unittest.main()
