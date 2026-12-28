#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
media_cache_sync.py
===================
Sincroniza los audios limpios (data/meditaciones/yt_clean_*.mp3) hacia una rama
huérfana dedicada (`media-cache`) en GitHub, completamente desacoplada de `main`.

Beneficios:
1. `main` queda 100% libre de binarios MP3 pesados -> Render clona y despliega en ~1-2 min.
2. Push a `media-cache` NUNCA dispara Auto-Deploy en Render ni workflows de `main`.
3. Al usar un único commit huérfano (`git commit-tree` sin padres + `push --force`),
   no se acumulan gigabytes de historial muerto en Git.
4. `bot_comandos.py` y `llamada.py` descargan al vuelo desde:
   https://raw.githubusercontent.com/<repo>/media-cache/data/meditaciones/yt_clean_<ID>.mp3
"""

import argparse
import glob
import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone

MEDIA_CACHE_BRANCH = "media-cache"
CARP_MED = os.path.join("data", "meditaciones")
MAX_GITHUB_BLOB_BYTES = 90 * 1024 * 1024  # GitHub rechaza blobs >= 100 MB


def _obtener_git_bin() -> str:
    g = shutil.which("git")
    if g:
        return g
    for cand in (
        r"C:\Program Files\Git\cmd\git.exe",
        r"C:\Program Files\Git\bin\git.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Git\cmd\git.exe"),
    ):
        if os.path.exists(cand):
            return cand
    return "git"


def _run_git(args: list[str], env: dict | None = None, git_bin: str | None = None) -> subprocess.CompletedProcess:
    cmd = [git_bin or _obtener_git_bin(), *args]
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


def _listar_blobs_remotos(git_bin: str) -> tuple[list[tuple[str, str]], str | None]:
    """Obtiene [(posix_path, blob_sha), ...] y tree_sha actual de origin/media-cache."""
    res_fetch = _run_git(["fetch", "origin", MEDIA_CACHE_BRANCH, "--depth=1"], git_bin=git_bin)
    if res_fetch.returncode != 0:
        return [], None

    res_tree = _run_git(["rev-parse", "FETCH_HEAD^{tree}"], git_bin=git_bin)
    remote_tree_sha = res_tree.stdout.strip() if res_tree.returncode == 0 else None

    res_ls = _run_git(["ls-tree", "-r", "FETCH_HEAD"], git_bin=git_bin)
    if res_ls.returncode != 0:
        return [], remote_tree_sha

    blobs = []
    for line in res_ls.stdout.splitlines():
        # Formato: "<mode> <type> <sha>\t<path>"
        if "\t" not in line:
            continue
        meta, path = line.split("\t", 1)
        partes = meta.split()
        if len(partes) >= 3 and partes[1] == "blob":
            if path.startswith("data/meditaciones/yt_clean_") and path.endswith(".mp3"):
                blobs.append((path, partes[2]))
    return blobs, remote_tree_sha


def sincronizar_media_cache(
    archivos_mp3: list[str] | None = None,
    conservar_remotos: bool = False,
    max_cache: int = 5,
    push: bool = True,
    git_bin: str | None = None,
) -> dict:
    """Construye un commit huérfano con hasta `max_cache` MP3 limpios y lo publica en `media-cache`.

    No toca el working tree, ni el índice principal `.git/index`, ni la rama `main`.
    """
    git_exe = git_bin or _obtener_git_bin()

    if archivos_mp3 is None:
        archivos_mp3 = sorted(
            glob.glob(os.path.join(CARP_MED, "yt_clean_*.mp3")),
            key=lambda p: os.path.getmtime(p),
            reverse=True,
        )

    locales_validos: list[tuple[str, str]] = []
    vistos_paths: set[str] = set()
    for ruta in archivos_mp3:
        if not ruta or not os.path.isfile(ruta):
            continue
        tam_f = os.path.getsize(ruta)
        if tam_f <= 1000:
            continue
        if tam_f > MAX_GITHUB_BLOB_BYTES:
            print(f"ℹ️ [media-cache] Omitiendo {os.path.basename(ruta)} ({round(tam_f/(1024*1024), 1)} MB > 90 MB límite GitHub).")
            continue
        nombre = os.path.basename(ruta)
        posix_path = f"data/meditaciones/{nombre}"
        if posix_path in vistos_paths:
            continue
        vistos_paths.add(posix_path)
        locales_validos.append((posix_path, os.path.abspath(ruta)))
        if len(locales_validos) >= max_cache:
            break

    remotos_blobs, remote_tree_sha = _listar_blobs_remotos(git_exe)

    entradas_finales: list[tuple[str, str]] = []  # (posix_path, blob_sha)
    manifest_files: list[dict] = []

    # 1. Hashear archivos locales prioritarios
    for posix_path, abs_path in locales_validos:
        res_hash = _run_git(["hash-object", "-w", "--", abs_path], git_bin=git_exe)
        if res_hash.returncode != 0:
            return {
                "ok": False,
                "error": f"hash-object falló para {posix_path}: {res_hash.stderr.strip()}",
            }
        sha = res_hash.stdout.strip()
        entradas_finales.append((posix_path, sha))
        manifest_files.append({
            "path": posix_path,
            "bytes": os.path.getsize(abs_path),
            "sha": sha,
        })

    # 2. En modo merge (ej. GitHub Actions que solo descargó 1 audio), conservar los remotos recientes
    if conservar_remotos and len(entradas_finales) < max_cache:
        for rem_path, rem_sha in remotos_blobs:
            if rem_path in vistos_paths:
                continue
            vistos_paths.add(rem_path)
            entradas_finales.append((rem_path, rem_sha))
            manifest_files.append({
                "path": rem_path,
                "sha": rem_sha,
            })
            if len(entradas_finales) >= max_cache:
                break

    if not entradas_finales:
        return {"ok": True, "pushed": False, "count": 0, "files": [], "note": "Sin MP3 para sincronizar"}

    # Comprobar si el conjunto exacto de (path, sha) ya coincide con origin/media-cache
    mapa_remoto = dict(remotos_blobs)
    mapa_nuevo = dict(entradas_finales)
    if remote_tree_sha and mapa_remoto == mapa_nuevo:
        return {
            "ok": True,
            "pushed": False,
            "count": len(entradas_finales),
            "files": [p for p, _ in entradas_finales],
            "note": "media-cache ya está actualizado",
        }

    tmp_dir = tempfile.mkdtemp(prefix="git_media_cache_")
    tmp_idx = os.path.join(tmp_dir, "index")
    try:
        env = os.environ.copy()
        env["GIT_INDEX_FILE"] = tmp_idx

        for posix_path, blob_sha in entradas_finales:
            res_add = _run_git(
                ["update-index", "--add", "--cacheinfo", f"100644,{blob_sha},{posix_path}"],
                env=env,
                git_bin=git_exe,
            )
            if res_add.returncode != 0:
                return {"ok": False, "error": f"update-index falló: {res_add.stderr.strip()}"}

        # Agregar manifiesto ligero de diagnóstico
        manifest_bytes = json.dumps(
            {
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "count": len(manifest_files),
                "files": manifest_files,
            },
            indent=2,
            ensure_ascii=False,
        ).encode("utf-8")
        manifest_tmp = os.path.join(tmp_dir, "manifest.json")
        with open(manifest_tmp, "wb") as fm:
            fm.write(manifest_bytes)
        res_mhash = _run_git(["hash-object", "-w", "--", manifest_tmp], git_bin=git_exe)
        if res_mhash.returncode == 0:
            _run_git(
                ["update-index", "--add", "--cacheinfo", f"100644,{res_mhash.stdout.strip()},media_cache_manifest.json"],
                env=env,
                git_bin=git_exe,
            )

        res_wt = _run_git(["write-tree"], env=env, git_bin=git_exe)
        if res_wt.returncode != 0:
            return {"ok": False, "error": f"write-tree falló: {res_wt.stderr.strip()}"}
        tree_sha = res_wt.stdout.strip()

        msg = f"chore(media-cache): actualizar {len(entradas_finales)} audio(s) limpio(s) [skip ci] [skip render]"
        res_ct = _run_git(["commit-tree", tree_sha, "-m", msg], git_bin=git_exe)
        if res_ct.returncode != 0:
            return {"ok": False, "error": f"commit-tree falló: {res_ct.stderr.strip()}"}
        commit_sha = res_ct.stdout.strip()

        pushed = False
        if push:
            res_push = _run_git(
                ["push", "--force", "origin", f"{commit_sha}:refs/heads/{MEDIA_CACHE_BRANCH}"],
                git_bin=git_exe,
            )
            if res_push.returncode != 0:
                return {
                    "ok": False,
                    "commit": commit_sha,
                    "error": f"push a {MEDIA_CACHE_BRANCH} falló: {res_push.stderr.strip()}",
                }
            pushed = True

        return {
            "ok": True,
            "pushed": pushed,
            "commit": commit_sha,
            "count": len(entradas_finales),
            "files": [p for p, _ in entradas_finales],
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Sincronizar MP3 limpios hacia la rama huérfana media-cache")
    parser.add_argument("--merge", action="store_true", help="Conservar audios remotos existentes hasta --max-cache")
    parser.add_argument("--max-cache", type=int, default=5, help="Máximo de audios en caché caliente (default: 5)")
    parser.add_argument("--no-push", action="store_true", help="Construir commit huérfano sin hacer push")
    parser.add_argument("files", nargs="*", help="Archivos MP3 específicos (si se omite, escanea data/meditaciones/yt_clean_*.mp3)")
    args = parser.parse_args()

    res = sincronizar_media_cache(
        archivos_mp3=args.files or None,
        conservar_remotos=args.merge,
        max_cache=args.max_cache,
        push=not args.no_push,
    )
    if res.get("ok"):
        estado = "push OK" if res.get("pushed") else (res.get("note") or "sin cambios")
        print(f"✅ [media-cache] {estado} ({res.get('count', 0)} audio(s)): {res.get('files', [])}")
    else:
        print(f"❌ [media-cache] Error: {res.get('error')}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
