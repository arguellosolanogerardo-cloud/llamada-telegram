"""Módulo compartido para Captura de Momentos Virales con ventana retroactiva (Time-Shift).

Incluye:
- Validación HMAC-SHA256 de Telegram WebApp initData.
- Cálculo de ventana retroactiva [t_inicio, t_fin].
- Búfer circular (RingBufferAudioVivo) para micrófonos en vivo (solo administradores).
- Generación de captura visual (JPG) y recorte de clip MP4 con ffmpeg.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.parse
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


def recortar_clip_retroactivo(
    ruta_audio: str,
    t_inicio: float,
    t_fin: float,
    ruta_salida: str,
    ruta_video: Optional[str] = None,
    ruta_imagen_fallback: Optional[str] = None,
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
    cmd = [fbin, "-y"]

    if visual_src and os.path.exists(visual_src):
        ext = os.path.splitext(visual_src)[1].lower()
        if ext in (".jpg", ".jpeg", ".png", ".webp"):
            cmd.extend(["-loop", "1", "-i", visual_src])
        else:
            cmd.extend(["-stream_loop", "-1", "-ss", str(max(0.0, t_inicio)), "-i", visual_src])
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
                "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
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
        # Sin visual: generar color sólido negro 1280x720
        cmd.extend(["-f", "lavfi", "-i", "color=c=0x0e1224:s=1280x720:r=15"])
        cmd.extend(["-ss", str(max(0.0, t_inicio)), "-i", ruta_audio])
        cmd.extend(
            [
                "-t",
                f"{duracion:.2f}",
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

    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=180)
        if res.returncode == 0 and os.path.exists(ruta_salida) and os.path.getsize(ruta_salida) > 10000:
            return ruta_salida
        return None
    except Exception:
        return None
