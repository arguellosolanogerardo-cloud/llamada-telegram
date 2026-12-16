"""Módulo compartido para Captura de Momentos Virales con ventana retroactiva (Time-Shift).

Incluye:
- Validación HMAC-SHA256 de Telegram WebApp initData.
- Cálculo de ventana retroactiva [t_inicio, t_fin].
- Búfer circular (RingBufferAudioVivo) para micrófonos en vivo (solo administradores).
- Generación de captura visual (JPG) y recorte de clip MP4 con ffmpeg.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import wave
from collections import deque
from typing import Optional

from PIL import Image, ImageDraw, ImageFont


def obtener_ffmpeg_bin() -> Optional[str]:
    """Obtiene la ruta al binario de ffmpeg (sistema o imageio-ffmpeg)."""
    f_sys = shutil.which("ffmpeg")
    if f_sys and os.path.exists(f_sys) and os.path.getsize(f_sys) > 1000:
        return f_sys
    try:
        import imageio_ffmpeg

        f_img = imageio_ffmpeg.get_ffmpeg_exe()
        if f_img and os.path.exists(f_img):
            try:
                import stat

                os.chmod(f_img, os.stat(f_img).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            except Exception:
                pass
            return f_img
    except Exception:
        pass
    return None


def formatear_mm_ss(segundos: float) -> str:
    """Formatea segundos como MM:SS (o HH:MM:SS si supera 1 hora)."""
    s = max(0, int(round(float(segundos))))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{sec:02d}"
    return f"{m:02d}:{sec:02d}"


def calcular_ventana_retroactiva(
    t_fin: float,
    ventana_seg: float = 120.0,
    duracion_total: Optional[float] = None,
) -> tuple[float, float]:
    """Calcula el intervalo [t_inicio, t_fin] retrocediendo `ventana_seg` desde `t_fin`."""
    fin = max(0.0, float(t_fin))
    if duracion_total is not None and float(duracion_total) > 0:
        fin = min(fin, float(duracion_total))
    ventana = max(5.0, min(300.0, float(ventana_seg)))
    inicio = max(0.0, fin - ventana)
    return round(inicio, 2), round(fin, 2)


def validar_init_data_telegram(
    init_data: str,
    bot_token: str,
    max_age_sec: int = 86400,
) -> Optional[dict]:
    """Valida el initData de Telegram WebApp mediante HMAC-SHA256.

    Retorna el diccionario con los campos parseados (incluyendo `user` como dict)
    si la firma es válida y no expiró; en caso contrario retorna None.
    """
    if not init_data or not bot_token:
        return None
    try:
        pares = urllib.parse.parse_qsl(init_data, strict_parsing=True)
    except Exception:
        return None

    datos = dict(pares)
    hash_recibido = datos.pop("hash", None)
    if not hash_recibido:
        return None

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(datos.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    hash_esperado = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(hash_esperado, hash_recibido):
        return None

    if max_age_sec > 0:
        try:
            auth_date = int(datos.get("auth_date", "0"))
            if auth_date <= 0 or (time.time() - auth_date) > max_age_sec:
                return None
        except Exception:
            return None

    resultado = dict(datos)
    if "user" in resultado:
        try:
            resultado["user"] = json.loads(resultado["user"])
        except Exception:
            return None
    return resultado


class RingBufferAudioVivo:
    """Búfer circular thread-safe para los últimos N segundos de audio PCM en vivo."""

    def __init__(self, max_seconds: float = 180.0, sample_rate: int = 48000, channels: int = 2):
        self.max_seconds = max(10.0, float(max_seconds))
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self.bytes_per_sample = 2  # s16le
        self.bytes_per_sec = self.sample_rate * self.channels * self.bytes_per_sample
        self.max_bytes = int(self.max_seconds * self.bytes_per_sec)
        self._chunks: deque[bytes] = deque()
        self._total_bytes = 0
        self._lock = threading.Lock()

    def append(self, pcm_bytes: bytes) -> None:
        """Agrega un chunk PCM al búfer descartando los fragmentos más antiguos si excede max_bytes."""
        if not pcm_bytes:
            return
        frame_align = self.channels * self.bytes_per_sample
        with self._lock:
            if len(pcm_bytes) >= self.max_bytes:
                recorte = pcm_bytes[-self.max_bytes:]
                rem = len(recorte) % frame_align
                if rem:
                    recorte = recorte[rem:]
                self._chunks.clear()
                self._chunks.append(recorte)
                self._total_bytes = len(recorte)
                return
            self._chunks.append(pcm_bytes)
            self._total_bytes += len(pcm_bytes)
            while self._total_bytes > self.max_bytes and self._chunks:
                viejo = self._chunks.popleft()
                self._total_bytes -= len(viejo)

    def clear(self) -> None:
        with self._lock:
            self._chunks.clear()
            self._total_bytes = 0

    def duration_seconds(self) -> float:
        with self._lock:
            return self._total_bytes / float(self.bytes_per_sec) if self.bytes_per_sec > 0 else 0.0

    def export_wav(self, ruta_wav: str, last_seconds: float = 120.0) -> float:
        """Exporta los últimos `last_seconds` del búfer a un archivo WAV y retorna la duración real."""
        target_bytes = int(max(1.0, float(last_seconds)) * self.bytes_per_sec)
        frame_align = self.channels * self.bytes_per_sample
        target_bytes -= target_bytes % frame_align

        with self._lock:
            if self._total_bytes == 0:
                return 0.0
            raw = b"".join(self._chunks)

        if len(raw) > target_bytes:
            raw = raw[-target_bytes:]
        rem = len(raw) % frame_align
        if rem:
            raw = raw[rem:]

        if not raw:
            return 0.0

        os.makedirs(os.path.dirname(os.path.abspath(ruta_wav)), exist_ok=True)
        with wave.open(ruta_wav, "wb") as wf:
            wf.setnchannels(self.channels)
            wf.setsampwidth(self.bytes_per_sample)
            wf.setframerate(self.sample_rate)
            wf.writeframes(raw)

        return len(raw) / float(self.bytes_per_sec)


def _cargar_fuente(tamano: int, bold: bool = False) -> ImageFont.ImageFont:
    candidatos = (
        ["arialbd.ttf", "DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
        if bold
        else ["arial.ttf", "DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    )
    for ruta in candidatos:
        try:
            return ImageFont.truetype(ruta, tamano)
        except Exception:
            continue
    return ImageFont.load_default()


def generar_captura_momento(
    ruta_salida: str,
    titulo: str,
    maestro: str = "",
    t_inicio: float = 0.0,
    t_fin: float = 0.0,
    capturado_por: str = "",
    ruta_video: Optional[str] = None,
    modo: str = "reproduccion",
) -> Optional[str]:
    """Genera una captura visual JPG (1280x720) del momento viral con overlay informativo."""
    os.makedirs(os.path.dirname(os.path.abspath(ruta_salida)), exist_ok=True)
    base_img: Optional[Image.Image] = None

    # 1. Intentar extraer frame del video o imagen de carátula existente
    if ruta_video and os.path.exists(ruta_video):
        ext = os.path.splitext(ruta_video)[1].lower()
        if ext in (".jpg", ".jpeg", ".png", ".webp"):
            try:
                base_img = Image.open(ruta_video).convert("RGB").resize((1280, 720))
            except Exception:
                base_img = None
        elif ext in (".mp4", ".mkv", ".mov", ".webm"):
            fbin = obtener_ffmpeg_bin()
            if fbin:
                tmp_frame = ruta_salida + ".frame.jpg"
                try:
                    subprocess.run(
                        [fbin, "-y", "-ss", str(max(0.0, t_fin)), "-i", ruta_video, "-frames:v", "1", "-q:v", "2", tmp_frame],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=15,
                    )
                    if os.path.exists(tmp_frame) and os.path.getsize(tmp_frame) > 1000:
                        base_img = Image.open(tmp_frame).convert("RGB").resize((1280, 720))
                except Exception:
                    base_img = None
                finally:
                    if os.path.exists(tmp_frame):
                        try:
                            os.remove(tmp_frame)
                        except Exception:
                            pass

    # 2. Fallback a fondo oscuro estético si no hay carátula
    if base_img is None:
        base_img = Image.new("RGB", (1280, 720), (14, 18, 36))
        draw_bg = ImageDraw.Draw(base_img)
        for y in range(720):
            r = int(14 + (y / 720) * 18)
            g = int(18 + (y / 720) * 14)
            b = int(36 + (y / 720) * 38)
            draw_bg.line([(0, y), (1280, y)], fill=(r, g, b))

    # 3. Overlay semitransparente inferior con metadatos del momento
    overlay = Image.new("RGBA", base_img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    draw.rectangle([(0, 520), (1280, 720)], fill=(8, 12, 26, 205))
    draw.rectangle([(0, 520), (1280, 524)], fill=(57, 255, 20, 220))

    f_badge = _cargar_fuente(22, bold=True)
    f_titulo = _cargar_fuente(34, bold=True)
    f_sub = _cargar_fuente(24, bold=False)

    etiqueta = "🎙️ MOMENTO EN VIVO" if modo == "vivo" else "MENSAJE ESPECIAL DETECTADO"
    rango_txt = f"⏱️ {formatear_mm_ss(t_inicio)} → {formatear_mm_ss(t_fin)}"
    draw.text((40, 540), etiqueta, font=f_badge, fill=(57, 255, 20, 255))
    draw.text((960, 540), rango_txt, font=f_badge, fill=(255, 230, 120, 255))

    titulo_corto = (titulo or "Audio en Sala")[:62]
    draw.text((40, 580), titulo_corto, font=f_titulo, fill=(255, 255, 255, 255))

    sub_partes = []
    if maestro:
        sub_partes.append(f"👤 {maestro[:40]}")
    if capturado_por:
        sub_partes.append(f"📸 Capturado por {capturado_por[:30]}")
    draw.text((40, 636), "   •   ".join(sub_partes) or "Sala de Voz Telegram", font=f_sub, fill=(195, 210, 235, 255))

    final_img = Image.alpha_composite(base_img.convert("RGBA"), overlay).convert("RGB")
    final_img.save(ruta_salida, "JPEG", quality=90)
    return ruta_salida if os.path.exists(ruta_salida) else None


def _formatear_tiempo_ass(segundos: float) -> str:
    """Formatea segundos a H:MM:SS.cs para subtítulos ASS."""
    s = max(0.0, float(segundos))
    h = int(s // 3600)
    m = int((s % 3600) // 60)
    r = int(s % 60)
    cs = min(99, int((s - int(s)) * 100))
    return f"{h}:{m:02d}:{r:02d}.{cs:02d}"


def generar_subtitulos_ass(segments: list[dict], ruta_ass: str) -> Optional[str]:
    """Genera un archivo .ass con estilo karaoke en la franja inferior."""
    if not segments:
        return None
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1280",
        "PlayResY: 720",
        "WrapStyle: 0",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Karaoke,Arial,44,&H0066E0FF,&H00FFFFFF,&H00000000,&H96000000,-1,0,0,0,100,100,0,0,1,3,1,2,60,60,70,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    count = 0
    for seg in segments:
        clean = str(seg.get("text") or "").replace("\r", " ").replace("\n", " ").replace("{", "").replace("}", "").strip()
        if not clean:
            continue
        t_s = _formatear_tiempo_ass(float(seg.get("start", 0.0)))
        t_e = _formatear_tiempo_ass(float(seg.get("end", 0.0)))
        lines.append(f"Dialogue: 1,{t_s},{t_e},Karaoke,,0,0,0,,{clean}")
        count += 1
    if count == 0:
        return None
    os.makedirs(os.path.dirname(os.path.abspath(ruta_ass)), exist_ok=True)
    with open(ruta_ass, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return ruta_ass


def formatear_transcripcion_expandible(segments: list[dict], t_inicio: float) -> str:
    """Formatea los segmentos con [MM:SS] dentro de un blockquote expandible HTML para Telegram."""
    if not segments:
        return ""
    lineas = []
    for seg in segments:
        txt = str(seg.get("text") or "").strip()
        if not txt:
            continue
        marca = formatear_mm_ss(float(t_inicio) + float(seg.get("start", 0.0)))
        lineas.append(f"[{marca}] {html.escape(txt)}")
    if not lineas:
        return ""
    cuerpo = "\n".join(lineas)
    # Límite de mensaje de texto en Telegram: 4096 caracteres
    max_cuerpo = 3800
    if len(cuerpo) > max_cuerpo:
        cuerpo = cuerpo[: max_cuerpo - 3].rstrip() + "..."
    return f"📝 <b>Texto del clip</b> (toca para expandir):\n<blockquote expandable>{cuerpo}</blockquote>"


def _transcribir_con_gemini(fbin: str, ruta_audio: str, t_inicio: float, duracion: float) -> list[dict]:
    """Transcribe un tramo de audio usando Gemini 2.5 Flash (fallback cuando no hay faster-whisper local)."""
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not api_key:
        return []

    tmp_mp3 = None
    try:
        fd, tmp_mp3 = tempfile.mkstemp(suffix=".mp3", prefix="tr_gem_")
        os.close(fd)
        cmd_mp3 = [
            fbin, "-y", "-hide_banner", "-loglevel", "error",
            "-ss", str(max(0.0, float(t_inicio))),
            "-t", f"{duracion:.2f}",
            "-i", ruta_audio,
            "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k",
            tmp_mp3,
        ]
        res_mp3 = subprocess.run(cmd_mp3, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60)
        if res_mp3.returncode != 0 or not os.path.exists(tmp_mp3) or os.path.getsize(tmp_mp3) < 512:
            return []

        with open(tmp_mp3, "rb") as f_m:
            b64_audio = base64.b64encode(f_m.read()).decode("ascii")

        prompt = (
            "Transcribe este audio en español con marcas de tiempo precisas relativas al inicio del clip (0.0 segundos). "
            "Divide en frases cortas de 3 a 8 segundos ideales para subtítulos karaoke. "
            "Devuelve ÚNICAMENTE un arreglo JSON válido sin markdown ni explicaciones, con este formato exacto: "
            '[{"start": 0.0, "end": 4.2, "text": "frase transcrita"}]'
        )
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": prompt},
                        {"inline_data": {"mime_type": "audio/mp3", "data": b64_audio}},
                    ]
                }
            ],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }
        modelo_env = (os.environ.get("GEMINI_TRANSCRIBE_MODEL") or "").strip()
        modelos_candidatos = []
        for m in [modelo_env, "gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash"]:
            if m and m not in modelos_candidatos:
                modelos_candidatos.append(m)

        last_err = None
        for modelo in modelos_candidatos:
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent?key={api_key}"
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=90) as resp:
                    body = json.loads(resp.read().decode("utf-8"))

                txt = ""
                for cand in body.get("candidates") or []:
                    for part in (cand.get("content") or {}).get("parts") or []:
                        if part.get("text"):
                            txt += part["text"]
                txt = txt.strip()
                if txt.startswith("```"):
                    txt = txt.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
                data = json.loads(txt)
                if not isinstance(data, list):
                    continue
                salida = []
                for seg in data:
                    if not isinstance(seg, dict):
                        continue
                    t_seg = str(seg.get("text") or "").strip()
                    if not t_seg:
                        continue
                    st = max(0.0, float(seg.get("start", 0.0) or 0.0))
                    en = max(st + 0.3, min(duracion, float(seg.get("end", st + 3.0) or (st + 3.0))))
                    salida.append({"start": round(st, 2), "end": round(en, 2), "text": t_seg})
                if salida:
                    print(f"[captura_viral] Transcripción exitosa vía Gemini ({modelo}): {len(salida)} segmentos.")
                    return salida
            except Exception as e_m:
                last_err = e_m
                print(f"[captura_viral] Gemini ({modelo}) falló: {e_m}")
        if last_err:
            print(f"[captura_viral] Todos los modelos Gemini fallaron: {last_err}")
        return []
    except Exception as e_gem:
        print(f"[captura_viral] Nota transcribiendo con Gemini: {e_gem}")
        return []
    finally:
        if tmp_mp3 and os.path.exists(tmp_mp3):
            try:
                os.remove(tmp_mp3)
            except Exception:
                pass


_WHISPER_MODEL_CACHE = None


def _transcribir_con_faster_whisper_directo(fbin: str, ruta_audio: str, t_inicio: float, duracion: float) -> list[dict]:
    """Transcribe localmente en Python usando faster-whisper (funciona en Linux/GitHub Actions y Windows)."""
    global _WHISPER_MODEL_CACHE
    try:
        from faster_whisper import WhisperModel
    except Exception:
        return []

    tmp_wav = None
    try:
        fd, tmp_wav = tempfile.mkstemp(suffix=".wav", prefix="tr_fw_")
        os.close(fd)
        cmd_ext = [
            fbin, "-y", "-hide_banner", "-loglevel", "error",
            "-ss", str(max(0.0, float(t_inicio))),
            "-t", f"{duracion:.2f}",
            "-i", ruta_audio,
            "-vn", "-ac", "1", "-ar", "16000",
            tmp_wav,
        ]
        res_ext = subprocess.run(cmd_ext, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60)
        if res_ext.returncode != 0 or not os.path.exists(tmp_wav) or os.path.getsize(tmp_wav) < 1024:
            return []

        if _WHISPER_MODEL_CACHE is None:
            model_name = (os.environ.get("WHISPER_MODEL") or "base").strip() or "base"
            _WHISPER_MODEL_CACHE = WhisperModel(model_name, device="cpu", compute_type="int8")

        segments_iter, _ = _WHISPER_MODEL_CACHE.transcribe(
            tmp_wav,
            language="es",
            vad_filter=True,
            beam_size=1,
        )
        salida = []
        for seg in segments_iter:
            txt = (getattr(seg, "text", "") or "").strip()
            if not txt:
                continue
            st = max(0.0, float(getattr(seg, "start", 0.0) or 0.0))
            en = max(st + 0.3, min(duracion, float(getattr(seg, "end", st + 3.0) or (st + 3.0))))
            salida.append({"start": round(st, 2), "end": round(en, 2), "text": txt})
        if salida:
            print(f"[captura_viral] Transcripción exitosa vía faster-whisper local: {len(salida)} segmentos.")
        return salida
    except Exception as e_fw:
        print(f"[captura_viral] faster-whisper directo falló: {e_fw}")
        return []
    finally:
        if tmp_wav and os.path.exists(tmp_wav):
            try:
                os.remove(tmp_wav)
            except Exception:
                pass


def transcribir_tramo_audio(
    ruta_audio: str,
    t_inicio: float,
    t_fin: float,
) -> list[dict]:
    """Extrae el tramo [t_inicio, t_fin] y lo transcribe con cadena robusta:
    1) Script externo Windows (si existe) -> 2) faster-whisper local Python -> 3) Gemini multi-modelo.
    """
    if not ruta_audio or not os.path.exists(ruta_audio):
        return []
    fbin = obtener_ffmpeg_bin()
    if not fbin:
        return []

    duracion = max(1.0, float(t_fin) - float(t_inicio))
    script_whisper = os.environ.get(
        "WHISPER_SCRIPT_PATH",
        r"C:\RADIO3LAVOZDELAMOR999FM\scripts\transcribe_clip.py",
    )
    if os.path.exists(script_whisper):
        py_whisper = os.environ.get(
            "WHISPER_PYTHON_BIN",
            r"C:\RADIO3LAVOZDELAMOR999FM\.venv-whisper\Scripts\python.exe",
        )
        if not os.path.exists(py_whisper):
            py_whisper = sys.executable

        tmp_wav = None
        try:
            fd, tmp_wav = tempfile.mkstemp(suffix=".wav", prefix="tr_clip_")
            os.close(fd)
            cmd_ext = [
                fbin, "-y", "-hide_banner", "-loglevel", "error",
                "-ss", str(max(0.0, float(t_inicio))),
                "-t", f"{duracion:.2f}",
                "-i", ruta_audio,
                "-vn", "-ac", "1", "-ar", "16000",
                tmp_wav,
            ]
            res_ext = subprocess.run(cmd_ext, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60)
            if res_ext.returncode == 0 and os.path.exists(tmp_wav) and os.path.getsize(tmp_wav) >= 1024:
                res_tr = subprocess.run(
                    [py_whisper, script_whisper, tmp_wav],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=180,
                )
                if res_tr.returncode == 0:
                    for line in reversed((res_tr.stdout or "").splitlines()):
                        s = line.strip()
                        if s.startswith("["):
                            data = json.loads(s)
                            if isinstance(data, list) and data:
                                return data
                            break
        except Exception as e_wh:
            print(f"[captura_viral] Nota transcribiendo con faster-whisper: {e_wh}")
        finally:
            if tmp_wav and os.path.exists(tmp_wav):
                try:
                    os.remove(tmp_wav)
                except Exception:
                    pass

    # Nivel 2: faster-whisper directo en Python (sin depender de API ni rutas Windows)
    segs_fw = _transcribir_con_faster_whisper_directo(fbin, ruta_audio, t_inicio, duracion)
    if segs_fw:
        return segs_fw

    # Nivel 3: Respaldo en la nube vía Gemini multi-modelo
    return _transcribir_con_gemini(fbin, ruta_audio, t_inicio, duracion)


def _construir_cmd_recorte(
    fbin: str,
    ruta_audio: str,
    t_inicio: float,
    duracion: float,
    ruta_salida: str,
    visual_src: Optional[str],
    ass_filter: str,
) -> list[str]:
    cmd = [fbin, "-y", "-hide_banner", "-loglevel", "error"]
    if visual_src and os.path.exists(visual_src):
        ext = os.path.splitext(visual_src)[1].lower()
        if ext in (".jpg", ".jpeg", ".png", ".webp"):
            cmd.extend(["-loop", "1", "-i", visual_src])
        else:
            # IMPORTANTE: NO usar -ss antes de -i en un video de carátula corto en bucle,
            # porque buscar más allá de su duración produce 0 frames y falla el recorte.
            cmd.extend(["-stream_loop", "-1", "-i", visual_src])
        cmd.extend(["-ss", str(max(0.0, t_inicio)), "-i", ruta_audio])
        cmd.extend(
            [
                "-t",
                f"{duracion:.2f}",
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-vf",
                f"scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,format=yuv420p{ass_filter}",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "26",
                "-r",
                "15",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-movflags",
                "+faststart",
                "-shortest",
                ruta_salida,
            ]
        )
    else:
        cmd.extend(["-f", "lavfi", "-i", "color=c=0x0e1224:s=1280x720:r=15"])
        cmd.extend(["-ss", str(max(0.0, t_inicio)), "-i", ruta_audio])
        cmd.extend(
            [
                "-t",
                f"{duracion:.2f}",
                *(["-vf", ass_filter.lstrip(",")] if ass_filter else []),
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "28",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                "-shortest",
                ruta_salida,
            ]
        )
    return cmd


def recortar_clip_retroactivo(
    ruta_audio: str,
    t_inicio: float,
    t_fin: float,
    ruta_salida: str,
    ruta_video: Optional[str] = None,
    ruta_imagen_fallback: Optional[str] = None,
    ruta_ass: Optional[str] = None,
) -> Optional[str]:
    """Recorta con ffmpeg un clip MP4 del intervalo [t_inicio, t_fin] listo para Telegram/WhatsApp."""
    if not ruta_audio or not os.path.exists(ruta_audio):
        return None
    fbin = obtener_ffmpeg_bin()
    if not fbin:
        return None

    duracion = max(1.0, float(t_fin) - float(t_inicio))
    os.makedirs(os.path.dirname(os.path.abspath(ruta_salida)), exist_ok=True)

    visual_src = ruta_video if (ruta_video and os.path.exists(ruta_video)) else ruta_imagen_fallback
    ass_filter = ""
    if ruta_ass and os.path.exists(ruta_ass):
        ass_esc = ruta_ass.replace("\\", "/")
        if len(ass_esc) >= 2 and ass_esc[1] == ":":
            ass_esc = ass_esc[0] + "\\:" + ass_esc[2:]
        ass_filter = f",ass='{ass_esc}'"

    intentos = [(visual_src, ass_filter)]
    if ass_filter:
        intentos.append((visual_src, ""))
    if visual_src:
        intentos.append((None, ""))

    for idx, (v_src, a_flt) in enumerate(intentos, start=1):
        cmd = _construir_cmd_recorte(fbin, ruta_audio, t_inicio, duracion, ruta_salida, v_src, a_flt)
        try:
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=180)
            if res.returncode == 0 and os.path.exists(ruta_salida) and os.path.getsize(ruta_salida) > 10000:
                return ruta_salida
            err_txt = (res.stderr or b"").decode("utf-8", errors="replace").strip()[-300:]
            print(f"[captura_viral] FFmpeg intento {idx}/{len(intentos)} falló (rc={res.returncode}): {err_txt}")
        except Exception as e_ff:
            print(f"[captura_viral] Excepción FFmpeg intento {idx}/{len(intentos)}: {e_ff}")
    return None
