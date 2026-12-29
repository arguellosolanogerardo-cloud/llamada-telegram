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
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
import wave
from collections import deque
from typing import Optional

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # Permite usar funciones de transcripción/audio en entornos mínimos sin Pillow
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]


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


def calcular_ventana_menos2_mas1(
    t_ref: float,
    pre_seg: float = 120.0,
    post_seg: float = 60.0,
    duracion_total: Optional[float] = None,
) -> tuple[float, float]:
    """Calcula el intervalo [t_inicio, t_fin] con ventana [-pre_seg, +post_seg] (-2 min / +1 min)."""
    ref = max(0.0, float(t_ref))
    pre = max(0.0, min(300.0, float(pre_seg)))
    post = max(0.0, min(180.0, float(post_seg)))
    if duracion_total is not None and float(duracion_total) > 0:
        dur = float(duracion_total)
        ref = min(ref, dur)
        fin = min(dur, ref + post)
    else:
        fin = ref + post
    inicio = max(0.0, ref - pre)
    if fin - inicio < 1.0:
        fin = inicio + 1.0
        if duracion_total is not None and float(duracion_total) > 1.0 and fin > float(duracion_total):
            fin = float(duracion_total)
            inicio = max(0.0, fin - 1.0)
    return round(inicio, 2), round(fin, 2)


def resolver_ventana_captura_job(
    job: dict,
    t_ref: float,
    duracion_total: Optional[float] = None,
    pre_default: float = 120.0,
    post_default: float = 60.0,
) -> tuple[float, float]:
    """Resuelve [t_inicio, t_fin] para un job de captura en modo reproducción.

    - Si el job trae un recorte manual explícito (`t_inicio` y `t_fin` desde el editor WebApp),
      se respeta ese intervalo acotado a la pista y a un máximo de 300s.
    - En cualquier otro caso (botón rojo de captura, incluso si Render envía un payload legado
      sin `pre_seg`/`post_seg` y con `ventana_seg=120`), siempre aplica la ventana [-2 min / +1 min]
      (3 minutos totales a partir del instante en que se oprime el botón).
    """
    t_ini_job = job.get("t_inicio")
    t_fin_job = job.get("t_fin")
    if t_ini_job is not None and t_fin_job is not None and float(t_fin_job) > float(t_ini_job):
        t_ini = max(0.0, float(t_ini_job))
        t_fin = float(t_fin_job)
        if duracion_total is not None and float(duracion_total) > 0:
            t_fin = min(float(duracion_total), t_fin)
        if t_fin - t_ini > 300.0:
            t_ini = t_fin - 300.0
        if t_fin - t_ini >= 1.0:
            return round(t_ini, 2), round(t_fin, 2)

    pre_raw = job.get("pre_seg")
    post_raw = job.get("post_seg")
    pre_s = float(pre_raw) if pre_raw is not None else float(pre_default)
    post_s = float(post_raw) if post_raw is not None else float(post_default)
    return calcular_ventana_menos2_mas1(t_ref, pre_s, post_s, duracion_total)


def resolver_parametros_captura_vivo(
    job: dict,
    pre_default: float = 120.0,
    post_default: float = 60.0,
) -> tuple[float, float]:
    """Resuelve `(espera_post_seg, seg_exportar)` para captura en vivo [-2 min / +1 min].

    Siempre garantiza por defecto +60s hacia adelante y 180s (3 min) totales de exportación,
    incluso si el payload proviene de una instancia de Render sin `pre_seg`/`post_seg`.
    """
    pre_raw = job.get("pre_seg")
    post_raw = job.get("post_seg")
    pre_s = max(0.0, min(300.0, float(pre_raw) if pre_raw is not None else float(pre_default)))
    post_s = max(0.0, min(60.0, float(post_raw) if post_raw is not None else float(post_default)))
    seg_exportar = min(180.0, max(5.0, pre_s + post_s))
    return round(post_s, 2), round(seg_exportar, 2)


def generar_nombre_archivo_mp3(titulo: str, t_inicio: float = 0.0) -> str:
    """Genera un nombre de archivo .mp3 limpio y legible para Telegram."""
    texto = unicodedata.normalize("NFKD", str(titulo or "Momento_Especial"))
    ascii_limpio = "".join(c for c in texto if not unicodedata.combining(c))
    base = re.sub(r"[^A-Za-z0-9]+", "_", ascii_limpio).strip("_")[:52] or "Momento_Especial"
    marca = formatear_mm_ss(t_inicio).replace(":", "-")
    return f"{base}_{marca}.mp3"


MAX_TELEGRAM_BOT_BYTES = 48 * 1024 * 1024


def recortar_caption_telegram(caption: str, max_len: int = 1000) -> str:
    """Recorta un caption de Telegram de forma segura para evitar CAPTION_TOO_LONG (límite 1024)."""
    limpio = str(caption or "").strip()
    limite = max(16, int(max_len))
    if len(limpio) <= limite:
        return limpio
    corte = max(1, limite - 1)
    esp = limpio.rfind(" ", int(corte * 0.6), corte)
    if esp > 0:
        corte = esp
    return limpio[:corte].rstrip() + "…"


def construir_markup_compartir(titulo: str, rango_str: str) -> dict:
    """Construye los botones inline de compartir con URL compacta y segura para Telegram."""
    titulo_limpio = re.sub(r"[\x00-\x1f\x7f]+", " ", str(titulo or "Momento Especial"))
    titulo_limpio = re.sub(r"\s+", " ", titulo_limpio).strip()
    if len(titulo_limpio) > 72:
        titulo_limpio = titulo_limpio[:71].rstrip() + "…"
    rango_limpio = re.sub(r"\s+", " ", str(rango_str or "")).strip()[:32]
    resumen = f"Momento viral: {titulo_limpio}" + (f" ({rango_limpio})" if rango_limpio else "")
    texto_share = urllib.parse.quote(resumen, safe="")
    return {
        "inline_keyboard": [
            [
                {"text": "💬 Compartir en WhatsApp", "url": f"https://wa.me/?text={texto_share}"},
                {"text": "✈️ Reenviar en Telegram", "url": f"https://t.me/share/url?url=https://t.me&text={texto_share}"},
            ]
        ]
    }


def comprimir_mp4_para_telegram(
    ruta_mp4: str,
    max_bytes: int = MAX_TELEGRAM_BOT_BYTES,
) -> Optional[str]:
    """Comprime un MP4 si supera `max_bytes` para cumplir el límite de subida de Bot API."""
    if not ruta_mp4 or not os.path.exists(ruta_mp4):
        return None
    tam_actual = os.path.getsize(ruta_mp4)
    if tam_actual <= max_bytes:
        return ruta_mp4
    fbin = obtener_ffmpeg_bin()
    if not fbin:
        return None

    tmp_out = f"{ruta_mp4}.tgopt.mp4"
    cmd = [
        fbin, "-y", "-hide_banner", "-loglevel", "error",
        "-i", ruta_mp4,
        "-vf", "scale=854:480:force_original_aspect_ratio=decrease,pad=854:480:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "32", "-r", "12",
        "-c:a", "aac", "-b:a", "96k",
        "-movflags", "+faststart",
        tmp_out,
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=180)
        if res.returncode == 0 and os.path.exists(tmp_out):
            tam_nuevo = os.path.getsize(tmp_out)
            if 10000 < tam_nuevo < tam_actual:
                shutil.move(tmp_out, ruta_mp4)
                print(
                    f"[captura_viral] MP4 recomprimido para Telegram: "
                    f"{tam_actual / (1024 * 1024):.1f}MB -> {tam_nuevo / (1024 * 1024):.1f}MB"
                )
            else:
                os.remove(tmp_out)
        elif os.path.exists(tmp_out):
            os.remove(tmp_out)
    except Exception as e_cmp:
        print(f"[captura_viral] Nota recomprimiendo MP4 para Telegram: {e_cmp}")
        if os.path.exists(tmp_out):
            try:
                os.remove(tmp_out)
            except Exception:
                pass

    return ruta_mp4 if (os.path.exists(ruta_mp4) and os.path.getsize(ruta_mp4) <= max_bytes) else None


def recortar_audio_mp3(
    ruta_audio: str,
    t_inicio: float,
    t_fin: float,
    ruta_salida: str,
) -> Optional[str]:
    """Recorta el tramo [t_inicio, t_fin] a un archivo .MP3 limpio (128 kbps, 44.1 kHz, estéreo)."""
    if not ruta_audio or not os.path.exists(ruta_audio):
        return None
    fbin = obtener_ffmpeg_bin()
    if not fbin:
        return None

    duracion = max(1.0, float(t_fin) - float(t_inicio))
    os.makedirs(os.path.dirname(os.path.abspath(ruta_salida)), exist_ok=True)

    intentos_cmd = [
        [
            fbin, "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{max(0.0, float(t_inicio)):.3f}",
            "-t", f"{duracion:.2f}",
            "-i", ruta_audio,
            "-vn", "-c:a", "libmp3lame", "-b:a", "128k", "-ar", "44100", "-ac", "2",
            "-f", "mp3",
            ruta_salida,
        ],
    ]
    if os.path.splitext(ruta_audio)[1].lower() == ".mp3":
        intentos_cmd.append([
            fbin, "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{max(0.0, float(t_inicio)):.3f}",
            "-t", f"{duracion:.2f}",
            "-i", ruta_audio,
            "-vn", "-c:a", "copy",
            "-f", "mp3",
            ruta_salida,
        ])

    for cmd in intentos_cmd:
        try:
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=90)
            if res.returncode == 0 and os.path.exists(ruta_salida) and os.path.getsize(ruta_salida) > 1024:
                return ruta_salida
        except Exception as e_mp3:
            print(f"[captura_viral] Nota recortando MP3: {e_mp3}")
    return None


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


def _dividir_segmentos_karaoke(segments: list[dict], max_palabras: int = 8) -> list[dict]:
    """Divide segmentos largos en frases cortas ideales para subtítulos karaoke."""
    salida: list[dict] = []
    for seg in segments or []:
        txt = str(seg.get("text") or "").strip()
        if not txt:
            continue
        st = max(0.0, float(seg.get("start", 0.0) or 0.0))
        en = max(st + 0.3, float(seg.get("end", st + 3.0) or (st + 3.0)))
        words = seg.get("words")
        if isinstance(words, list) and words:
            clean_words = []
            for w in words:
                if not isinstance(w, dict):
                    continue
                wt = str(w.get("word") or w.get("text") or "").strip()
                if not wt:
                    continue
                ws = max(0.0, float(w.get("start", st) or st))
                we = max(ws + 0.05, float(w.get("end", ws + 0.25) or (ws + 0.25)))
                clean_words.append({"word": wt, "start": round(ws, 2), "end": round(we, 2)})
            if clean_words:
                for i in range(0, len(clean_words), max_palabras):
                    chunk = clean_words[i : i + max_palabras]
                    salida.append({
                        "start": chunk[0]["start"],
                        "end": max(chunk[0]["start"] + 0.3, chunk[-1]["end"]),
                        "text": " ".join(c["word"] for c in chunk),
                        "words": chunk,
                    })
                continue

        partes = txt.split()
        if len(partes) <= max_palabras:
            salida.append({"start": round(st, 2), "end": round(en, 2), "text": txt})
        else:
            total_chars = max(1, sum(len(p) for p in partes))
            cursor = st
            dur_total = max(0.3, en - st)
            for i in range(0, len(partes), max_palabras):
                chunk = partes[i : i + max_palabras]
                chunk_chars = max(1, sum(len(p) for p in chunk))
                chunk_dur = dur_total * (chunk_chars / total_chars)
                c_end = min(en, cursor + max(0.3, chunk_dur))
                salida.append({
                    "start": round(cursor, 2),
                    "end": round(max(cursor + 0.3, c_end), 2),
                    "text": " ".join(chunk),
                })
                cursor = c_end
    return salida


def _construir_texto_karaoke_ass(seg: dict) -> str:
    """Construye el texto ASS con etiquetas \\kf palabra por palabra para efecto karaoke real."""
    clean = (
        str(seg.get("text") or "")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("{", "")
        .replace("}", "")
        .strip()
    )
    if not clean:
        return ""

    st = max(0.0, float(seg.get("start", 0.0) or 0.0))
    en = max(st + 0.3, float(seg.get("end", st + 3.0) or (st + 3.0)))
    words = seg.get("words")

    if isinstance(words, list) and words:
        partes_k = []
        for w in words:
            wt = (
                str(w.get("word") or w.get("text") or "")
                .replace("\r", "")
                .replace("\n", "")
                .replace("{", "")
                .replace("}", "")
                .strip()
            )
            if not wt:
                continue
            ws = float(w.get("start", st) or st)
            we = float(w.get("end", ws + 0.25) or (ws + 0.25))
            cs = max(8, int(round(max(0.08, we - ws) * 100)))
            partes_k.append(f"{{\\kf{cs}}}{wt}")
        if partes_k:
            return " ".join(partes_k)

    # Distribución proporcional por longitud de palabra cuando no hay timestamps por palabra
    palabras = clean.split()
    total_cs = max(30, int(round((en - st) * 100)))
    total_chars = max(1, sum(len(p) for p in palabras))
    partes_k = []
    for p in palabras:
        cs = max(8, int(round(total_cs * (len(p) / total_chars))))
        partes_k.append(f"{{\\kf{cs}}}{p}")
    return " ".join(partes_k)


def generar_subtitulos_ass(segments: list[dict], ruta_ass: str) -> Optional[str]:
    """Genera un archivo .ass con efecto karaoke real (\\kf) en zona segura inferior."""
    if not segments:
        return None
    segs_karaoke = _dividir_segmentos_karaoke(segments, max_palabras=8)
    if not segs_karaoke:
        return None

    fuente_ass = "Arial" if os.name == "nt" else "DejaVu Sans"
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1280",
        "PlayResY: 720",
        "WrapStyle: 0",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Karaoke,{fuente_ass},38,&H0000F2FF,&H00FFFFFF,&H00000000,&HB8000000,-1,0,0,0,100,100,0,0,3,9,0,2,56,56,174,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    count = 0
    for seg in segs_karaoke:
        karaoke_txt = _construir_texto_karaoke_ass(seg)
        if not karaoke_txt:
            continue
        t_s = _formatear_tiempo_ass(float(seg.get("start", 0.0)))
        t_e = _formatear_tiempo_ass(float(seg.get("end", 0.0)))
        lines.append(f"Dialogue: 1,{t_s},{t_e},Karaoke,,0,0,0,,{karaoke_txt}")
        count += 1
    if count == 0:
        return None
    os.makedirs(os.path.dirname(os.path.abspath(ruta_ass)), exist_ok=True)
    with open(ruta_ass, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return ruta_ass


def compactar_segmentos_transcripcion(
    segments: list[dict],
    t_inicio: float,
    max_bloque_seg: float = 18.0,
    max_bloque_chars: int = 240,
) -> list[str]:
    """Agrupa fragmentos cortos de karaoke (1-3s) en bloques legibles con [MM:SS]
    para que clips largos quepan completos en una sola ventana expandible de Telegram."""
    if not segments:
        return []
    bloques = []
    bloque_inicio = None
    bloque_partes = []
    bloque_len = 0

    def _vaciar():
        nonlocal bloque_inicio, bloque_partes, bloque_len
        if bloque_inicio is None or not bloque_partes:
            return
        marca = formatear_mm_ss(bloque_inicio)
        bloques.append(f"[{marca}] {' '.join(bloque_partes)}")
        bloque_inicio = None
        bloque_partes = []
        bloque_len = 0

    for seg in segments:
        txt = " ".join(str(seg.get("text") or "").split())
        if not txt:
            continue
        abs_start = max(0.0, float(t_inicio) + float(seg.get("start", 0.0)))
        if bloque_inicio is None:
            bloque_inicio = abs_start
            bloque_partes = [txt]
            bloque_len = len(txt)
            continue
        if (abs_start - bloque_inicio) >= max_bloque_seg or (bloque_len + 1 + len(txt)) > max_bloque_chars:
            _vaciar()
            bloque_inicio = abs_start
            bloque_partes = [txt]
            bloque_len = len(txt)
        else:
            bloque_partes.append(txt)
            bloque_len += 1 + len(txt)

    _vaciar()
    return bloques


def formatear_transcripcion_expandible(segments: list[dict], t_inicio: float) -> str:
    """Formatea los segmentos agrupados con [MM:SS] dentro de UNA sola caja expandible HTML para Telegram."""
    lineas_raw = compactar_segmentos_transcripcion(segments, t_inicio)
    if not lineas_raw:
        return ""
    cuerpo_plano = "\n".join(lineas_raw)
    # Límite de texto visible en 1 solo mensaje de Telegram: 4096 caracteres
    max_cuerpo = 3900
    if len(cuerpo_plano) > max_cuerpo:
        corte = cuerpo_plano.rfind("\n", 0, max_cuerpo - 1)
        if corte < int(max_cuerpo * 0.6):
            sp = cuerpo_plano.rfind(" ", 0, max_cuerpo - 1)
            corte = sp if sp > int(max_cuerpo * 0.6) else (max_cuerpo - 1)
        cuerpo_plano = cuerpo_plano[:corte].rstrip() + "…"
    cuerpo = html.escape(cuerpo_plano)
    return f"📝 <b>Texto del clip</b> (toca para expandir):\n<blockquote expandable>{cuerpo}</blockquote>"


def _transcribir_con_gemini(fbin: str, ruta_audio: str, t_inicio: float, duracion: float) -> list[dict]:
    """Transcribe un tramo de audio usando Gemini Flash (fallback cuando no hay faster-whisper local)."""
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip().strip('"').strip("'")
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
                        {"inline_data": {"mime_type": "audio/mpeg", "data": b64_audio}},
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
        for m in [modelo_env, "gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"]:
            if m and m not in modelos_candidatos:
                modelos_candidatos.append(m)

        # Descubrimiento dinámico de modelos flash disponibles si los hardcoded fallaran
        def _descubrir_modelos_gemini() -> list[str]:
            encontrados: list[str] = []
            try:
                url_ls = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
                req_ls = urllib.request.Request(url_ls, headers={"User-Agent": "TobySalaBot/1.0"}, method="GET")
                with urllib.request.urlopen(req_ls, timeout=15) as r_ls:
                    data_ls = json.loads(r_ls.read().decode("utf-8"))
                for item in data_ls.get("models") or []:
                    if not isinstance(item, dict):
                        continue
                    methods = item.get("supportedGenerationMethods") or []
                    if "generateContent" not in methods:
                        continue
                    nombre = str(item.get("name") or "").replace("models/", "").strip()
                    low = nombre.lower()
                    if nombre and ("flash" in low or "pro" in low) and not any(x in low for x in ("tts", "image", "embedding", "vision", "aqa")):
                        if nombre not in encontrados:
                            encontrados.append(nombre)
            except Exception as e_ls:
                print(f"[captura_viral] Nota listando modelos Gemini: {e_ls}")
            return encontrados

        descubiertos_agregados = False
        last_err = None
        idx_m = 0
        while idx_m < len(modelos_candidatos):
            modelo = modelos_candidatos[idx_m]
            idx_m += 1
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent?key={api_key}"
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json", "User-Agent": "TobySalaBot/1.0"},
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
                try:
                    data = json.loads(txt)
                except Exception:
                    ini_arr = txt.find("[")
                    fin_arr = txt.rfind("]")
                    if ini_arr != -1 and fin_arr > ini_arr:
                        data = json.loads(txt[ini_arr : fin_arr + 1])
                    else:
                        continue
                if isinstance(data, dict):
                    for key_cand in ("segments", "transcripcion", "transcription", "subtitles", "items", "data"):
                        if isinstance(data.get(key_cand), list):
                            data = data[key_cand]
                            break
                    else:
                        for v in data.values():
                            if isinstance(v, list):
                                data = v
                                break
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
                if not descubiertos_agregados:
                    descubiertos_agregados = True
                    for m_dyn in _descubrir_modelos_gemini():
                        if m_dyn not in modelos_candidatos:
                            modelos_candidatos.append(m_dyn)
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
_CUDA_DISPONIBLE_CACHE: Optional[bool] = None
_NVENC_DISPONIBLE_CACHE: dict[str, bool] = {}


def _detectar_gpu_cuda() -> bool:
    """Detecta si hay una GPU NVIDIA CUDA operativa (p. ej. RTX 3060 Ti) de forma segura."""
    global _CUDA_DISPONIBLE_CACHE
    if _CUDA_DISPONIBLE_CACHE is not None:
        return _CUDA_DISPONIBLE_CACHE
    if (os.environ.get("FORCE_CPU") or "").strip().lower() in ("1", "true", "yes"):
        _CUDA_DISPONIBLE_CACHE = False
        return False
    try:
        import ctranslate2
        if hasattr(ctranslate2, "get_cuda_device_count") and ctranslate2.get_cuda_device_count() > 0:
            _CUDA_DISPONIBLE_CACHE = True
            return True
    except Exception:
        pass
    try:
        smi = shutil.which("nvidia-smi")
        if smi:
            r = subprocess.run(
                [smi, "--query-gpu=name", "--format=csv,noheader"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=5,
            )
            if r.returncode == 0 and (r.stdout or "").strip():
                gpu_name = r.stdout.strip().splitlines()[0].strip()
                print(f"[captura_viral] GPU NVIDIA detectada: {gpu_name}")
                _CUDA_DISPONIBLE_CACHE = True
                return True
    except Exception:
        pass
    _CUDA_DISPONIBLE_CACHE = False
    return False


def _soporta_nvenc(fbin: str) -> bool:
    """Verifica si FFmpeg soporta codificación por hardware h264_nvenc y hay GPU NVIDIA."""
    if not fbin:
        return False
    if fbin in _NVENC_DISPONIBLE_CACHE:
        return _NVENC_DISPONIBLE_CACHE[fbin]
    if not _detectar_gpu_cuda():
        _NVENC_DISPONIBLE_CACHE[fbin] = False
        return False
    try:
        r = subprocess.run(
            [fbin, "-hide_banner", "-encoders"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
        )
        ok = r.returncode == 0 and "h264_nvenc" in (r.stdout or "")
        _NVENC_DISPONIBLE_CACHE[fbin] = ok
        return ok
    except Exception:
        _NVENC_DISPONIBLE_CACHE[fbin] = False
        return False


def _add_nvidia_dll_dirs() -> None:
    """En Windows, ctranslate2 necesita cublas/cudnn de los paquetes pip nvidia-*."""
    if os.name != "nt":
        return
    for base in sys.path:
        nvidia = os.path.join(base, "nvidia")
        if not os.path.isdir(nvidia):
            continue
        for pkg in os.listdir(nvidia):
            bin_dir = os.path.join(nvidia, pkg, "bin")
            if os.path.isdir(bin_dir):
                try:
                    os.add_dll_directory(bin_dir)
                except Exception:
                    pass
                os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")


def _cargar_wav_float32_mono(ruta_wav: str):
    """Lee un WAV PCM 16-bit 16kHz mono a numpy float32 [-1, 1] sin depender de PyAV (av.open)."""
    import numpy as np

    with wave.open(ruta_wav, "rb") as wf:
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)
    if not raw:
        return None
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def _extraer_pcm_float32_mono(fbin: str, ruta_audio: str, t_inicio: float, duracion: float):
    """Extrae audio PCM s16le 16kHz mono directo desde FFmpeg a numpy float32 [-1, 1],
    sin depender de PyAV (av.open) ni de cabeceras WAV extendidas."""
    import numpy as np

    cmd_pcm = [
        fbin, "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{max(0.0, float(t_inicio)):.3f}",
        "-t", f"{duracion:.2f}",
        "-i", ruta_audio,
        "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-acodec", "pcm_s16le",
        "pipe:1",
    ]
    res_pcm = subprocess.run(cmd_pcm, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    raw = res_pcm.stdout or b""
    if res_pcm.returncode == 0 and len(raw) >= 1600:
        if len(raw) % 2:
            raw = raw[:-1]
        return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    return None


def _transcribir_con_faster_whisper_directo(fbin: str, ruta_audio: str, t_inicio: float, duracion: float) -> list[dict]:
    """Transcribe localmente en Python usando faster-whisper (funciona en Linux/GitHub Actions y Windows)."""
    global _WHISPER_MODEL_CACHE
    _add_nvidia_dll_dirs()
    try:
        from faster_whisper import WhisperModel
    except Exception as e_imp:
        print(f"[captura_viral] faster-whisper no disponible en este entorno: {e_imp}")
        return []

    tmp_wav = None
    try:
        audio_input = None
        try:
            audio_input = _extraer_pcm_float32_mono(fbin, ruta_audio, t_inicio, duracion)
        except Exception as e_pcm:
            print(f"[captura_viral] Nota extrayendo PCM directo ({e_pcm}); usando WAV bitexact...")

        if audio_input is None:
            fd, tmp_wav = tempfile.mkstemp(suffix=".wav", prefix="tr_fw_")
            os.close(fd)
            cmd_ext = [
                fbin, "-y", "-hide_banner", "-loglevel", "error",
                "-ss", f"{max(0.0, float(t_inicio)):.3f}",
                "-t", f"{duracion:.2f}",
                "-i", ruta_audio,
                "-vn", "-bitexact", "-ac", "1", "-ar", "16000", "-acodec", "pcm_s16le",
                tmp_wav,
            ]
            res_ext = subprocess.run(cmd_ext, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60)
            if res_ext.returncode != 0 or not os.path.exists(tmp_wav) or os.path.getsize(tmp_wav) < 1024:
                return []
            try:
                audio_input = _cargar_wav_float32_mono(tmp_wav)
                if audio_input is None or len(audio_input) < 800:
                    return []
            except Exception as e_np:
                print(f"[captura_viral] Nota leyendo WAV con numpy ({e_np}); usando ruta directa...")
                audio_input = tmp_wav

        if _WHISPER_MODEL_CACHE is None:
            model_pref = (os.environ.get("WHISPER_MODEL") or "base").strip() or "base"
            modelos_fw = [model_pref] if model_pref == "tiny" else [model_pref, "tiny"]
            perfiles_hw = (
                [("cuda", "float16"), ("cuda", "int8_float16"), ("cpu", "int8"), ("cpu", "float32")]
                if _detectar_gpu_cuda()
                else [("cpu", "int8"), ("cpu", "float32")]
            )
            for m_fw in modelos_fw:
                for dev, c_type in perfiles_hw:
                    try:
                        _WHISPER_MODEL_CACHE = WhisperModel(m_fw, device=dev, compute_type=c_type)
                        print(f"[captura_viral] Modelo faster-whisper cargado: {m_fw} ({dev}/{c_type})")
                        break
                    except Exception as e_load:
                        print(f"[captura_viral] No se pudo cargar faster-whisper {m_fw}/{dev}/{c_type}: {e_load}")
                if _WHISPER_MODEL_CACHE is not None:
                    break
            if _WHISPER_MODEL_CACHE is None:
                return []

        def _ejecutar_fw(usar_vad: bool) -> list[dict]:
            kwargs = {
                "language": "es",
                "vad_filter": usar_vad,
                "beam_size": 1,
                "word_timestamps": True,
            }
            if usar_vad:
                kwargs["vad_parameters"] = {"min_silence_duration_ms": 500, "threshold": 0.3}
            segments_iter, _ = _WHISPER_MODEL_CACHE.transcribe(audio_input, **kwargs)
            res_list = []
            for seg in segments_iter:
                txt = (getattr(seg, "text", "") or "").strip()
                if not txt:
                    continue
                st = max(0.0, float(getattr(seg, "start", 0.0) or 0.0))
                en = max(st + 0.3, min(duracion, float(getattr(seg, "end", st + 3.0) or (st + 3.0))))
                item: dict = {"start": round(st, 2), "end": round(en, 2), "text": txt}
                seg_words = getattr(seg, "words", None)
                if seg_words:
                    w_list = []
                    for w in seg_words:
                        wt = (getattr(w, "word", "") or "").strip()
                        if not wt:
                            continue
                        ws = max(0.0, float(getattr(w, "start", st) or st))
                        we = max(ws + 0.05, min(duracion, float(getattr(w, "end", ws + 0.25) or (ws + 0.25))))
                        w_list.append({"word": wt, "start": round(ws, 2), "end": round(we, 2)})
                    if w_list:
                        item["words"] = w_list
                res_list.append(item)
            return res_list

        salida: list[dict] = []
        try:
            salida = _ejecutar_fw(usar_vad=True)
        except Exception as e_vad:
            msg_vad = str(e_vad).lower()
            if any(k in msg_vad for k in ("cublas", "cudnn", "cuda", "nvrtc")):
                print(f"[captura_viral] Error CUDA en inferencia ({e_vad}); cambiando a CPU/int8...")
                _WHISPER_MODEL_CACHE = WhisperModel(
                    (os.environ.get("WHISPER_MODEL") or "base").strip() or "base",
                    device="cpu",
                    compute_type="int8",
                )
                salida = _ejecutar_fw(usar_vad=True)
            else:
                print(f"[captura_viral] faster-whisper con VAD falló ({e_vad}); reintentando sin VAD...")
                salida = []

        if not salida:
            print("[captura_viral] faster-whisper sin resultados con VAD; reintentando con vad_filter=False...")
            try:
                salida = _ejecutar_fw(usar_vad=False)
            except Exception as e_novad:
                msg_nv = str(e_novad).lower()
                if any(k in msg_nv for k in ("cublas", "cudnn", "cuda", "nvrtc")):
                    print(f"[captura_viral] Error CUDA sin VAD ({e_novad}); cambiando a CPU/int8...")
                    _WHISPER_MODEL_CACHE = WhisperModel(
                        (os.environ.get("WHISPER_MODEL") or "base").strip() or "base",
                        device="cpu",
                        compute_type="int8",
                    )
                    salida = _ejecutar_fw(usar_vad=False)
                else:
                    raise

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
    1) faster-whisper directo en Python (con word_timestamps exactos para karaoke)
    2) Intérprete Python externo con faster-whisper (ej. .venv-whisper en Windows)
    3) Gemini multi-modelo en la nube.
    """
    if not ruta_audio or not os.path.exists(ruta_audio):
        return []
    fbin = obtener_ffmpeg_bin()
    if not fbin:
        return []

    duracion = max(1.0, float(t_fin) - float(t_inicio))

    # Nivel 1: faster-whisper directo en el proceso actual (ideal en Ubuntu/GitHub Actions: incluye word_timestamps)
    segs_fw = _transcribir_con_faster_whisper_directo(fbin, ruta_audio, t_inicio, duracion)
    if segs_fw:
        return segs_fw

    # Nivel 2: entorno virtual externo de Whisper en Windows (si existe)
    py_whisper = os.environ.get(
        "WHISPER_PYTHON_BIN",
        r"C:\RADIO3LAVOZDELAMOR999FM\.venv-whisper\Scripts\python.exe",
    )
    script_whisper = os.environ.get(
        "WHISPER_SCRIPT_PATH",
        r"C:\RADIO3LAVOZDELAMOR999FM\scripts\transcribe_clip.py",
    )
    if os.path.exists(py_whisper) and os.path.abspath(py_whisper) != os.path.abspath(sys.executable):
        try:
            inline_code = (
                "import json, sys, captura_viral as cv; "
                "segs = cv._transcribir_con_faster_whisper_directo(sys.argv[1], sys.argv[2], float(sys.argv[3]), float(sys.argv[4])); "
                "print(json.dumps(segs, ensure_ascii=False))"
            )
            res_sub = subprocess.run(
                [py_whisper, "-c", inline_code, fbin, ruta_audio, str(float(t_inicio)), str(float(duracion))],
                cwd=os.path.dirname(os.path.abspath(__file__)),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
            )
            if res_sub.returncode == 0:
                for line in reversed((res_sub.stdout or "").splitlines()):
                    s = line.strip()
                    if s.startswith("["):
                        data = json.loads(s)
                        if isinstance(data, list) and data:
                            return data
                        break
        except Exception as e_sub:
            print(f"[captura_viral] Nota ejecutando faster-whisper vía venv externo: {e_sub}")

    if os.path.exists(script_whisper):
        py_bin_use = py_whisper if os.path.exists(py_whisper) else sys.executable
        tmp_wav = None
        try:
            fd, tmp_wav = tempfile.mkstemp(suffix=".wav", prefix="tr_clip_")
            os.close(fd)
            cmd_ext = [
                fbin, "-y", "-hide_banner", "-loglevel", "error",
                "-ss", f"{max(0.0, float(t_inicio)):.3f}",
                "-t", f"{duracion:.2f}",
                "-i", ruta_audio,
                "-vn", "-bitexact", "-ac", "1", "-ar", "16000", "-acodec", "pcm_s16le",
                tmp_wav,
            ]
            res_ext = subprocess.run(cmd_ext, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60)
            if res_ext.returncode == 0 and os.path.exists(tmp_wav) and os.path.getsize(tmp_wav) >= 1024:
                res_tr = subprocess.run(
                    [py_bin_use, script_whisper, tmp_wav],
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
            print(f"[captura_viral] Nota transcribiendo con script externo faster-whisper: {e_wh}")
        finally:
            if tmp_wav and os.path.exists(tmp_wav):
                try:
                    os.remove(tmp_wav)
                except Exception:
                    pass

    # Nivel 3: Respaldo en la nube vía Gemini multi-modelo
    return _transcribir_con_gemini(fbin, ruta_audio, t_inicio, duracion)


def _obtener_duracion_video(fbin: str, ruta_video: str) -> float:
    """Devuelve la duración en segundos de un archivo de video usando ffprobe o ffmpeg."""
    if not ruta_video or not os.path.exists(ruta_video):
        return 0.0
    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin and fbin:
        cand = os.path.join(os.path.dirname(fbin), "ffprobe.exe" if os.name == "nt" else "ffprobe")
        if os.path.exists(cand):
            ffprobe_bin = cand
    if ffprobe_bin:
        try:
            r = subprocess.run(
                [
                    ffprobe_bin, "-v", "error",
                    "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1",
                    ruta_video,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=10,
            )
            if r.returncode == 0 and (r.stdout or "").strip():
                val = float(r.stdout.strip().splitlines()[0])
                if val > 0:
                    return val
        except Exception:
            pass
    if fbin:
        try:
            import re

            r = subprocess.run(
                [fbin, "-hide_banner", "-i", ruta_video],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10,
            )
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr or "")
            if m:
                return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        except Exception:
            pass
    return 0.0


def _construir_cmd_recorte(
    fbin: str,
    ruta_audio: str,
    t_inicio: float,
    duracion: float,
    ruta_salida: str,
    visual_src: Optional[str],
    ass_filter: str,
    usar_nvenc: bool = False,
    dur_visual: float = 0.0,
) -> list[str]:
    v_enc = (
        ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "26", "-b:v", "0"]
        if usar_nvenc
        else ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "28"]
    )
    cmd = [fbin, "-y", "-hide_banner", "-loglevel", "error"]
    if visual_src and os.path.exists(visual_src):
        ext = os.path.splitext(visual_src)[1].lower()
        tpad_filter = ""
        if ext in (".jpg", ".jpeg", ".png", ".webp"):
            cmd.extend(["-loop", "1", "-i", visual_src])
        elif dur_visual >= max(1.0, float(t_inicio) + 1.0):
            # Video dinámico de duración completa (con reloj y barra de progreso en tiempo real):
            # hacer seek exacto a t_inicio para que la barra y el reloj coincidan al segundo.
            cmd.extend(["-ss", f"{max(0.0, float(t_inicio)):.3f}", "-i", visual_src])
            if dur_visual < float(t_inicio) + float(duracion) + 0.5:
                # Si el clip llega justo al final de la pista, congelar el último frame unos segundos
                tpad_filter = ",tpad=stop_mode=clone:stop_duration=15"
        else:
            # Video de carátula corto en bucle (duración menor que t_inicio):
            # no usar -ss antes de -i para evitar 0 frames.
            cmd.extend(["-stream_loop", "-1", "-i", visual_src])
        cmd.extend(["-ss", f"{max(0.0, float(t_inicio)):.3f}", "-i", ruta_audio])
        cmd.extend(
            [
                "-t",
                f"{duracion:.2f}",
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-vf",
                f"scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2{tpad_filter},format=yuv420p{ass_filter}",
                *v_enc,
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
        cmd.extend(["-ss", f"{max(0.0, float(t_inicio)):.3f}", "-i", ruta_audio])
        cmd.extend(
            [
                "-t",
                f"{duracion:.2f}",
                *(["-vf", ass_filter.lstrip(",")] if ass_filter else []),
                *v_enc,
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
    dur_visual = 0.0
    if visual_src and os.path.exists(visual_src):
        ext_v = os.path.splitext(visual_src)[1].lower()
        if ext_v not in (".jpg", ".jpeg", ".png", ".webp"):
            dur_visual = _obtener_duracion_video(fbin, visual_src)
            print(f"[captura_viral] Video visual detectado ({os.path.basename(visual_src)}): dur={dur_visual:.1f}s, t_inicio={t_inicio:.1f}s")
    ass_filter = ""
    sub_filter_alt = ""
    tmp_ass_seguro = None
    if ruta_ass and os.path.exists(ruta_ass):
        try:
            fd_a, tmp_ass_seguro = tempfile.mkstemp(suffix=".ass", prefix="karaoke_")
            os.close(fd_a)
            shutil.copyfile(ruta_ass, tmp_ass_seguro)
            ass_path_use = tmp_ass_seguro
        except Exception:
            ass_path_use = ruta_ass
        ass_esc = ass_path_use.replace("\\", "/")
        if len(ass_esc) >= 2 and ass_esc[1] == ":":
            ass_esc = ass_esc[0] + "\\:" + ass_esc[2:]
        ass_filter = f",ass='{ass_esc}'"
        sub_filter_alt = f",subtitles='{ass_esc}'"

    nvenc_ok = _soporta_nvenc(fbin)
    intentos: list[tuple[Optional[str], str, bool]] = []
    if nvenc_ok:
        intentos.append((visual_src, ass_filter, True))
        if sub_filter_alt:
            intentos.append((visual_src, sub_filter_alt, True))
    intentos.append((visual_src, ass_filter, False))
    if sub_filter_alt:
        intentos.append((visual_src, sub_filter_alt, False))
    if ass_filter:
        intentos.append((visual_src, "", False))
    if visual_src:
        intentos.append((None, ass_filter, False))
        intentos.append((None, "", False))

    try:
        for idx, (v_src, a_flt, use_gpu) in enumerate(intentos, start=1):
            cmd = _construir_cmd_recorte(
                fbin,
                ruta_audio,
                t_inicio,
                duracion,
                ruta_salida,
                v_src,
                a_flt,
                usar_nvenc=use_gpu,
                dur_visual=dur_visual if v_src == visual_src else 0.0,
            )
            try:
                res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=240)
                if res.returncode == 0 and os.path.exists(ruta_salida) and os.path.getsize(ruta_salida) > 10000:
                    modo_enc = "GPU NVENC" if use_gpu else "CPU libx264"
                    if a_flt:
                        print(f"[captura_viral] Clip MP4 generado CON subtítulos karaoke ({modo_enc}, intento {idx}/{len(intentos)}).")
                    else:
                        print(f"[captura_viral] Clip MP4 generado SIN subtítulos ({modo_enc}, fallback intento {idx}/{len(intentos)}).")
                    if os.path.getsize(ruta_salida) > MAX_TELEGRAM_BOT_BYTES:
                        return comprimir_mp4_para_telegram(ruta_salida, max_bytes=MAX_TELEGRAM_BOT_BYTES)
                    return ruta_salida
                err_txt = (res.stderr or b"").decode("utf-8", errors="replace").strip()[-300:]
                print(f"[captura_viral] FFmpeg intento {idx}/{len(intentos)} ({'NVENC' if use_gpu else 'CPU'}) falló (rc={res.returncode}): {err_txt}")
            except Exception as e_ff:
                print(f"[captura_viral] Excepción FFmpeg intento {idx}/{len(intentos)}: {e_ff}")
        return None
    finally:
        if tmp_ass_seguro and os.path.exists(tmp_ass_seguro):
            try:
                os.remove(tmp_ass_seguro)
            except Exception:
                pass
