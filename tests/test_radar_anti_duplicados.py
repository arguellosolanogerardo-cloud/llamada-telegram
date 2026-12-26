import unittest
import threading
import time
import tempfile
import os
import json
from unittest.mock import patch
import radar_youtube
from radar_youtube import _RADAR_LOCK, _MEMORIA_LOCK, _VIDEOS_EN_PROCESO, _VIDEOS_VISTOS_MEMORIA, anunciar_video_manual, chequear_canales


class TestRadarAntiDuplicados(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.temp_db = os.path.join(self.temp_dir.name, "radar_vistos_test.json")
        with open(self.temp_db, "w", encoding="utf-8") as f:
            json.dump(["INITIAL_1", "INITIAL_2"], f)
        
        self.orig_db_path = radar_youtube.RADAR_DB_PATH
        radar_youtube.RADAR_DB_PATH = self.temp_db

        with _MEMORIA_LOCK:
            _VIDEOS_EN_PROCESO.clear()
            _VIDEOS_VISTOS_MEMORIA.clear()
            _VIDEOS_VISTOS_MEMORIA.add("INITIAL_1")
            _VIDEOS_VISTOS_MEMORIA.add("INITIAL_2")
        radar_youtube._CANALES_INICIALIZADOS.clear()
        radar_youtube._RADAR_INICIALIZADO = False

    def tearDown(self):
        radar_youtube.RADAR_DB_PATH = self.orig_db_path
        self.temp_dir.cleanup()
        with _MEMORIA_LOCK:
            _VIDEOS_EN_PROCESO.clear()
            _VIDEOS_VISTOS_MEMORIA.clear()
        radar_youtube._CANALES_INICIALIZADOS.clear()
        radar_youtube._RADAR_INICIALIZADO = False

    def test_radar_lock_evita_ejecucion_concurrente(self):
        """Si un hilo tiene adquirido el lock, otro hilo que intente chequear_canales retorna 0 de inmediato."""
        adquirido = _RADAR_LOCK.acquire(blocking=False)
        self.assertTrue(adquirido, "El lock debería poder adquirirse.")

        # Desde otro hilo o llamada concurrente, chequear_canales debe retornar 0
        resultado_concurrente = chequear_canales(lambda *args, **kwargs: 1, 12345)
        self.assertEqual(resultado_concurrente, 0, "No debe ejecutar chequeo si ya hay uno en curso.")

        _RADAR_LOCK.release()

    @patch("radar_youtube.sincronizar_github_vistos")
    @patch("radar_youtube.obtener_info_oembed", return_value={"title": "Video de Prueba AntiDuplicado", "author_name": "ALANISO 2012"})
    def test_en_proceso_evita_doble_envio_simultaneo(self, mock_oembed, mock_gh):
        """Verifica que dos llamadas simultáneas a anunciar_video_manual para el mismo video no envíen duplicado."""
        mensajes_enviados = []

        def mock_enviar_foto(chat, url, caption, reply_markup=None):
            time.sleep(0.15)  # Simular latencia de red en Telegram
            mensajes_enviados.append(caption)
            return 99999

        vid_test = f"TEST_VID_{int(time.time() * 1000)}"

        t1 = threading.Thread(target=anunciar_video_manual, args=(vid_test, None, 12345, mock_enviar_foto, False))
        t2 = threading.Thread(target=anunciar_video_manual, args=(vid_test, None, 12345, mock_enviar_foto, False))

        t1.start()
        t2.start()
        t1.join()
        t2.join()

        # Solo debe haberse enviado 1 mensaje a Telegram
        self.assertEqual(len(mensajes_enviados), 1, f"Se esperaba 1 solo mensaje enviado, pero se enviaron {len(mensajes_enviados)}")

        # El video debe haber quedado en _VIDEOS_VISTOS_MEMORIA y fuera de _VIDEOS_EN_PROCESO
        with _MEMORIA_LOCK:
            self.assertIn(vid_test, _VIDEOS_VISTOS_MEMORIA)
            self.assertNotIn(vid_test, _VIDEOS_EN_PROCESO)

    def test_precarga_audio_omitida_en_render_para_evitar_oom(self):
        """En Render (512 MB RAM), precargar_audio_segundo_plano no debe lanzar hilos de yt-dlp/ffmpeg."""
        with patch.dict(os.environ, {"RENDER": "true"}):
            with patch("threading.Thread") as mock_thread:
                radar_youtube.precargar_audio_segundo_plano("MohAUFtPS2U", "EMISION 4 HORAS")
                mock_thread.assert_not_called()

    def test_guardar_vistos_preserva_orden_y_videos_recientes_al_recortar(self):
        """guardar_vistos no debe descartar videos recién agregados al recortar a los últimos 150."""
        lista_larga = [f"OLD_{i:03d}" for i in range(180)] + ["MohAUFtPS2U"]
        radar_youtube.guardar_vistos(lista_larga)
        with open(self.temp_db, "r", encoding="utf-8") as f:
            guardados = json.load(f)
        self.assertEqual(len(guardados), 150)
        self.assertEqual(guardados[-1], "MohAUFtPS2U")
        self.assertNotIn("OLD_000", guardados)

    @patch("radar_youtube.sincronizar_github_vistos")
    @patch("radar_youtube.extraer_videos_canal")
    def test_semilla_silenciosa_reintenta_si_falla_arranque(self, mock_extraer, mock_gh):
        """Si un canal devuelve [] en el arranque, no se marca inicializado y el siguiente ciclo lo siembra en silencio."""
        mock_extraer.return_value = []
        enviados = []
        cant_1 = chequear_canales(lambda *a, **kw: (enviados.append(a), 1)[1], 12345, es_arranque=True)
        self.assertEqual(cant_1, 0)
        self.assertFalse(radar_youtube.esta_inicializado())

        mock_extraer.return_value = [
            {"video_id": "SEED_OK_1", "titulo": "Video Arranque", "published_text": "hace 5 minutos", "published_dt": None, "link": "https://youtu.be/SEED_OK_1"}
        ]
        cant_2 = chequear_canales(
            lambda *a, **kw: (enviados.append(a), 1)[1],
            12345,
            es_arranque=(not radar_youtube.esta_inicializado()),
        )
        self.assertEqual(cant_2, 0)
        self.assertEqual(len(enviados), 0)
        self.assertTrue(radar_youtube.esta_inicializado())
        with _MEMORIA_LOCK:
            self.assertIn("SEED_OK_1", _VIDEOS_VISTOS_MEMORIA)

    @patch("radar_youtube.sincronizar_github_vistos")
    @patch("radar_youtube.extraer_videos_canal")
    def test_sin_fecha_no_anuncia_a_ciegas(self, mock_extraer, mock_gh):
        """Un video sin published_dt y sin published_text nunca debe anunciarse a ciegas (idx < 2 eliminado)."""
        mock_extraer.return_value = [
            {"video_id": "NO_DATE_1", "titulo": "Sin Fecha", "published_text": "", "published_dt": None, "link": "https://youtu.be/NO_DATE_1"}
        ]
        enviados = []
        cant = chequear_canales(lambda *a, **kw: (enviados.append(a), 1)[1], 12345, es_arranque=False)
        self.assertEqual(cant, 0)
        self.assertEqual(len(enviados), 0)
        with _MEMORIA_LOCK:
            self.assertIn("NO_DATE_1", _VIDEOS_VISTOS_MEMORIA)

    def test_sincronizar_github_vistos_idempotente_sin_put(self):
        """Si todos los IDs locales ya existen en GitHub, no debe emitirse ningún PUT."""
        import base64
        from unittest.mock import MagicMock

        contenido_b64 = base64.b64encode(json.dumps(["ID_A", "ID_B"]).encode("utf-8")).decode("utf-8")
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({"sha": "abc123", "content": contenido_b64}).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = False

        with patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_dummy"}), \
             patch("urllib.request.urlopen", return_value=mock_resp) as mock_open:
            ok = radar_youtube.sincronizar_github_vistos(["ID_A", "ID_B"])
            self.assertTrue(ok)
            self.assertEqual(mock_open.call_count, 1)
            self.assertEqual(mock_open.call_args.args[0].get_method(), "GET")

    def test_radar_vistos_json_contiene_ids_recientes(self):
        """data/radar_vistos.json debe ser válido, tener <=150 elementos e incluir bDxej5uIhzI e I8VEuUw8RBA."""
        ruta_real = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "radar_vistos.json")
        with open(ruta_real, "r", encoding="utf-8") as f:
            datos = json.load(f)
        self.assertIsInstance(datos, list)
        self.assertLessEqual(len(datos), 150)
        self.assertIn("bDxej5uIhzI", datos)
        self.assertIn("I8VEuUw8RBA", datos)


if __name__ == "__main__":
    unittest.main()
