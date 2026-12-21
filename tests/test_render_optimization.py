import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


class TestRenderOptimization(unittest.TestCase):
    def test_automated_commits_include_skip_render(self):
        """Todos los commits automáticos de datos/workflows deben incluir [skip render]."""
        targets = [
            BASE_DIR / ".github" / "workflows" / "aviso_previo.yml",
            BASE_DIR / ".github" / "workflows" / "llamada.yml",
            BASE_DIR / ".github" / "workflows" / "anunciar_video.yml",
            BASE_DIR / "centinela_youtube.py",
            BASE_DIR / "radar_youtube.py",
            BASE_DIR / "schedule_meditaciones.py",
            BASE_DIR / "bot_comandos.py",
        ]
        for path in targets:
            txt = path.read_text(encoding="utf-8")
            self.assertIn(
                "[skip render]",
                txt,
                f"{path.name} debe incluir [skip render] en sus commits automáticos",
            )

    def test_gitignore_blocks_mp3_and_legacy_biblioteca_zip(self):
        """Verifica que .gitignore bloquee yt_clean_*.mp3 y data/biblioteca.zip en main."""
        gi = (BASE_DIR / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("data/meditaciones/*.mp3", gi)
        self.assertNotIn("!data/meditaciones/yt_clean_*.mp3", gi)
        self.assertIn("data/biblioteca.zip", gi)

    def test_cdn_prioritizes_media_cache_branch(self):
        """bot_comandos.py y llamada.py deben consultar media-cache antes que main."""
        for fname in ("bot_comandos.py", "llamada.py"):
            txt = (BASE_DIR / fname).read_text(encoding="utf-8")
            self.assertIn("media-cache", txt, f"{fname} debe soportar la rama media-cache")

    def test_bot_comandos_has_async_db_and_do_head(self):
        """bot_comandos.py debe preparar biblioteca_v2.db en hilo aparte y soportar HEAD /."""
        txt = (BASE_DIR / "bot_comandos.py").read_text(encoding="utf-8")
        self.assertIn("def _preparar_biblioteca_en_disco()", txt)
        self.assertIn("def _asegurar_biblioteca_lista(", txt)
        self.assertIn("def do_HEAD(self):", txt)
        self.assertIn("_HTTP_READY_EVENT.wait(", txt)

    def test_media_cache_sync_creates_orphan_commit_without_touching_main(self):
        """Prueba end-to-end en un repo Git temporal que sincronizar_media_cache crea un commit huérfano limpio."""
        from media_cache_sync import sincronizar_media_cache

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
            (repo / "README.md").write_text("hola\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
            head_antes = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
            ).stdout.strip()

            med_dir = repo / "data" / "meditaciones"
            med_dir.mkdir(parents=True)
            f1 = med_dir / "yt_clean_AAAAAAAAAAA.mp3"
            f2 = med_dir / "yt_clean_BBBBBBBBBBB.mp3"
            f1.write_bytes(b"ID3" + b"\x00" * 2048)
            f2.write_bytes(b"ID3" + b"\x01" * 2048)

            prev_cwd = os.getcwd()
            try:
                os.chdir(repo)
                res = sincronizar_media_cache(
                    archivos_mp3=[str(f1), str(f2)],
                    conservar_remotos=False,
                    max_cache=5,
                    push=False,
                )
            finally:
                os.chdir(prev_cwd)

            self.assertTrue(res["ok"], res)
            self.assertEqual(res["count"], 2)
            commit_sha = res["commit"]

            # HEAD de main no se modificó
            head_despues = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
            ).stdout.strip()
            self.assertEqual(head_antes, head_despues)

            # El commit creado es huérfano (0 padres)
            parents = subprocess.run(
                ["git", "show", "-s", "--format=%P", commit_sha],
                cwd=repo, check=True, capture_output=True, text=True,
            ).stdout.strip()
            self.assertEqual(parents, "")

            # Contiene los 2 MP3 + manifest
            tree_files = subprocess.run(
                ["git", "ls-tree", "-r", "--name-only", commit_sha],
                cwd=repo, check=True, capture_output=True, text=True,
            ).stdout.splitlines()
            self.assertIn("data/meditaciones/yt_clean_AAAAAAAAAAA.mp3", tree_files)
            self.assertIn("data/meditaciones/yt_clean_BBBBBBBBBBB.mp3", tree_files)
            self.assertIn("media_cache_manifest.json", tree_files)

    def test_safe_http_server_swallows_broken_pipe_cleanly(self):
        """_SafeThreadingHTTPServer debe ignorar BrokenPipeError/ConnectionResetError sin imprimir tracebacks."""
        import io
        import contextlib
        import bot_comandos

        srv = bot_comandos._SafeThreadingHTTPServer(("127.0.0.1", 0), bot_comandos.HealthHandler)
        try:
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                try:
                    raise BrokenPipeError(32, "Broken pipe")
                except BrokenPipeError:
                    srv.handle_error(None, ("127.0.0.1", 9999))
            self.assertEqual(buf.getvalue(), "")
        finally:
            srv.server_close()

    def test_publicar_tarea_registers_unreachable_users_on_400_403(self):
        """publicar_tarea.enviar_mensaje debe registrar usuarios con 400 chat not found / 403 blocked."""
        import io
        import json
        import urllib.error
        from unittest.mock import patch
        import publicar_tarea

        with tempfile.TemporaryDirectory() as tmp:
            ruta_tmp = Path(tmp) / "usuarios_sin_privado.json"
            err_400 = urllib.error.HTTPError(
                url="https://api.telegram.org/botX/sendMessage",
                code=400,
                msg="Bad Request",
                hdrs={},
                fp=io.BytesIO(b'{"ok":false,"error_code":400,"description":"Bad Request: chat not found"}'),
            )
            with patch.object(publicar_tarea, "BOT_TOKEN", "123:TEST"), \
                 patch.object(publicar_tarea, "RUTA_USUARIOS_SIN_PRIVADO", str(ruta_tmp)), \
                 patch("urllib.request.urlopen", side_effect=err_400):
                ok = publicar_tarea.enviar_mensaje(5144587486, "hola")

            self.assertFalse(ok)
            self.assertTrue(ruta_tmp.exists())
            guardados = json.loads(ruta_tmp.read_text(encoding="utf-8"))
            self.assertIn("5144587486", guardados)


if __name__ == "__main__":
    unittest.main()
