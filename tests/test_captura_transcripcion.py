import os
import re
import tempfile
import unittest

from captura_viral import (
    calcular_ventana_menos2_mas1,
    compactar_segmentos_transcripcion,
    formatear_transcripcion_expandible,
    generar_nombre_archivo_mp3,
    generar_subtitulos_ass,
    recortar_audio_mp3,
    recortar_clip_retroactivo,
    transcribir_tramo_audio,
)


class TestCapturaTranscripcionUnicaVentana(unittest.TestCase):
    def test_agrupa_fragmentos_cortos_en_bloques_legibles(self):
        """120 fragmentos cortos (clip de 3 min) deben compactarse y caber completos en 1 sola ventana."""
        segs = [
            {"start": float(i * 1.5), "end": float(i * 1.5 + 1.4), "text": f"frase corta {i}"}
            for i in range(120)
        ]
        bloques = compactar_segmentos_transcripcion(segs, t_inicio=631.0)
        self.assertLess(len(bloques), 25, "Debe agrupar fragmentos en bloques de ~18s / ~240 chars")
        self.assertTrue(bloques[0].startswith("[10:31] "))

        html_out = formatear_transcripcion_expandible(segs, t_inicio=631.0)
        self.assertEqual(html_out.count("<blockquote expandable>"), 1)
        self.assertEqual(html_out.count("</blockquote>"), 1)
        # El último fragmento del clip debe aparecer sin haber sido truncado
        self.assertIn("frase corta 119", html_out)
        texto_visible = re.sub(r"<[^>]+>", "", html_out)
        self.assertLessEqual(len(texto_visible), 4096)

    def test_clip_extremo_se_mantiene_en_una_sola_ventana_bajo_4096(self):
        """Incluso un clip gigante (>6000 chars) debe quedar en 1 sola ventana expandible bajo 4096 chars."""
        segs = [
            {"start": float(i * 5), "end": float(i * 5 + 4), "text": "palabra " * 20}
            for i in range(60)
        ]
        html_out = formatear_transcripcion_expandible(segs, t_inicio=0.0)
        self.assertEqual(html_out.count("<blockquote expandable>"), 1)
        texto_visible = re.sub(r"<[^>]+>", "", html_out)
        self.assertLessEqual(len(texto_visible), 4096)
        self.assertTrue(texto_visible.endswith("…"))

    def test_ventana_boton_rojo_menos2_mas1(self):
        """El botón rojo [-2/+1] debe recortar 120s hacia atrás y 60s hacia adelante acotados a la pista."""
        t_ini, t_fin = calcular_ventana_menos2_mas1(288.5, pre_seg=120.0, post_seg=60.0, duracion_total=1783.0)
        self.assertEqual(t_ini, 168.5)
        self.assertEqual(t_fin, 348.5)

        t_ini2, t_fin2 = calcular_ventana_menos2_mas1(40.0, pre_seg=120.0, post_seg=60.0, duracion_total=1783.0)
        self.assertEqual(t_ini2, 0.0)
        self.assertEqual(t_fin2, 100.0)

    def test_pipeline_completo_mp3_karaoke_y_transcripcion(self):
        """Verifica que un audio real produzca: 1) .MP3 válido, 2) ASS con \\kf karaoke, 3) MP4 quemado y 4) HTML expandible."""
        sample_mp3 = os.path.join("audios_toby", "1_anuncio_oracion_8_28_pm.mp3")
        if not os.path.exists(sample_mp3):
            self.skipTest("Audio de muestra no disponible")

        nombre_limpio = generar_nombre_archivo_mp3("No se dejen llevar por la corriente de maldad", 168.5)
        self.assertEqual(nombre_limpio, "No_se_dejen_llevar_por_la_corriente_de_maldad_02-48.mp3")

        with tempfile.TemporaryDirectory() as td:
            out_mp3 = recortar_audio_mp3(sample_mp3, 0.0, 9.0, os.path.join(td, nombre_limpio))
            self.assertIsNotNone(out_mp3)
            self.assertTrue(os.path.exists(out_mp3))
            self.assertGreater(os.path.getsize(out_mp3), 10000)

            segs = transcribir_tramo_audio(sample_mp3, 0.0, 9.0)
            self.assertGreater(len(segs), 0, "Debe transcribir segmentos reales con voz")

            ass_path = generar_subtitulos_ass(segs, os.path.join(td, "karaoke.ass"))
            self.assertIsNotNone(ass_path)
            with open(ass_path, "r", encoding="utf-8") as fa:
                ass_txt = fa.read()
            self.assertIn("{\\kf", ass_txt)

            out_mp4 = recortar_clip_retroactivo(
                ruta_audio=sample_mp3,
                t_inicio=0.0,
                t_fin=9.0,
                ruta_salida=os.path.join(td, "karaoke.mp4"),
                ruta_ass=ass_path,
            )
            self.assertIsNotNone(out_mp4)
            self.assertGreater(os.path.getsize(out_mp4), 20000)

            html_tr = formatear_transcripcion_expandible(segs, t_inicio=168.5)
            self.assertIn("<blockquote expandable>", html_tr)
            self.assertIn("[02:48]", html_tr)

    def test_cola_capturas_ack_no_borra_hasta_confirmar(self):
        """La cola de capturas no debe borrar jobs en vuelo hasta recibir ACK y debe expirar los >300s."""
        import time
        import bot_comandos

        with bot_comandos._CAPTURAS_LOCK:
            backup = list(bot_comandos._COLA_CAPTURAS_VIRALES)
            bot_comandos._COLA_CAPTURAS_VIRALES.clear()
        try:
            ahora = time.time()
            with bot_comandos._CAPTURAS_LOCK:
                bot_comandos._COLA_CAPTURAS_VIRALES.extend([
                    {"id": "job_vivo_1", "created_at": ahora},
                    {"id": "job_vivo_2", "created_at": ahora},
                    {"id": "job_expirado", "created_at": ahora - 350.0},
                ])

            # Sin ACK: conserva los vigentes y purga el expirado (>300s)
            pend1 = bot_comandos._gestionar_cola_capturas_ack([])
            ids1 = [j["id"] for j in pend1]
            self.assertEqual(ids1, ["job_vivo_1", "job_vivo_2"])

            # Volver a leer sin ACK no debe perder ningún job
            pend2 = bot_comandos._gestionar_cola_capturas_ack(None)
            self.assertEqual([j["id"] for j in pend2], ["job_vivo_1", "job_vivo_2"])

            # Con ACK de job_vivo_1: solo borra ese
            pend3 = bot_comandos._gestionar_cola_capturas_ack(["job_vivo_1"])
            self.assertEqual([j["id"] for j in pend3], ["job_vivo_2"])
        finally:
            with bot_comandos._CAPTURAS_LOCK:
                bot_comandos._COLA_CAPTURAS_VIRALES[:] = backup

    def test_construir_cmd_recorte_usa_ultrafast_en_cpu(self):
        """En modo CPU, _construir_cmd_recorte debe usar -preset ultrafast para evitar timeouts en clips largos."""
        from captura_viral import _construir_cmd_recorte

        cmd = _construir_cmd_recorte(
            fbin="ffmpeg",
            ruta_audio="audio.mp3",
            t_inicio=0.0,
            duracion=180.0,
            ruta_salida="out.mp4",
            visual_src=None,
            ass_filter="",
            usar_nvenc=False,
        )
        idx = cmd.index("-preset")
        self.assertEqual(cmd[idx + 1], "ultrafast")
        idx_crf = cmd.index("-crf")
        self.assertEqual(cmd[idx_crf + 1], "28")


if __name__ == "__main__":
    unittest.main()
