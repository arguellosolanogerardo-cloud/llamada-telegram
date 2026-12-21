import re
import unittest

from captura_viral import compactar_segmentos_transcripcion, formatear_transcripcion_expandible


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


if __name__ == "__main__":
    unittest.main()
