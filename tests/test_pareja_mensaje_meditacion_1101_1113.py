import os
import sys
import unittest
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from schedule_meditaciones import (
    ESPERA_MEDITACION_PAREJA_MIN,
    es_dia_con_meditacion_pareja,
    obtener_items_oficiales_fecha,
    obtener_tipo_y_numero_fecha,
)
from publicar_tarea import generar_anuncio_tarea


class TestParejaMensajeMeditacion1101_1113(unittest.TestCase):
    def test_hoy_sabado_28_nov_es_solo_mensaje_1100(self):
        items = obtener_items_oficiales_fecha(date(2026, 11, 28))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["tipo"], "MENSAJE")
        self.assertEqual(items[0]["numero"], 1100)
        self.assertFalse(es_dia_con_meditacion_pareja("MENSAJE", 1100))

    def test_domingo_29_nov_a_viernes_11_dic_son_parejas_1101_a_1113_con_espera_30m(self):
        inicio = date(2026, 11, 29)
        for offset in range(13):
            fecha = inicio + timedelta(days=offset)
            esperado = 1101 + offset
            tipo, num = obtener_tipo_y_numero_fecha(fecha)
            self.assertEqual((tipo, num), ("MENSAJE", esperado), f"Desfase en {fecha}")

            items = obtener_items_oficiales_fecha(fecha)
            self.assertEqual(len(items), 2, f"Debe tener Mensaje y Meditación en {fecha}")
            self.assertEqual(items[0]["tipo"], "MENSAJE")
            self.assertEqual(items[0]["numero"], esperado)
            self.assertTrue(items[0]["es_oficial_3am"])

            self.assertEqual(items[1]["tipo"], "MEDITACION")
            self.assertEqual(items[1]["numero"], esperado)
            self.assertTrue(items[1]["es_oficial_pareja_30m"])
            self.assertEqual(items[1]["espera_post_meditacion_min"], ESPERA_MEDITACION_PAREJA_MIN)
            self.assertEqual(items[1]["espera_post_meditacion_min"], 30)

    def test_sabado_12_dic_retoma_fase_2_meditacion_1081_sin_pareja(self):
        items = obtener_items_oficiales_fecha(date(2026, 12, 12))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["tipo"], "MEDITACION")
        self.assertEqual(items[0]["numero"], 1081)
        self.assertFalse(es_dia_con_meditacion_pareja("MEDITACION", 1101))

    def test_anuncio_tarea_muestra_espera_30_min_para_meditacion_pareja(self):
        anuncio = generar_anuncio_tarea([
            {
                "tipo": "MENSAJE",
                "numero": 1101,
                "titulo": "Mensaje 1101 Antes y después de la meditación.",
                "maestro": "Alaniso",
                "fecha": "16/10/20",
            },
            {
                "tipo": "MEDITACION",
                "numero": 1101,
                "titulo": "Existen muchas formas de vida",
                "maestro": "Alaniso",
                "fecha": "16/10/20",
                "espera_post_meditacion_min": 30,
            },
        ], "29/11/2026")
        self.assertIn("Mensaje #1101", anuncio)
        self.assertIn("Meditación #1101", anuncio)
        self.assertIn("30 minutos después", anuncio)


if __name__ == "__main__":
    unittest.main()
