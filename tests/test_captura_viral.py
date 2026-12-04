import hashlib
import hmac
import json
import os
import subprocess
import tempfile
import time
import unittest
import urllib.parse

from captura_viral import (
    RingBufferAudioVivo,
    calcular_ventana_retroactiva,
    formatear_mm_ss,
    generar_captura_momento,
    obtener_ffmpeg_bin,
    recortar_clip_retroactivo,
    validar_init_data_telegram,
)


def _generar_init_data(user_dict: dict, bot_token: str, auth_date: int | None = None) -> str:
    ts = auth_date if auth_date is not None else int(time.time())
    datos = {
        "auth_date": str(ts),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(user_dict, separators=(",", ":")),
    }
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(datos.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    datos["hash"] = sig
    return urllib.parse.urlencode(datos)


class TestCapturaViral(unittest.TestCase):
    def test_ventana_retroactiva_normal_y_borde(self):
        self.assertEqual(calcular_ventana_retroactiva(150.0, 120.0, 600.0), (30.0, 150.0))
        # Si estamos a los 25s del inicio y pedimos -120s, debe clamped a 0.0
        self.assertEqual(calcular_ventana_retroactiva(25.0, 120.0, 600.0), (0.0, 25.0))
        # Si t_fin supera duracion_total, se ajusta a duracion_total
        self.assertEqual(calcular_ventana_retroactiva(700.0, 60.0, 600.0), (540.0, 600.0))

    def test_formatear_mm_ss(self):
        self.assertEqual(formatear_mm_ss(0), "00:00")
        self.assertEqual(formatear_mm_ss(125), "02:05")
        self.assertEqual(formatear_mm_ss(3661), "01:01:01")

    def test_validar_init_data_hmac(self):
        token = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
        user = {"id": 987654, "first_name": "Gerardo"}
        init_ok = _generar_init_data(user, token)
        res = validar_init_data_telegram(init_ok, token)
        self.assertIsNotNone(res)
        self.assertEqual(res["user"]["id"], 987654)

        # Manipulado -> None
        init_bad = init_ok.replace("Gerardo", "Hacker")
        self.assertIsNone(validar_init_data_telegram(init_bad, token))

        # Expirado -> None
        init_old = _generar_init_data(user, token, auth_date=int(time.time()) - 200000)
        self.assertIsNone(validar_init_data_telegram(init_old, token, max_age_sec=86400))

    def test_ring_buffer_audio_vivo(self):
        # 10s max, 1000 Hz, 1 canal -> 2000 bytes/s -> max 20000 bytes
        rb = RingBufferAudioVivo(max_seconds=10.0, sample_rate=1000, channels=1)
        # Escribimos 15 segundos (30,000 bytes)
        rb.append(b"\x01\x00" * 15000)
        self.assertAlmostEqual(rb.duration_seconds(), 10.0, places=2)

        with tempfile.TemporaryDirectory() as tmpdir:
            wav_path = os.path.join(tmpdir, "vivo.wav")
            dur = rb.export_wav(wav_path, last_seconds=4.0)
            self.assertAlmostEqual(dur, 4.0, places=2)
            self.assertTrue(os.path.exists(wav_path))
            self.assertGreater(os.path.getsize(wav_path), 8000)

    def test_generar_captura_y_recortar_clip_ffmpeg(self):
        fbin = obtener_ffmpeg_bin()
        if not fbin:
            self.skipTest("ffmpeg no disponible en el entorno")

        with tempfile.TemporaryDirectory() as tmpdir:
            audio_test = os.path.join(tmpdir, "tono.wav")
            subprocess.run(
                [fbin, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=6", audio_test],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
            )

            captura_jpg = os.path.join(tmpdir, "captura.jpg")
            res_img = generar_captura_momento(
                ruta_salida=captura_jpg,
                titulo="Meditación de Prueba",
                maestro="Maestro Test",
                t_inicio=1.0,
                t_fin=5.0,
                capturado_por="Tester",
            )
            self.assertEqual(res_img, captura_jpg)
            self.assertTrue(os.path.exists(captura_jpg))
            self.assertGreater(os.path.getsize(captura_jpg), 5000)

            clip_mp4 = os.path.join(tmpdir, "clip.mp4")
            res_clip = recortar_clip_retroactivo(
                ruta_audio=audio_test,
                t_inicio=1.0,
                t_fin=5.0,
                ruta_salida=clip_mp4,
                ruta_imagen_fallback=captura_jpg,
            )
            self.assertEqual(res_clip, clip_mp4)
            self.assertTrue(os.path.exists(clip_mp4))
            self.assertGreater(os.path.getsize(clip_mp4), 10000)


if __name__ == "__main__":
    unittest.main()
