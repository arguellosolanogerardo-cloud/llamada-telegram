import ast
import os
import unittest
from types import SimpleNamespace

import catalogo_audios


def _cargar_helpers_llamada():
    """Carga helpers puros desde llamada.py sin ejecutar efectos secundarios de red/Telegram."""
    ruta = os.path.join(os.path.dirname(os.path.dirname(__file__)), "llamada.py")
    with open(ruta, "r", encoding="utf-8") as f:
        source = f.read()
    tree = ast.parse(source, filename=ruta)
    ns = {}
    objetivos_assign = {"_PREFIJOS_PUBLICACION_IGNORADA", "_MARCADORES_PUBLICACION_IGNORADA"}
    objetivos_func = {"es_publicacion_o_clip_ignorado", "_es_stream_ended_video"}
    nodos = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id in objetivos_assign for t in node.targets):
                nodos.append(node)
        elif isinstance(node, ast.FunctionDef) and node.name in objetivos_func:
            nodos.append(node)
    mod = ast.Module(body=nodos, type_ignores=[])
    exec(compile(mod, ruta, "exec"), ns)
    return ns, source, tree


TEXTO_CAPTURA_RADIO3 = (
    "📺 CAPTURADO DEL: CANAL DE TV ALANISO 2012\n"
    "🎙️ MENSAJE ESPECIAL GUARDADO · Radio3 TV La Voz del Amor 99.9 FM\n"
    "🎬 CUANDO SE VEA EL SOL MAS BRILLANTE SE VERA QUE DE ESA LUZ SALEN MUCHAS NAVES\n"
    "⏱️ Tramo: 23:51 – 26:51 (03:00)\n"
    "👤 Detectado por: gerardo\n"
    "🕒 25/12/2026 20:24:48\n"
    "🌐 https://voxorbita.com/radio3lavozdelamor999fm\n"
    "📝 Texto del clip (toca para expandir):\n"
    "[23:51] aún podemos respetar no hay un solo ser humano en esta tierra"
)


class TestProteccionPublicacionesCola(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.helpers, cls.llamada_src, cls.llamada_tree = _cargar_helpers_llamada()
        cls.es_publicacion_o_clip_ignorado = staticmethod(cls.helpers["es_publicacion_o_clip_ignorado"])
        cls._es_stream_ended_video = staticmethod(cls.helpers["_es_stream_ended_video"])

        ruta_bot = os.path.join(os.path.dirname(os.path.dirname(__file__)), "bot_comandos.py")
        with open(ruta_bot, "r", encoding="utf-8") as f:
            cls.bot_src = f.read()

    def test_clip_radio3_no_se_identifica_como_meditacion_ni_mensaje(self):
        archivo = "CANAL DE TV ALANISO 2012 23-51 - 26-51.mp3"
        self.assertIsNone(catalogo_audios.identificar_audio_catalogo(TEXTO_CAPTURA_RADIO3, archivo))
        self.assertEqual(catalogo_audios.identificar_todos_los_audios(TEXTO_CAPTURA_RADIO3, archivo), [])
        self.assertTrue(self.es_publicacion_o_clip_ignorado(TEXTO_CAPTURA_RADIO3, archivo))

    def test_archivo_clip_con_tramo_sin_marcadores_texto_es_ignorado(self):
        self.assertIsNone(catalogo_audios.identificar_audio_catalogo("", "clip_23-51_26-51.mp3"))
        self.assertIsNone(catalogo_audios.identificar_audio_catalogo("", "captura_13-00_16-00.mp3"))
        self.assertIsNone(catalogo_audios.identificar_audio_catalogo("", "audio_23-51_26-51.mp3"))

    def test_limpieza_frecuencias_y_tramos(self):
        limpio = catalogo_audios._limpiar_fechas_horas_duraciones(
            "Radio 99.9 FM 2.7 MB tramo 23-51 – 26-51 25/12/2026 20:26"
        )
        self.assertNotIn("99.9", limpio)
        self.assertNotIn("2.7", limpio)
        self.assertNotIn("23-51", limpio)
        self.assertNotIn("26-51", limpio)

    def test_casos_legitimos_catalogo_siguen_funcionando(self):
        med23 = catalogo_audios.identificar_audio_catalogo("meditacion 23")
        self.assertIsNotNone(med23)
        self.assertEqual(med23["numero"], 23)
        self.assertEqual(med23["tipo"], "MEDITACION")

        msg1089 = catalogo_audios.identificar_audio_catalogo("mensaje 1089")
        self.assertIsNotNone(msg1089)
        self.assertEqual(msg1089["numero"], 1089)
        self.assertEqual(msg1089["tipo"], "MENSAJE")

        med14 = catalogo_audios.identificar_audio_catalogo("", "med_14.mp3")
        self.assertIsNotNone(med14)
        self.assertEqual(med14["numero"], 14)

        varios = catalogo_audios.identificar_todos_los_audios("Meditación 14 y Mensaje 3")
        self.assertGreaterEqual(len(varios), 2)

    def test_es_stream_ended_video(self):
        fake_video_enum = SimpleNamespace(name="VIDEO")
        fake_audio_enum = SimpleNamespace(name="AUDIO")

        self.assertTrue(self._es_stream_ended_video(SimpleNamespace(stream_type=fake_video_enum)))
        self.assertTrue(self._es_stream_ended_video(SimpleNamespace(stream_type="StreamEnded.Type.VIDEO")))
        self.assertFalse(self._es_stream_ended_video(SimpleNamespace(stream_type=fake_audio_enum)))
        self.assertFalse(self._es_stream_ended_video(SimpleNamespace(stream_type="StreamEnded.Type.AUDIO")))
        self.assertFalse(self._es_stream_ended_video(SimpleNamespace(stream_type=None)))
        self.assertFalse(self._es_stream_ended_video(SimpleNamespace()))

    def test_detectar_nueva_meditacion_no_sigue_respuestas_ni_publicaciones(self):
        func_node = None
        for node in ast.walk(self.llamada_tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "detectar_nueva_meditacion":
                func_node = node
                break
        self.assertIsNotNone(func_node)
        func_src = ast.get_source_segment(self.llamada_src, func_node)
        self.assertNotIn("is_reply", func_src)
        self.assertNotIn("get_reply_message", func_src)
        self.assertIn("es_publicacion_o_clip_ignorado", func_src)
        self.assertIn("BOT_ID and sender_id == BOT_ID", func_src)

    def test_manejar_fin_stream_protegido_contra_duplicados(self):
        func_node = None
        for node in ast.walk(self.llamada_tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "manejar_fin_stream":
                func_node = node
                break
        self.assertIsNotNone(func_node)
        func_src = ast.get_source_segment(self.llamada_src, func_node)
        self.assertIn("_es_stream_ended_video(update)", func_src)
        self.assertIn("lock_fin_pista", func_src)
        self.assertIn("p_fin in pistas_completadas", func_src)
        self.assertIn('eq_estado["cambiando"] = True', func_src)

    def test_bot_comandos_no_auto_declara_tarea_por_audio_en_grupo(self):
        self.assertNotIn(
            "if es_tarea_declarada or (CHAT_ID and str(chat_id) == str(CHAT_ID) and audio_obj):",
            self.bot_src,
        )
        self.assertIn("if es_tarea_declarada:", self.bot_src)
        self.assertIn("CAPTURADO DEL", self.bot_src)
        self.assertIn("MENSAJE ESPECIAL GUARDADO", self.bot_src)
        self.assertIn('"TAREA" in texto_upper', self.bot_src)


if __name__ == "__main__":
    unittest.main()
