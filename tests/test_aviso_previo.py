import json
import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import bot_comandos

TZ_COL = ZoneInfo("America/Bogota")


class TestAvisoPrevioBlindaje(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.orig_ruta = bot_comandos.RUTA_ULTIMO_AVISO
        self.orig_fecha_mem = bot_comandos._FECHA_ULTIMO_AVISO_AUTO
        self.orig_chat_id = bot_comandos.CHAT_ID

        bot_comandos.RUTA_ULTIMO_AVISO = os.path.join(self.tmp_dir.name, "ultimo_aviso_previo.json")
        bot_comandos._FECHA_ULTIMO_AVISO_AUTO = None
        bot_comandos.CHAT_ID = "-1001234567890"

    def tearDown(self):
        bot_comandos.RUTA_ULTIMO_AVISO = self.orig_ruta
        bot_comandos._FECHA_ULTIMO_AVISO_AUTO = self.orig_fecha_mem
        bot_comandos.CHAT_ID = self.orig_chat_id
        self.tmp_dir.cleanup()

    def test_workflow_aviso_previo_no_tiene_schedule_activo(self):
        """El workflow aviso_previo.yml no debe tener schedule/cron de GitHub Actions (causa retrasos de 5h+)."""
        wf_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".github", "workflows", "aviso_previo.yml")
        with open(wf_path, "r", encoding="utf-8") as f:
            lineas_activas = [
                ln.strip() for ln in f
                if ln.strip() and not ln.strip().startswith("#")
            ]
        contenido_activo = "\n".join(lineas_activas)
        self.assertNotIn("schedule:", contenido_activo)
        self.assertNotIn("cron:", contenido_activo)
        self.assertIn("workflow_dispatch:", contenido_activo)

    @patch.object(bot_comandos, "_cargar_fecha_ultimo_aviso_remoto", return_value=None)
    @patch.object(bot_comandos, "_enviar_aviso_preparacion_sala_impl", return_value=99999)
    def test_bloquea_envio_pasada_medianoche_y_horas_invalidas(self, mock_impl, mock_remoto):
        """Cualquier disparo automático fuera de 7:20 PM - 7:50 PM Colombia (ej. 00:56 AM) debe bloquearse."""
        horas_prohibidas = [
            datetime(2026, 12, 21, 0, 22, tzinfo=TZ_COL),
            datetime(2026, 12, 21, 0, 56, tzinfo=TZ_COL),
            datetime(2026, 12, 21, 3, 0, tzinfo=TZ_COL),
            datetime(2026, 12, 21, 15, 0, tzinfo=TZ_COL),
            datetime(2026, 12, 21, 19, 19, tzinfo=TZ_COL),
            datetime(2026, 12, 21, 19, 51, tzinfo=TZ_COL),
            datetime(2026, 12, 21, 20, 5, tzinfo=TZ_COL),
        ]
        for dt in horas_prohibidas:
            res = bot_comandos.enviar_aviso_preparacion_sala(forzar=False, ahora_col=dt)
            self.assertIsNone(res, f"Debió bloquear envío automático a las {dt.strftime('%H:%M')}")

        mock_impl.assert_not_called()
        self.assertFalse(os.path.exists(bot_comandos.RUTA_ULTIMO_AVISO), "No debe contaminar ultimo_aviso_previo.json")

    @patch.object(bot_comandos, "_aviso_workflow_ya_ejecuto_hoy", return_value=False)
    @patch.object(bot_comandos, "_sincronizar_github_ultimo_aviso", return_value=False)
    @patch.object(bot_comandos, "_cargar_fecha_ultimo_aviso_remoto", return_value=None)
    @patch.object(bot_comandos, "_enviar_aviso_preparacion_sala_impl", return_value=77777)
    def test_envia_una_sola_vez_en_ventana_726_y_bloquea_duplicado(self, mock_impl, mock_remoto, mock_sync, mock_wf):
        """A las 7:26 PM Colombia envía exactamente una vez y bloquea cualquier segundo intento el mismo día."""
        dt_726 = datetime(2026, 12, 21, 19, 26, tzinfo=TZ_COL)
        dt_730 = datetime(2026, 12, 21, 19, 30, tzinfo=TZ_COL)

        res1 = bot_comandos.enviar_aviso_preparacion_sala(forzar=False, ahora_col=dt_726)
        self.assertEqual(res1, 77777)
        self.assertEqual(mock_impl.call_count, 1)

        # Segundo intento (incluso simulando reinicio de memoria) debe omitirse por disco
        bot_comandos._FECHA_ULTIMO_AVISO_AUTO = None
        res2 = bot_comandos.enviar_aviso_preparacion_sala(forzar=False, ahora_col=dt_730)
        self.assertIsNone(res2)
        self.assertEqual(mock_impl.call_count, 1)

        with open(bot_comandos.RUTA_ULTIMO_AVISO, "r", encoding="utf-8") as f:
            reg = json.load(f)
        self.assertEqual(reg["fecha"], "2026-12-21")

    @patch.object(bot_comandos, "_aviso_workflow_ya_ejecuto_hoy", return_value=False)
    @patch.object(bot_comandos, "_cargar_fecha_ultimo_aviso_remoto", return_value="2026-12-21")
    @patch.object(bot_comandos, "_enviar_aviso_preparacion_sala_impl", return_value=88888)
    def test_bloquea_duplicado_si_github_ya_registro_hoy(self, mock_impl, mock_remoto, mock_wf):
        """Si GitHub Actions ya envió el aviso a las 7:26 PM, Render a las 7:32 PM debe omitirlo."""
        dt_732 = datetime(2026, 12, 21, 19, 32, tzinfo=TZ_COL)
        res = bot_comandos.enviar_aviso_preparacion_sala(forzar=False, ahora_col=dt_732)
        self.assertIsNone(res)
        mock_impl.assert_not_called()

    @patch.object(bot_comandos, "_aviso_workflow_ya_ejecuto_hoy", return_value=True)
    @patch.object(bot_comandos, "_cargar_fecha_ultimo_aviso_remoto", return_value=None)
    @patch.object(bot_comandos, "_enviar_aviso_preparacion_sala_impl", return_value=88888)
    def test_bloquea_duplicado_si_workflow_aviso_ya_corre_o_termino_hoy(self, mock_impl, mock_remoto, mock_wf):
        """Incluso antes del git push de ultimo_aviso_previo.json, si aviso_previo.yml ya corrió hoy debe omitirse."""
        dt_732 = datetime(2026, 12, 27, 19, 32, tzinfo=TZ_COL)
        res = bot_comandos.enviar_aviso_preparacion_sala(forzar=False, ahora_col=dt_732)
        self.assertIsNone(res)
        mock_impl.assert_not_called()

    @patch.object(bot_comandos, "_es_entorno_render", return_value=True)
    @patch.object(bot_comandos, "enviar_aviso_preparacion_sala", return_value=44444)
    def test_render_http_aviso_difiere_a_github_actions_a_las_726(self, mock_enviar, mock_render):
        """Un GET/POST a /aviso en Render a las 7:26 PM sin forzar debe diferirse hasta las 7:32 PM para no duplicar."""
        dt_726 = datetime(2026, 12, 27, 19, 26, tzinfo=TZ_COL)
        m_id, razon = bot_comandos._manejar_peticion_http_aviso(forzar=False, ahora_col=dt_726)
        self.assertIsNone(m_id)
        self.assertEqual(razon, "delegado_a_github_actions_hasta_1932")
        mock_enviar.assert_not_called()

    @patch.object(bot_comandos, "_cargar_fecha_ultimo_aviso_remoto", return_value="2026-12-21")
    @patch.object(bot_comandos, "_enviar_aviso_preparacion_sala_impl", return_value=55555)
    def test_forzar_permite_envio_manual_admin_a_cualquier_hora(self, mock_impl, mock_remoto):
        """El comando manual /aviso (forzar=True) sigue funcionando a cualquier hora."""
        dt_madrugada = datetime(2026, 12, 21, 1, 0, tzinfo=TZ_COL)
        res = bot_comandos.enviar_aviso_preparacion_sala(forzar=True, ahora_col=dt_madrugada)
        self.assertEqual(res, 55555)
        self.assertEqual(mock_impl.call_count, 1)

    def test_workflow_aviso_previo_pasa_github_token(self):
        """aviso_previo.yml debe pasar GITHUB_TOKEN a Python para leer el estado remoto sin caché CDN."""
        wf_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".github", "workflows", "aviso_previo.yml")
        with open(wf_path, "r", encoding="utf-8") as f:
            contenido = f.read()
        self.assertIn("GITHUB_TOKEN:", contenido)


if __name__ == "__main__":
    unittest.main()
