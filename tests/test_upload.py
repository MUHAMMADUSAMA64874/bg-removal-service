"""In-process upload tests. No model weights, network or HTTP server needed."""

import io
import os
import sys
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from PIL import Image


def png():
    buffer = io.BytesIO()
    Image.new("RGBA", (3, 2), (10, 11, 12, 64)).save(buffer, format="PNG")
    return buffer.getvalue()


class UploadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = Mock()
        with patch.dict(sys.modules, {"rembg": cls.engine}), patch.dict(
            os.environ, {"AUTH_TOKEN": "test-only"}
        ):
            import app
        cls.service = app
        cls.client = TestClient(app.app)
        cls.addClassCleanup(cls.client.close)

    def setUp(self):
        self.engine.remove.reset_mock(side_effect=True)
        self.engine.remove.side_effect = lambda image, session: image.convert("RGBA")

    def upload(self, content, mime="image/png", **kwargs):
        return self.client.post(
            "/remove-bg", files={"file": ("photo.png", content, mime)}, **kwargs
        )

    def test_header_auth_returns_transparent_png_and_timing(self):
        response = self.upload(png(), headers={"Authorization": "Bearer test-only"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertRegex(response.headers["processing-time"], r"^\d+\.\d{2}s$")
        with Image.open(io.BytesIO(response.content)) as result:
            self.assertEqual(result.format, "PNG")
            self.assertEqual(result.size, (3, 2))
            self.assertEqual(result.getpixel((0, 0)), (10, 11, 12, 64))
        call = self.engine.remove.call_args
        self.assertIsInstance(call.args[0], Image.Image)
        self.assertIs(call.kwargs["session"], self.engine.new_session.return_value)

    def test_supported_formats_are_returned_as_png(self):
        for fmt in ("JPEG", "PNG", "WEBP", "BMP", "TIFF"):
            with self.subTest(fmt=fmt), io.BytesIO() as source:
                Image.new("RGB", (3, 2), "red").save(source, format=fmt)
                response = self.upload(
                    source.getvalue(), f"image/{fmt.lower()}",
                    headers={"Authorization": "Bearer test-only"},
                )
                self.assertEqual(response.status_code, 200)
                with Image.open(io.BytesIO(response.content)) as output:
                    self.assertEqual(output.format, "PNG")

    def test_schema_matches_form_field_and_output(self):
        schema = self.client.get("/openapi.json").json()
        operation = schema["paths"]["/remove-bg"]["post"]
        form = operation["requestBody"]["content"]["multipart/form-data"]["schema"]
        key = form["$ref"].rsplit("/", 1)[1]
        self.assertIn("token", schema["components"]["schemas"][key]["properties"])
        self.assertIn("image/png", operation["responses"]["200"]["content"])

    def test_form_token_matches_documented_client(self):
        response = self.upload(png(), data={"token": "test-only"})
        self.assertEqual(response.status_code, 200)

    def test_invalid_header_is_not_overridden_by_form_data(self):
        response = self.upload(
            png(), headers={"Authorization": "Bearer wrong"}, data={"token": "test-only"}
        )
        self.assertEqual(response.status_code, 401)
        self.engine.remove.assert_not_called()

    def test_query_token_remains_supported(self):
        response = self.upload(png(), params={"token": "test-only"})
        self.assertEqual(response.status_code, 200)

    def test_missing_token(self):
        self.assertEqual(self.upload(png()).status_code, 401)
        self.engine.remove.assert_not_called()

    def test_invalid_uploads_never_reach_inference(self):
        cases = (
            (b"", "image/png", "Empty file"),
            (b"not an image", "image/png", "Invalid image"),
            (png()[:40], "image/png", "Invalid image"),
            (png(), "text/plain", "Unsupported file type"),
        )
        for data, mime, message in cases:
            with self.subTest(message=message, size=len(data)):
                response = self.upload(data, mime, headers={"Authorization": "test-only"})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"detail": message})
        self.engine.remove.assert_not_called()

    def test_size_limit_is_inclusive(self):
        data = png()
        with patch.object(self.service, "MAX_FILE_SIZE", len(data)):
            for content, expected in ((data, 200), (data + b"x", 413)):
                response = self.upload(content, headers={"Authorization": "test-only"})
                self.assertEqual(response.status_code, expected)
        self.engine.remove.assert_called_once()

    def test_engine_errors_are_distinct_from_invalid_input(self):
        self.engine.remove.side_effect = RuntimeError("model failure")
        with self.assertLogs("app", level="ERROR"):
            response = self.upload(png(), headers={"Authorization": "test-only"})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {"detail": "Processing failed"})
