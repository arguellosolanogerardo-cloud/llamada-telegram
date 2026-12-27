import ast
import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import uuid
from unittest import mock

from captura_viral import (
    MAX_TELEGRAM_BOT_BYTES,
    construir_markup_compartir,
    recortar_caption_telegram,
)


def _cargar_enviar_media_con_bot(bot_token="123456:SECRET_TEST_TOKEN", chat_id="-100123"):
    ruta = os.path.join(os.path.dirname(os.path.dirname(__file__)), "llamada.py")
    with open(ruta, "r", encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src, filename=ruta)
    fn_node = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_enviar_media_con_bot"
    )
    mod = ast.Module(body=[fn_node], type_ignores=[])
    ast.fix_missing_locations(mod)
    ns = {
        "os": os,
        "json": json,
        "time": time,
        "uuid": uuid,
        "urllib": urllib,
        "BOT_TOKEN": bot_token,
        "CHAT_ID": chat_id,
    }
    exec(compile(mod, ruta, "exec"), ns)
    return ns["_enviar_media_con_bot"], src


class _FakeResp:
    def __init__(self, payload: dict, status: int = 200):
        self.status = status
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _http_err(code: int, payload: dict, url: str = "https://api.telegram.org/botTEST/sendVideo"):
    body = io.BytesIO(json.dumps(payload).encode("utf-8"))
    return urllib.error.HTTPError(url, code, f"HTTP {code}", {}, body)


class TestCapturaEntregaRobusta(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fn, src = _cargar_enviar_media_con_bot()
        cls.enviar_media = staticmethod(fn)
        cls.llamada_src = src

    def test_construir_markup_compartir_titulo_largo_emojis(self):
        titulo_largo = "✨🕊️ Meditación muy extensa con acentos áéíóú ñ y explicación profunda " * 6
        markup = construir_markup_compartir(titulo_largo, "17:00 → 18:53")
        row = markup["inline_keyboard"][0]
        self.assertEqual(len(row), 2)
        for btn in row:
            self.assertLess(len(btn["url"]), 350, f"URL demasiado larga: {len(btn['url'])} bytes")
            self.assertNotIn("\n", btn["url"])
            self.assertNotIn("\r", btn["url"])

    def test_recortar_caption_telegram_limita_longitud(self):
        largo = ("✨ Mensaje especial muy largo " * 60).strip()
        recortado = recortar_caption_telegram(largo, 1000)
        self.assertLessEqual(len(recortado), 1000)
        self.assertTrue(recortado.endswith("…"))
        self.assertEqual(recortar_caption_telegram("Hola", 1000), "Hola")

    def test_enviar_media_reintenta_sin_reply_markup_tras_400(self):
        calls = []

        def fake_urlopen(req, timeout=0):
            calls.append(req.data)
            if len(calls) == 1:
                raise _http_err(400, {"ok": False, "description": "Bad Request: BUTTON_URL_INVALID"})
            return _FakeResp({"ok": True, "result": {"message_id": 777}})

        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tf:
            tf.write(b"fake-mp4-data" * 100)
            tmp_path = tf.name
        try:
            err_out = {}
            with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), mock.patch("time.sleep"):
                mid = self.enviar_media(
                    "sendVideo",
                    "video",
                    tmp_path,
                    "video/mp4",
                    caption="Prueba",
                    reply_markup={"inline_keyboard": [[{"text": "x", "url": "https://example.com"}]]},
                    error_out=err_out,
                )
            self.assertEqual(mid, 777)
            self.assertEqual(len(calls), 2)
            self.assertIn(b'name="reply_markup"', calls[0])
            self.assertNotIn(b'name="reply_markup"', calls[1])
        finally:
            os.remove(tmp_path)

    def test_enviar_media_reintenta_en_429_con_retry_after(self):
        sleeps = []
        calls = [0]

        def fake_urlopen(req, timeout=0):
            calls[0] += 1
            if calls[0] == 1:
                raise _http_err(429, {"ok": False, "description": "Too Many Requests: retry after 1", "parameters": {"retry_after": 1}})
            return _FakeResp({"ok": True, "result": {"message_id": 888}})

        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tf:
            tf.write(b"fake-mp3-data" * 50)
            tmp_path = tf.name
        try:
            with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), mock.patch("time.sleep", side_effect=sleeps.append):
                mid = self.enviar_media("sendAudio", "audio", tmp_path, "audio/mpeg")
            self.assertEqual(mid, 888)
            self.assertEqual(calls[0], 2)
            self.assertEqual(sleeps, [2.0])
        finally:
            os.remove(tmp_path)

    def test_enviar_media_respeta_retry_after_30_sin_truncar_a_20(self):
        sleeps = []
        calls = [0]

        def fake_urlopen(req, timeout=0):
            calls[0] += 1
            if calls[0] == 1:
                raise _http_err(429, {"ok": False, "description": "Too Many Requests: retry after 30", "parameters": {"retry_after": 30}})
            return _FakeResp({"ok": True, "result": {"message_id": 889}})

        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tf:
            tf.write(b"fake-mp4-data" * 50)
            tmp_path = tf.name
        try:
            with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), mock.patch("time.sleep", side_effect=sleeps.append):
                mid = self.enviar_media("sendVideo", "video", tmp_path, "video/mp4")
            self.assertEqual(mid, 889)
            self.assertEqual(calls[0], 2)
            self.assertEqual(sleeps, [31.0])
        finally:
            os.remove(tmp_path)

    def test_enviar_media_reintenta_en_error_de_red(self):
        calls = [0]

        def fake_urlopen(req, timeout=0):
            calls[0] += 1
            if calls[0] == 1:
                raise urllib.error.URLError("temporary reset")
            return _FakeResp({"ok": True, "result": {"message_id": 999}})

        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf:
            tf.write(b"fake-jpg" * 40)
            tmp_path = tf.name
        try:
            with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), mock.patch("time.sleep"):
                mid = self.enviar_media("sendPhoto", "photo", tmp_path, "image/jpeg")
            self.assertEqual(mid, 999)
            self.assertEqual(calls[0], 2)
        finally:
            os.remove(tmp_path)

    def test_enviar_media_registra_error_403_sin_filtrar_token(self):
        def fake_urlopen(req, timeout=0):
            raise _http_err(
                403,
                {"ok": False, "description": "Forbidden: bot123456:SECRET_TEST_TOKEN was kicked"},
            )

        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tf:
            tf.write(b"fake-mp4" * 40)
            tmp_path = tf.name
        try:
            err_out = {}
            with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen) as m_open:
                mid = self.enviar_media("sendVideo", "video", tmp_path, "video/mp4", error_out=err_out)
            self.assertIsNone(mid)
            self.assertEqual(m_open.call_count, 1, "403 no debe reintentarse")
            self.assertEqual(err_out.get("code"), 403)
            self.assertNotIn("SECRET_TEST_TOKEN", err_out.get("description", ""))
            self.assertIn("[REDACTED]", err_out.get("description", ""))
        finally:
            os.remove(tmp_path)

    def test_llamada_fallbacks_estructurales_video_foto_y_audio_documento(self):
        self.assertIn("construir_markup_compartir(titulo_j, rango_str)", self.llamada_src)
        self.assertIn("recortar_caption_telegram(", self.llamada_src)
        self.assertIn("enviar_documento_con_bot(", self.llamada_src)
        self.assertIn("chat_entrega = str(chat_dst or CHAT_ID)", self.llamada_src)
        self.assertNotIn("elif img_gen:\n                        vid_msg_id = enviar_foto_con_bot", self.llamada_src)
        self.assertEqual(MAX_TELEGRAM_BOT_BYTES, 48 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
