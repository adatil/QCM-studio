#!/usr/bin/env python3
"""Tests unitaires de l'intégration Albert API (DINUM / État français)."""

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

import numpy as np

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core import ai_service, albert_client, config  # noqa: E402
from core.short_answer_grader import (  # noqa: E402
    _parse_ai_json_array,
    grade_question_with_ai,
    resolve_ai_model,
)


class _FakeHttpResponse:
    def __init__(self, payload_dict):
        self._raw = json.dumps(payload_dict).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestAlbertConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dotenv_path = os.path.join(self.tmp.name, ".env")
        self.cfg_path = os.path.join(self.tmp.name, "missing_config.json")

    def tearDown(self):
        self.tmp.cleanup()
        config.reload_config()

    def test_dotenv_key_and_base_url(self):
        with open(self.dotenv_path, "w", encoding="utf-8") as f:
            f.write('# commentaire\nALBERT_API_KEY="sk-test-secret-123"\nALBERT_BASE_URL=https://albert.example/v1/\n')

        env_patch = {
            "AMC_DOTENV": self.dotenv_path,
            "AMC_CONFIG": self.cfg_path,
            "ALBERT_API_KEY": "",
            "ALBERT_BASE_URL": "",
        }
        with patch.dict(os.environ, env_patch, clear=False):
            os.environ.pop("ALBERT_API_KEY", None)
            os.environ.pop("ALBERT_BASE_URL", None)
            config.reload_config()
            self.assertEqual(config.albert_api_key(), "sk-test-secret-123")
            self.assertEqual(config.albert_base_url(), "https://albert.example/v1")
            self.assertEqual(config.albert_vision_model(), "openweight-medium")
            self.assertEqual(config.albert_ocr_model(), "openweight-ocr")
            self.assertEqual(config.albert_generation_model(), "openweight-large")
            self.assertEqual(config.albert_code_model(), "openweight-code")

    def test_os_environ_overrides_dotenv(self):
        with open(self.dotenv_path, "w", encoding="utf-8") as f:
            f.write("ALBERT_API_KEY=from-file\n")
        with patch.dict(os.environ, {"AMC_DOTENV": self.dotenv_path, "ALBERT_API_KEY": "from-env"}, clear=False):
            self.assertEqual(config.albert_api_key(), "from-env")


class TestAlbertClient(unittest.TestCase):
    def test_missing_api_key_raises(self):
        with self.assertRaises(albert_client.AlbertApiError) as ctx:
            albert_client.chat_completion("Bonjour", api_key="")
        self.assertIn("ALBERT_API_KEY", str(ctx.exception))

    def test_text_completion_payload_and_strip_fences(self):
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["auth"] = req.get_header("Authorization")
            captured["body"] = json.loads(req.data.decode("utf-8"))
            captured["timeout"] = timeout
            return _FakeHttpResponse(
                {"choices": [{"message": {"content": "```latex\n\\element{test}{ok}\n```"}}]}
            )

        with patch("core.albert_client.urllib.request.urlopen", side_effect=fake_urlopen):
            text, label = albert_client.chat_completion(
                "Génère une question",
                model="openweight-large",
                strip_fences=True,
                base_url="https://albert.api.etalab.gouv.fr/v1",
                api_key="sk-secret-xyz",
                timeout=45,
            )

        self.assertEqual(captured["url"], "https://albert.api.etalab.gouv.fr/v1/chat/completions")
        self.assertEqual(captured["auth"], "Bearer sk-secret-xyz")
        self.assertEqual(captured["body"]["model"], "openweight-large")
        self.assertEqual(captured["body"]["messages"][0]["content"], "Génère une question")
        self.assertEqual(text, "\\element{test}{ok}")
        self.assertEqual(label, "Albert API (openweight-large)")

    def test_vision_completion_sends_base64_image(self):
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeHttpResponse({"choices": [{"message": {"content": "3/4"}}]})

        with tempfile.TemporaryDirectory() as tmp:
            img_path = os.path.join(tmp, "crop.png")
            with open(img_path, "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\nfake")

            with patch("core.albert_client.urllib.request.urlopen", side_effect=fake_urlopen):
                text, _ = albert_client.chat_completion(
                    "Lis l'expression",
                    model="openweight-medium",
                    image_paths=[img_path],
                    api_key="sk-secret-xyz",
                )

        content = captured["body"]["messages"][0]["content"]
        self.assertIsInstance(content, list)
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(content[1]["type"], "image_url")
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertEqual(text, "3/4")

    def test_http_401_never_leaks_api_key(self):
        secret = "sk-super-secret-do-not-leak"
        err = urllib.error.HTTPError(
            "https://albert.api.etalab.gouv.fr/v1/chat/completions",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b'{"detail":"Invalid token"}'),
        )
        with patch("core.albert_client.urllib.request.urlopen", side_effect=err):
            with self.assertRaises(albert_client.AlbertApiError) as ctx:
                albert_client.chat_completion("ping", api_key=secret)
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertNotIn(secret, str(ctx.exception))

    def test_http_429_retries_then_succeeds(self):
        err429 = urllib.error.HTTPError(
            "https://albert.api.etalab.gouv.fr/v1/chat/completions",
            429,
            "Too Many Requests",
            {"Retry-After": "1"},
            io.BytesIO(b'{"detail":"Request limit per minute exceeded."}'),
        )
        ok_resp = _FakeHttpResponse({"choices": [{"message": {"content": "ok"}}]})
        with patch("core.albert_client.urllib.request.urlopen", side_effect=[err429, ok_resp]) as mock_open:
            with patch("core.albert_client.time.sleep") as mock_sleep:
                text, _ = albert_client.chat_completion("ping", api_key="sk-test")
        self.assertEqual(text, "ok")
        self.assertEqual(mock_open.call_count, 2)
        mock_sleep.assert_called_once()


class TestAlbertServicesIntegration(unittest.TestCase):
    def test_ai_service_routes_albert_generation(self):
        statuses = []
        with patch("core.ai_service.albert_client.chat_completion", return_value=("\\element{t}{q}", "Albert API (openweight-code)")) as mock_call:
            out, label = ai_service.run_unified_ai_generation(
                "Prompt test",
                engine="albert",
                agy_model="openweight-code",
                timeout_seconds=60,
                on_status_callback=statuses.append,
            )
        self.assertEqual(out, "\\element{t}{q}")
        self.assertEqual(label, "Albert API (openweight-code)")
        self.assertTrue(any("Albert API" in s for s in statuses))
        mock_call.assert_called_once()
        self.assertEqual(mock_call.call_args.kwargs["model"], "openweight-code")
        self.assertTrue(mock_call.call_args.kwargs["strip_fences"])

    def test_resolve_ai_model_for_albert(self):
        self.assertEqual(resolve_ai_model("albert"), config.albert_vision_model())
        self.assertEqual(resolve_ai_model("albert", "openweight-ocr"), "openweight-ocr")

    def test_parse_ai_json_array_repairs_unescaped_latex_backslashes(self):
        # Mélange volontaire : \\{ déjà échappé, \} non échappé, \sqrt et \underline
        raw = (
            r'[{"cell": "C01", "latex": "\\{-3; 3\}", "verdict": "CORRECT", '
            r'"confidence": 1.0, "reason": "OK \sqrt{9} et \underline{3} \u00e9"}]'
        )
        parsed = _parse_ai_json_array(raw)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["latex"], r"\{-3; 3\}")
        self.assertIn(r"\underline{3}", parsed[0]["reason"])
        self.assertIn("é", parsed[0]["reason"])

    def test_grade_question_albert_vision_contact_sheet(self):
        crop = np.full((60, 140, 3), 255, dtype=np.uint8)
        q_meta = {"expected_latex": r"\frac{3}{4}", "constraints": {}}
        fake_json = json.dumps(
            [{"cell": "C01", "latex": "3/4", "verdict": "CORRECT", "confidence": 96, "reason": "OK"}]
        )
        with patch("core.short_answer_grader._run_albert_vision", return_value=(fake_json, "Albert API (openweight-medium)")) as mock_vis:
            res = grade_question_with_ai(
                "q1",
                q_meta,
                [(1, crop)],
                engine="albert",
                agy_model="openweight-medium",
            )
        mock_vis.assert_called_once()
        self.assertIn(1, res)
        self.assertTrue(res[1]["is_correct"])
        self.assertEqual(res[1]["status"], "AUTO_CORRECT")

        # Vérifie aussi que confidence en [0, 1] (ex. 0.96 renvoyé par Gemma 4) est normalisée en [0, 100]
        fake_json_unit = json.dumps(
            [{"cell": "C01", "latex": "3/4", "verdict": "CORRECT", "confidence": 0.96, "reason": "OK"}]
        )
        with patch("core.short_answer_grader._run_albert_vision", return_value=(fake_json_unit, "Albert API (openweight-medium)")):
            res_unit = grade_question_with_ai(
                "q1",
                q_meta,
                [(1, crop)],
                engine="albert",
                agy_model="openweight-medium",
            )
        self.assertEqual(res_unit[1]["status"], "AUTO_CORRECT")
        self.assertAlmostEqual(res_unit[1]["confidence"], 96.0)

    def test_grade_question_albert_ocr_crops_zero_faux_zero(self):
        crop1 = np.full((60, 140, 3), 255, dtype=np.uint8)
        crop2 = np.full((60, 140, 3), 255, dtype=np.uint8)
        q_meta = {"expected_latex": "10", "constraints": {}}

        with patch(
            "core.short_answer_grader._run_albert_vision",
            side_effect=[("```latex\n10\n```", "Albert API (openweight-ocr)"), ("12", "Albert API (openweight-ocr)")],
        ) as mock_vis:
            res = grade_question_with_ai(
                "q1",
                q_meta,
                [(1, crop1), (2, crop2)],
                engine="albert",
                agy_model="openweight-ocr",
            )
        self.assertEqual(mock_vis.call_count, 2)
        self.assertEqual(res[1]["status"], "AUTO_CORRECT")
        self.assertTrue(res[1]["is_correct"])
        # Politique "Zéro faux zéro" : un désaccord OCR passe en DOUBT pour vérification visuelle
        self.assertEqual(res[2]["status"], "DOUBT")
        self.assertFalse(res[2]["is_correct"])
        self.assertIn("Albert OCR", res[2]["reason"])


if __name__ == "__main__":
    unittest.main()
