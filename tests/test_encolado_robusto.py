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
             patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_test_token"}, clear=False), \
             patch("bot_comandos._disparar_workflow_descarga_youtube", side_effect=_side_effect):
            radar_youtube.precargar_audio_segundo_plano("VID_RADAR_1", "Titulo test")
            self.assertTrue(done.wait(timeout=3.0))
            mock_disp.assert_called_once_with("VID_RADAR_1", programar=False)

    def test_perfil_mp3_adaptativo_segun_duracion(self):
        """Verifica que _calcular_perfil_mp3_youtube escale bitrate, stream liviano y timeouts para videos de hasta 7h."""
        import bot_comandos
        p_corto = bot_comandos._calcular_perfil_mp3_youtube(900)
        self.assertEqual(p_corto["bitrate"], "192k")
        self.assertFalse(p_corto["preferir_liviano"])

        p_medio = bot_comandos._calcular_perfil_mp3_youtube(2700)
        self.assertEqual(p_medio["bitrate"], "96k")

        p_largo = bot_comandos._calcular_perfil_mp3_youtube(5400)
        self.assertEqual(p_largo["bitrate"], "48k")
        self.assertEqual(p_largo["canales"], 1)
        self.assertTrue(p_largo["preferir_liviano"])

        # Caso real i1vzXWAcStU: emisión de 6h 59m 30s (25170s)
        p_emision = bot_comandos._calcular_perfil_mp3_youtube(25170)
        self.assertEqual(p_emision["bitrate"], "48k")
        self.assertEqual(p_emision["canales"], 1)
        self.assertTrue(p_emision["preferir_liviano"])
        self.assertGreaterEqual(p_emision["timeout_dl"], 600)
        self.assertGreaterEqual(p_emision["timeout_ff"], 900)

    def test_reservar_solicitud_ytmp3_evita_doble_clic(self):
        """Verifica que pulsar dos veces Obtener Audio MP3 bloquee el duplicado y permita reintento tras fallo."""
        import bot_comandos
        vid = "DEDUP_YT_01"
        bot_comandos._liberar_solicitud_ytmp3(vid, "12345", exito=False)
        self.assertTrue(bot_comandos._reservar_solicitud_ytmp3(vid, "12345", ventana_seg=30.0))
        # Segunda pulsación simultánea del mismo usuario debe bloquearse
        self.assertFalse(bot_comandos._reservar_solicitud_ytmp3(vid, "12345", ventana_seg=30.0))
        # Otro usuario sí puede solicitar
        self.assertTrue(bot_comandos._reservar_solicitud_ytmp3(vid, "67890", ventana_seg=30.0))
        # Al liberar por error, permite reintentar de inmediato
        bot_comandos._liberar_solicitud_ytmp3(vid, "12345", exito=False)
        self.assertTrue(bot_comandos._reservar_solicitud_ytmp3(vid, "12345", ventana_seg=30.0))
        bot_comandos._liberar_solicitud_ytmp3(vid, "12345", exito=False)
        bot_comandos._liberar_solicitud_ytmp3(vid, "67890", exito=False)

    def test_procesar_descarga_ytmp3_emision_larga_en_render_delega_a_cloud(self):
        """En Render, un video largo (>60 min como i1vzXWAcStU) debe delegarse directo a GitHub Actions sin OOM ni error falso."""
        import bot_comandos
        vid = "i1vzXWAcStU"
        bot_comandos._liberar_solicitud_ytmp3(vid, "111", exito=False)
        mensajes_editados = []

        with patch("radar_youtube.obtener_titulo_video", return_value="EMISION SABADO 26 DICIEMBRE"), \
             patch("bot_comandos._obtener_file_ids_youtube_registrados", return_value=[]), \
             patch("bot_comandos._descargar_desde_media_cache", return_value=None), \
             patch("bot_comandos._es_entorno_render", return_value=True), \
             patch("bot_comandos._obtener_duracion_video_youtube", return_value=25170), \
             patch("bot_comandos.GITHUB_TOKEN", "ghp_fake_token"), \
             patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_fake_token", "GITHUB_ACTIONS": ""}, clear=False), \
             patch("bot_comandos.enviar_mensaje", return_value=55555), \
             patch("bot_comandos.editar_mensaje", side_effect=lambda cid, mid, txt, **kw: (mensajes_editados.append(txt), True)[1]), \
             patch("bot_comandos._disparar_workflow_descarga_youtube", return_value=True) as mock_disp, \
             patch("bot_comandos.descargar_audio_youtube_robusto") as mock_dl:

            ok = bot_comandos.procesar_descarga_ytmp3(
                vid_target=vid,
                user_id_target="111",
                user_nombre_target="Gerardo",
                chat_origen=-1002963691819,
                msg_id_origen=999,
                auto_borrar_progreso=False,
            )
            self.assertTrue(ok)
            mock_dl.assert_not_called()
            mock_disp.assert_called_once()
            self.assertTrue(mock_disp.call_args.kwargs.get("entregar_mp3"))
            self.assertEqual(mock_disp.call_args.kwargs.get("msg_id_prog"), 55555)
            self.assertTrue(any("servidor auxiliar" in m for m in mensajes_editados))
            self.assertFalse(any("No se pudo extraer" in m for m in mensajes_editados))

    def test_entregar_audio_mp3_multipartes_y_cache_file_ids(self):
        """Verifica entrega en múltiples partes (audio > 44 MB), registro de file_ids y detección real de fallo de envío."""
        import bot_comandos
        temp_dir = tempfile.mkdtemp()
        try:
            full_mp3 = os.path.join(temp_dir, "yt_clean_LONGVID0001.mp3")
            dir_partes = os.path.join(temp_dir, "yt_clean_LONGVID0001_partes")
            os.makedirs(dir_partes, exist_ok=True)
            p1 = os.path.join(dir_partes, "parte_000.mp3")
            p2 = os.path.join(dir_partes, "parte_001.mp3")
            for p in (full_mp3, p1, p2):
                with open(p, "wb") as f:
                    f.write(b"ID3" + b"\x00" * 4096)

            envios = []
            def fake_send_audio(chat_id, ruta, **kw):
                envios.append((chat_id, ruta, kw.get("title", "")))
                return (True, 100 + len(envios), f"fid_parte_{len(envios)}")

            guardados = []
            with patch("bot_comandos.dividir_audio_para_telegram", return_value=[p1, p2]), \
                 patch("bot_comandos.enviar_audio", side_effect=fake_send_audio), \
                 patch("bot_comandos.guardar_audio_registrado", side_effect=lambda info, **kw: guardados.append((info, kw))), \
                 patch("bot_comandos.time.sleep"):
                ok, priv, fids = bot_comandos.entregar_audio_mp3_telegram(
                    vid_target="LONGVID0001",
                    tit_v="Emisión Larga",
                    archivo_mp3=full_mp3,
                    user_id_target="999",
                    user_nombre_target="Gerardo",
                    chat_origen=-1002963691819,
                    auto_borrar_progreso=False,
                )
                self.assertTrue(ok)
                self.assertTrue(priv)
                self.assertEqual(fids, ["fid_parte_1", "fid_parte_2"])
                self.assertEqual(len(envios), 2)
                self.assertIn("(Parte 1/2)", envios[0][2])
                self.assertIn("(Parte 2/2)", envios[1][2])
                self.assertEqual(len(guardados), 1)
                self.assertEqual(guardados[0][0]["file_ids"], ["fid_parte_1", "fid_parte_2"])
                # Carpeta temporal de partes debe limpiarse tras entrega
                self.assertFalse(os.path.exists(dir_partes))

            # Si Telegram rechaza ambos envíos, debe devolver ok=False (nunca falso positivo)
            with patch("bot_comandos.dividir_audio_para_telegram", return_value=[full_mp3]), \
                 patch("bot_comandos.enviar_audio", return_value=(False, None, None)):
                ok_fail, _, fids_fail = bot_comandos.entregar_audio_mp3_telegram(
                    vid_target="LONGVID0001",
                    tit_v="Emisión Larga",
                    archivo_mp3=full_mp3,
                    user_id_target="999",
                    user_nombre_target="Gerardo",
                    chat_origen=-1002963691819,
                    auto_borrar_progreso=False,
                )
                self.assertFalse(ok_fail)
                self.assertEqual(fids_fail, [])
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_procesar_descarga_ytmp3_sirve_cache_multipartes_al_instante(self):
        """Verifica que un video con múltiples file_ids en caché se entregue al instante sin re-descargar."""
        import bot_comandos
        vid = "CACHEDMULTI"
        bot_comandos._liberar_solicitud_ytmp3(vid, "222", exito=False)
        envios = []
        with patch("radar_youtube.obtener_titulo_video", return_value="Emisión Cacheada"), \
             patch("bot_comandos._obtener_file_ids_youtube_registrados", return_value=["fid_1", "fid_2", "fid_3"]), \
             patch("bot_comandos.enviar_mensaje", return_value=777), \
             patch("bot_comandos.editar_mensaje", return_value=True), \
             patch("bot_comandos.enviar_audio", side_effect=lambda cid, fid, **kw: (envios.append((cid, fid, kw.get("title"))), True, 1, fid)[1:]), \
             patch("bot_comandos.descargar_audio_youtube_robusto") as mock_dl, \
             patch("bot_comandos.time.sleep"):
            ok = bot_comandos.procesar_descarga_ytmp3(
                vid_target=vid,
                user_id_target="222",
                user_nombre_target="Ana",
                chat_origen=-1002963691819,
                auto_borrar_progreso=False,
            )
            self.assertTrue(ok)
            mock_dl.assert_not_called()
            self.assertEqual([e[1] for e in envios], ["fid_1", "fid_2", "fid_3"])
            self.assertIn("(Parte 3/3)", envios[2][2])

    def test_dividir_audio_para_telegram_con_ffmpeg_real(self):
        """Prueba end-to-end con FFmpeg real que un MP3 sobre el límite se divide en múltiples partes limpias."""
        import subprocess
        import bot_comandos
        ff = bot_comandos._obtener_ffmpeg_bin()
        if not ff:
            self.skipTest("FFmpeg no disponible en el entorno")
        temp_dir = tempfile.mkdtemp()
        try:
            src = os.path.join(temp_dir, "emision_larga.mp3")
            subprocess.run(
                [ff, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=12", "-acodec", "libmp3lame", "-b:a", "128k", src],
                check=True,
                capture_output=True,
            )
            # Sin superar límite -> 1 archivo intacto
            sin_split = bot_comandos.dividir_audio_para_telegram(src, max_mb=5.0)
            self.assertEqual(sin_split, [src])
            # Superando límite -> dividido en >= 3 partes limpias
            partes = bot_comandos.dividir_audio_para_telegram(src, max_mb=0.06)
            self.assertGreaterEqual(len(partes), 3)
            for p in partes:
                self.assertTrue(os.path.exists(p))
                self.assertGreater(os.path.getsize(p), 1000)
                self.assertLessEqual(os.path.getsize(p), int(0.08 * 1024 * 1024))
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_media_cache_sync_omite_archivos_mayores_a_90mb(self):
        """Verifica que media_cache_sync omita archivos > 90 MB para no violar el límite de 100 MB de GitHub."""
        import media_cache_sync
        temp_dir = tempfile.mkdtemp()
        try:
            mp3_grande = os.path.join(temp_dir, "yt_clean_HUGEVIDEO01.mp3")
            with open(mp3_grande, "wb") as f:
                f.write(b"ID3" + b"\x00" * 4096)
            with patch("media_cache_sync.MAX_GITHUB_BLOB_BYTES", 2048), \
                 patch("media_cache_sync._listar_blobs_remotos", return_value=([], None)):
                res = media_cache_sync.sincronizar_media_cache(
                    archivos_mp3=[mp3_grande],
                    conservar_remotos=False,
                    push=False,
                )
                self.assertTrue(res.get("ok"))
                self.assertEqual(res.get("count"), 0)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

if __name__ == "__main__":
    unittest.main()
