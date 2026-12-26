import unittest
import os
import sys
import json
import shutil
import tempfile
from unittest.mock import patch, MagicMock

class TestEncoladoRobustoYRender(unittest.TestCase):
    def test_tiene_soporte_nvenc(self):
        from astronomia_luna import tiene_soporte_nvenc
        res = tiene_soporte_nvenc()
        self.assertIsInstance(res, bool)

    def test_pre_render_centinela_function(self):
        from centinela_youtube import pre_renderizar_video_meditacion_hoy
        self.assertTrue(callable(pre_renderizar_video_meditacion_hoy))

    def test_caratula_generada_existe(self):
        ruta_mp4 = "data/meditaciones/caratula_meditacion_1082.mp4"
        if os.path.exists(ruta_mp4):
            self.assertGreater(os.path.getsize(ruta_mp4), 100000)

    def test_procesar_programacion_yttarea_adicional_mario(self):
        """Verifica que programar un audio adicional (Mario Carrillo) preserve Pista #1 y agregue Pista #2."""
        import bot_comandos
        temp_dir = tempfile.mkdtemp()
        dummy_mp3 = os.path.join(temp_dir, "dummy_audio.mp3")
        with open(dummy_mp3, "wb") as f:
            f.write(b"RIFF" + b"\x00" * 5000)

        with patch("bot_comandos.enviar_mensaje", return_value=12345) as mock_msg, \
             patch("bot_comandos.enviar_audio", return_value=(True, 67890, "file_id_test")) as mock_audio, \
             patch("bot_comandos.descargar_audio_youtube_robusto", return_value=(dummy_mp3, "YOUTUBE")):

            bot_comandos.procesar_programacion_yttarea("Ovq_Ok_8yc0", chat_destino=-1002963691819)

            ruta_cola = os.path.join("data", "meditaciones", "cola_hoy.json")
            self.assertTrue(os.path.exists(ruta_cola))
            with open(ruta_cola, "r", encoding="utf-8") as fc:
                data = json.load(fc)
            cola = data.get("cola", [])
            self.assertGreaterEqual(len(cola), 1)
            # El último elemento debe ser la pista de YouTube agregada
            ultimo = cola[-1]
            self.assertIn("Quien isisio la división en los grupos", ultimo.get("titulo", ""))
            self.assertTrue(ultimo.get("info", {}).get("es_adicional"))

        shutil.rmtree(temp_dir, ignore_errors=True)

    def test_procesar_programacion_yttarea_falla_descarga(self):
        """Verifica que si la descarga de YouTube falla sin offload ni file_id, se aclare que NO quedó programado y se ofrezca reintentar."""
        import bot_comandos
        mensajes_enviados = []
        kwargs_enviados = []
        def capture_msg(chat_id, texto, **kwargs):
            mensajes_enviados.append(texto)
            kwargs_enviados.append(kwargs)
            return 99999

        with patch("bot_comandos.enviar_mensaje", side_effect=capture_msg), \
             patch("bot_comandos.descargar_audio_youtube_robusto", return_value=(None, "")), \
             patch("bot_comandos._obtener_file_id_youtube_registrado", return_value=None), \
             patch("bot_comandos.GITHUB_TOKEN", ""), \
             patch.dict(os.environ, {"GITHUB_TOKEN": "", "GH_TOKEN": ""}, clear=False):

            bot_comandos.procesar_programacion_yttarea("INVALID_VIDEO_123", chat_destino=-1002963691819)

            hay_aviso_error = any("No se pudo descargar el audio" in m for m in mensajes_enviados)
            hay_aclaracion_no = any("NO quedó programado" in m for m in mensajes_enviados)
            hay_btn_reintentar = any(
                "yttarea_INVALID_VIDEO_123" in json.dumps(kw.get("reply_markup") or {})
                for kw in kwargs_enviados
            )
            self.assertTrue(hay_aviso_error)
            self.assertTrue(hay_aclaracion_no)
            self.assertTrue(hay_btn_reintentar)

    def test_procesar_programacion_yttarea_reutiliza_file_id(self):
        """Verifica que si falla la descarga directa pero existe file_id en Telegram, lo reutilice para programar."""
        import bot_comandos
        vid_test = "FILEID_TEST1"
        ruta_cola = os.path.join("data", "meditaciones", "cola_hoy.json")
        backup_cola = None
        if os.path.exists(ruta_cola):
            with open(ruta_cola, "r", encoding="utf-8") as f:
                backup_cola = f.read()
        try:
            with patch("bot_comandos.enviar_mensaje", return_value=11111), \
                 patch("bot_comandos.enviar_audio", return_value=(True, 22222, "fid_tg_respaldo")) as mock_aud, \
                 patch("bot_comandos.descargar_audio_youtube_robusto", return_value=(None, "")), \
                 patch("bot_comandos._obtener_file_id_youtube_registrado", return_value="fid_tg_respaldo"), \
                 patch("bot_comandos.guardar_audio_registrado"), \
                 patch("radar_youtube.obtener_info_oembed", return_value={"title": "Video Respaldo TG", "author_name": "Maestro Mario Carrillo", "author_url": "https://www.youtube.com/@mariocarrillo"}):
                bot_comandos.procesar_programacion_yttarea(vid_test, chat_destino=-1002963691819)
                self.assertTrue(mock_aud.called)
                self.assertEqual(mock_aud.call_args.args[1], "fid_tg_respaldo")
                with open(ruta_cola, "r", encoding="utf-8") as fc:
                    data = json.load(fc)
                self.assertTrue(any((c.get("info") or {}).get("video_id") == vid_test for c in data.get("cola", [])))
        finally:
            if backup_cola is not None:
                with open(ruta_cola, "w", encoding="utf-8") as f:
                    f.write(backup_cola)
            elif os.path.exists(ruta_cola):
                os.remove(ruta_cola)

    def test_procesar_programacion_yttarea_offload_gh(self):
        """Verifica que si falla la descarga y hay GITHUB_TOKEN, dispare el workflow auxiliar y avise que aún no está en cola."""
        import bot_comandos
        mensajes = []
        with patch("bot_comandos.enviar_mensaje", side_effect=lambda cid, txt, **kw: (mensajes.append(txt), 33333)[1]), \
             patch("bot_comandos.descargar_audio_youtube_robusto", return_value=(None, "")), \
             patch("bot_comandos._obtener_file_id_youtube_registrado", return_value=None), \
             patch("bot_comandos.GITHUB_TOKEN", "ghp_fake_token"), \
             patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_fake_token", "GITHUB_ACTIONS": ""}, clear=False), \
             patch("bot_comandos._disparar_workflow_descarga_youtube", return_value=True) as mock_disp, \
             patch("bot_comandos._descargar_desde_media_cache", return_value=None):
            bot_comandos.procesar_programacion_yttarea("CLOUD_OFF_1", chat_destino=-1002963691819)
            mock_disp.assert_called_once()
            self.assertTrue(mock_disp.call_args.kwargs.get("programar"))
            self.assertTrue(any("Aún NO está en la cola" in m for m in mensajes))

    def test_centinela_sincroniza_media_cache_en_ventana_protegida(self):
        """Verifica que centinela_youtube sincronice media-cache aun durante la ventana protegida (7:15-8:15 PM)."""
        import argparse
        import centinela_youtube
        temp_dir = tempfile.mkdtemp()
        fake_mp3 = os.path.join(temp_dir, "yt_clean_TESTWIN1234.mp3")
        with open(fake_mp3, "wb") as f:
            f.write(b"ID3" + b"\x00" * 5000)
        args = argparse.Namespace(video="TESTWIN1234", no_push=False, max_cache=5)
        try:
            mock_proc = MagicMock(returncode=0, stdout="", stderr="")
            with patch("centinela_youtube.en_ventana_protegida_llamada", return_value=True), \
                 patch("centinela_youtube.hay_commits_pendientes_push", return_value=False), \
                 patch("centinela_youtube.rotar_audios_limpios", return_value=[]), \
                 patch("centinela_youtube.guardar_audios_registrados"), \
                 patch("centinela_youtube.subprocess.run", return_value=mock_proc), \
                 patch("bot_comandos.descargar_audio_youtube_robusto", return_value=(fake_mp3, "YOUTUBE")), \
                 patch("media_cache_sync.sincronizar_media_cache", return_value={"ok": True, "pushed": True, "count": 1}) as mock_sync:
                centinela_youtube.ejecutar_ciclo(args)
                mock_sync.assert_called_once()
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_radar_precarga_en_render_delega_a_workflow(self):
        """Verifica que radar_youtube.precargar_audio_segundo_plano en Render delegue la precarga al workflow auxiliar."""
        import threading
        import radar_youtube
        mock_disp = MagicMock(return_value=True)
        done = threading.Event()
        def _side_effect(*args, **kwargs):
            mock_disp(*args, **kwargs)
            done.set()
            return True
        with patch("radar_youtube._es_entorno_render", return_value=True), \
             patch("bot_comandos._disparar_workflow_descarga_youtube", side_effect=_side_effect):
            radar_youtube.precargar_audio_segundo_plano("VID_RADAR_1", "Titulo test")
            self.assertTrue(done.wait(timeout=3.0))
            mock_disp.assert_called_once_with("VID_RADAR_1", programar=False)

if __name__ == "__main__":
    unittest.main()
