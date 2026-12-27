import asyncio
from contextlib import asynccontextmanager
import csv
from datetime import datetime, timedelta, timezone
import json
import time
import math
import os
import random
import struct
import subprocess
import sys
import threading
import traceback
import shutil
import tempfile
import urllib.error
import urllib.request
import urllib.parse
import uuid
import wave
try:
    from zoneinfo import ZoneInfo
    _tz_test = ZoneInfo("America/Bogota")
except Exception:
    def ZoneInfo(name="America/Bogota"):
        if "Los_Angeles" in str(name):
            return timezone(timedelta(hours=-8))
        return timezone(timedelta(hours=-5))

from telethon import TelegramClient, events
from telethon.errors import FloodWaitError, RPCError
from telethon.sessions import StringSession
from telethon.utils import get_input_peer
from telethon.tl.functions.channels import GetFullChannelRequest
from telethon.tl.functions.messages import GetFullChatRequest
from telethon.tl.functions.phone import (
    CreateGroupCallRequest,
    DiscardGroupCallRequest,
    EditGroupCallParticipantRequest,
    GetGroupCallRequest,
    GetGroupParticipantsRequest,
    ToggleGroupCallSettingsRequest,
)
from telethon.tl.types import Channel, ChannelParticipantsAdmins, Chat, PeerUser, PeerChannel, PeerChat

from ia_resumen import generar_resumen_ia, guardar_minuta, buscar_en_minutas, obtener_minuta
from generador_acta import generar_acta_pdf
from catalogo_audios import identificar_audio_catalogo, formatear_info_audio, identificar_todos_los_audios, formatear_cola_audios
from publicar_tarea import extraer_fecha_de_texto
from drive_manager import obtener_o_descargar_audio
import re
import unicodedata

# Ecualizador automático de voz (opcional: si falta el archivo, el bot sigue igual)
try:
    from mejorar_audio import (
        AjusteEQ,
        analizar_audio_async,
        demucs_disponible,
        describir_ajuste,
        mejorar_audio_async,
        recortar_desde_async,
    )
    MEJORA_AUDIO = True
    if os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("CI") == "true":
        MEJORA_AUDIO = False
        print("⚡ GitHub Actions detectado: mejora pesada de audio en CPU desactivada para arranque instantáneo de la sala.")
except Exception as _e_eq:
    print("Nota: mejorar_audio.py no disponible, el audio se reproduce sin procesar:", _e_eq)
    MEJORA_AUDIO = False

try:
    from pytgcalls import PyTgCalls
    from pytgcalls.types.raw import Stream, AudioStream, AudioParameters
    from ntgcalls import MediaSource
    PYTGCALLS_AVAILABLE = True
except Exception as _e_ptg:
    print("Nota: PyTgCalls no disponible al importar:", _e_ptg)
    PYTGCALLS_AVAILABLE = False

# Credenciales obligatorias
API_ID = int((os.environ.get("TG_API_ID", "0") or "0").strip())
API_HASH = (os.environ.get("TG_API_HASH", "") or "").strip()
SESSION = (os.environ.get("TG_SESSION", "") or "").strip()
GRUPO = (os.environ.get("TG_GROUP", "") or "").strip()
BOT_TOKEN = (os.environ.get("BOT_TOKEN") or "").strip()
BOT_ID = int(BOT_TOKEN.split(":")[0]) if (BOT_TOKEN and ":" in BOT_TOKEN) else None
CHAT_ID = (os.environ.get("CHAT_ID") or GRUPO or "").strip()
TITULO = os.environ.get("CALL_TITLE", "VIDEOLLAMADA ''GRUPO LA VERDAD OS HARA LIBRES UNIFICADOS AL MAESTRO MARIO CARRILLO DURAN''")
AVISO = os.environ.get(
    "AVISO",
    "📞 ¡Empieza la llamada diaria! Entra al chat de voz del grupo.",
)

# Parámetros de monitoreo, asistencia y moderación de voz
DURACION_MAXIMA_MINUTOS = int(os.environ.get("DURACION_MAXIMA_MINUTOS", "360"))  # Hasta 6 horas
INTERVALO_SONDEO_SEGUNDOS = int(os.environ.get("INTERVALO_SONDEO_SEGUNDOS", "2"))  # Sondeo rápido a 2s
MIN_MINUTOS_ASISTENCIA = int(os.environ.get("MIN_MINUTOS_ASISTENCIA", "10"))
AUTO_CIERRE_MIN_USUARIOS = int(os.environ.get("AUTO_CIERRE_MIN_USUARIOS", "2"))
AUTO_CIERRE_ESPERA_MINUTOS = int(os.environ.get("AUTO_CIERRE_ESPERA_MINUTOS", "45"))
SEGUNDOS_INACTIVIDAD_MUTE = int(os.environ.get("SEGUNDOS_INACTIVIDAD_MUTE", "30"))  # 30s de silencio antes de auto-cerrar mic por olvido
# Durante la meditación, un usuario NORMAL con el micrófono abierto solo se silencia tras esta gracia continua (no a los 2s)
SEGUNDOS_GRACIA_MUTE_MEDITACION = int(os.environ.get("SEGUNDOS_GRACIA_MUTE_MEDITACION", "25"))
# Nombres de los administradores principales: jamás se silencian
NOMBRES_ADMIN_PROTEGIDOS = ("gerardo", "mario", "claudia", "maricela", "carrillo")
DURACION_BLOQUEO_MUTE_SEGUNDOS = int(os.environ.get("DURACION_BLOQUEO_MUTE_SEGUNDOS", "5"))  # Solo 5s de bloqueo antes de auto-desbloquear
MAX_ORADORES_SIMULTANEOS = int(os.environ.get("MAX_ORADORES_SIMULTANEOS", "2"))   # Máx 2 personas hablando

RUTA_PUNTOS = os.path.join("data", "puntos.json")
CARPETA_ASISTENCIAS = os.path.join("data", "asistencias")
CARPETA_MEDITACIONES = os.path.join("data", "meditaciones")


def hora_california() -> str:
    bogota = ZoneInfo("America/Bogota")
    california = ZoneInfo("America/Los_Angeles")
    hoy = datetime.now(bogota).replace(hour=19, minute=56, second=0, microsecond=0)
    return hoy.astimezone(california).strftime("%I:%M %p").lstrip("0").lower()


def determinar_fecha_y_etiqueta_tarea(texto: str, fecha_referencia: datetime = None) -> tuple[str, str]:
    """Determina si la tarea es para 'hoy' o 'mañana' o una fecha específica."""
    tz_col = ZoneInfo("America/Bogota")
    if fecha_referencia:
        if fecha_referencia.tzinfo is None:
            ahora = fecha_referencia.replace(tzinfo=tz_col)
        else:
            ahora = fecha_referencia.astimezone(tz_col)
    else:
        ahora = datetime.now(tz_col)
    t_lower = (texto or "").lower()

    es_manana_explicito = "mañana" in t_lower or "manana" in t_lower
    es_hoy_explicito = any(k in t_lower for k in (
        "reunión de hoy", "reunion de hoy", "práctica de hoy", "practica de hoy",
        "audio adicional", "30 minutos después", "30 minutos despues",
        "mensaje del maestro jesus mario", "se programo nuevo audio"
    ))
    ya_paso_hora_hoy = ahora.hour > 20 or (ahora.hour == 20 and ahora.minute >= 32)
    fecha_extraida = extraer_fecha_de_texto(texto, fecha_referencia=ahora)

    dias_semana = {
        0: "lunes", 1: "martes", 2: "miércoles", 3: "jueves",
        4: "viernes", 5: "sábado", 6: "domingo"
    }
    meses_nom = {
        1: "enero", 2: "febrero", 3: "marzo", 4: "abril",
        5: "mayo", 6: "junio", 7: "julio", 8: "agosto",
        9: "septiembre", 10: "octubre", 11: "noviembre", 12: "diciembre"
    }

    hoy_real = datetime.now(tz_col).date()
    if es_hoy_explicito and not es_manana_explicito:
        return "hoy a las 8:32 PM", "Tarea de hoy"

    if fecha_extraida:
        try:
            d_obj = datetime.strptime(fecha_extraida, "%d/%m/%Y").replace(tzinfo=tz_col)
            if d_obj.date() == hoy_real and not es_manana_explicito:
                return "hoy a las 8:32 PM", "Tarea de hoy"
            elif d_obj.date() == (hoy_real + timedelta(days=1)):
                nom_dia = dias_semana.get(d_obj.weekday(), "")
                nom_mes = meses_nom.get(d_obj.month, "")
                txt_dia = f"mañana {nom_dia} {d_obj.day} de {nom_mes}"
                return f"{txt_dia} a las 8:32 PM", f"Tarea para mañana ({nom_dia.title()} {d_obj.day}/{d_obj.month})"
            else:
                nom_dia = dias_semana.get(d_obj.weekday(), "")
                nom_mes = meses_nom.get(d_obj.month, "")
                txt_dia = f"el {nom_dia} {d_obj.day} de {nom_mes}"
                return f"{txt_dia} a las 8:32 PM", f"Tarea programada para el {d_obj.day}/{d_obj.month}"
        except Exception:
            pass

    if es_manana_explicito or ya_paso_hora_hoy:
        manana = ahora + timedelta(days=1)
        nom_dia = dias_semana.get(manana.weekday(), "")
        nom_mes = meses_nom.get(manana.month, "")
        txt_dia = f"mañana {nom_dia} {manana.day} de {nom_mes}"
        return f"{txt_dia} a las 8:32 PM", f"Tarea para mañana ({nom_dia.title()} {manana.day}/{manana.month})"

    return "hoy a las 8:32 PM", "Tarea de hoy"


async def obtener_url_llamada(client, entidad, full_chat) -> str | None:
    link_env = os.environ.get("GROUP_INVITE_LINK", "").strip()
    if link_env:
        return f"{link_env}?videochat" if not link_env.endswith("?videochat") else link_env

    if GRUPO.startswith("@"):
        return f"https://t.me/{GRUPO.lstrip('@')}?videochat"
    elif GRUPO.startswith("https://t.me/"):
        return f"{GRUPO}?videochat"

    # Si la entidad tiene username público
    username = getattr(entidad, "username", None)
    if username:
        return f"https://t.me/{username}?videochat"

    # Si el chat tiene enlace exportado
    exported = getattr(full_chat, "exported_invite", None)
    if exported and getattr(exported, "link", None):
        return f"{exported.link}?videochat"

    # Si no, exportar enlace de invitación con Telethon
    try:
        from telethon.tl.functions.messages import ExportChatInviteRequest
        inv = await client(ExportChatInviteRequest(peer=entidad))
        if getattr(inv, "link", None):
            return f"{inv.link}?videochat"
    except Exception as e:
        print("Nota resolviendo enlace de invitacion:", e)

    return None


def obtener_username_bot() -> str | None:
    if not BOT_TOKEN:
        return None
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/getMe"
        req = urllib.request.Request(url, headers={"User-Agent": "BotLlamadas"})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read().decode())
            if data.get("ok"):
                return data["result"].get("username")
    except Exception as e:
        print("Nota obteniendo username del bot:", e)
    return None


def dividir_mensaje(texto: str, limite: int = 3500) -> list:
    """Divide un texto largo en bloques seguros (< límite de 4096 de Telegram) cortando por líneas."""
    bloques, actual = [], ""
    for linea in texto.split("\n"):
        while len(linea) > limite:
            if actual:
                bloques.append(actual)
                actual = ""
            bloques.append(linea[:limite])
            linea = linea[limite:]
        if len(actual) + len(linea) + 1 > limite:
            bloques.append(actual)
            actual = linea
        else:
            actual = f"{actual}\n{linea}" if actual else linea
    if actual:
        bloques.append(actual)
    return bloques or [""]


ids_mensajes_efimeros = set()


def avisar_con_bot(texto: str, boton_url: str = None, reply_markup: dict = None, es_efimero: bool = False, parse_mode: str = None) -> list[int]:
    if not BOT_TOKEN:
        return []
    texto = texto.replace("{CA}", hora_california())
    if not parse_mode:
        texto = texto.replace("**", "").replace("`", "")
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    bloques = dividir_mensaje(texto)
    ids_enviados = []
    for idx, bloque in enumerate(bloques):
        payload = {"chat_id": CHAT_ID, "text": bloque}
        if parse_mode:
            payload["parse_mode"] = parse_mode

        if idx == 0:
            if reply_markup:
                payload["reply_markup"] = reply_markup
            elif boton_url:
                inline_keyboard = [
                    [{"text": "🟢 ¡SALA EN VIVO! TOCAR PARA ENTRAR 🎙️", "url": boton_url}]
                ]
                bot_user = obtener_username_bot()
                if bot_user:
                    inline_keyboard.append([
                        {"text": "🏆 Ver Ranking", "url": f"https://t.me/{bot_user}?start=ranking"},
                        {"text": "📜 Reglas y Puntos", "url": f"https://t.me/{bot_user}?start=reglas"}
                    ])
                payload["reply_markup"] = {"inline_keyboard": inline_keyboard}

        datos = json.dumps(payload).encode()
        req = urllib.request.Request(
            url, data=datos, headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                res_data = json.loads(r.read().decode("utf-8"))
                mid = res_data.get("result", {}).get("message_id")
                if mid:
                    ids_enviados.append(mid)
                print(f"Aviso del bot enviado ({idx + 1}/{len(bloques)}):", r.status)
        except urllib.error.HTTPError as e:
            detalle = ""
            try:
                detalle = e.read().decode()
            except Exception:
                pass
            print("Error al enviar mensaje con el bot:", e, detalle)
        except Exception as e:
            print("Error al enviar mensaje con el bot:", e)

    if es_efimero and ids_enviados:
        ids_mensajes_efimeros.update(ids_enviados)

    return ids_enviados


def editar_mensaje_bot_sync(message_id: int, texto: str, reply_markup: dict = None, parse_mode: str = "Markdown") -> bool:
    if not BOT_TOKEN or not message_id or not CHAT_ID:
        return False
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageText"
    payload = {
        "chat_id": CHAT_ID,
        "message_id": message_id,
        "text": texto,
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    try:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json; charset=utf-8"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status == 200
    except urllib.error.HTTPError:
        return False
    except Exception:
        return False


async def editar_mensaje_bot(message_id: int, texto: str, reply_markup: dict = None, parse_mode: str = "Markdown") -> bool:
    return await asyncio.to_thread(editar_mensaje_bot_sync, message_id, texto, reply_markup, parse_mode)


def responder_callback_query_sync(callback_query_id: str, texto: str = None, alert: bool = False) -> bool:
    if not BOT_TOKEN or not callback_query_id:
        return False
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/answerCallbackQuery"
    payload = {"callback_query_id": callback_query_id}
    if texto:
        payload["text"] = texto
        payload["show_alert"] = alert
    try:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json; charset=utf-8"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 200
    except Exception:
        return False


async def responder_callback_query(callback_query_id: str, texto: str = None, alert: bool = False) -> bool:
    return await asyncio.to_thread(responder_callback_query_sync, callback_query_id, texto, alert)


async def limpiar_mensajes_temporales(client, entidad, ids_a_borrar: set) -> None:
    if not ids_a_borrar:
        return
    lista_ids = [int(i) for i in ids_a_borrar if i]
    print(f"Iniciando eliminación de {len(lista_ids)} mensajes y ventanas temporales de la sala...")
    # 1. Intentar borrar en lotes mediante Telethon (con permisos de administración del grupo)
    try:
        for k in range(0, len(lista_ids), 100):
            lote = lista_ids[k:k+100]
            await client.delete_messages(entidad, lote)
        print("Ventanas y avisos temporales eliminados exitosamente con Telethon.")
        return
    except Exception as e:
        print("Nota borrando mensajes con Telethon, aplicando respaldo con Bot API:", e)

    # 2. Respaldo directo vía Bot API deleteMessage
    if BOT_TOKEN:
        for mid in lista_ids:
            try:
                url_del = f"https://api.telegram.org/bot{BOT_TOKEN}/deleteMessage"
                datos = json.dumps({"chat_id": CHAT_ID, "message_id": mid}).encode()
                req = urllib.request.Request(url_del, data=datos, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=5) as r:
                    pass
            except Exception:
                pass
        print("Ventanas y avisos temporales eliminados con Bot API.")


def _enviar_media_con_bot(
    endpoint: str,
    field_name: str,
    ruta_archivo: str,
    mime_type: str,
    caption: str = "",
    reply_markup: dict = None,
    timeout_sec: int = 45,
    extra_fields: dict = None,
    custom_filename: str = None,
    chat_id: str | int | None = None,
    max_retries: int = 4,
    error_out: dict | None = None,
) -> int | None:
    if not BOT_TOKEN or not ruta_archivo or not os.path.exists(ruta_archivo):
        if isinstance(error_out, dict):
            error_out.update({"code": 0, "description": "Token o archivo no disponible"})
        return None

    try:
        tam_bytes = os.path.getsize(ruta_archivo)
    except OSError as e_sz:
        if isinstance(error_out, dict):
            error_out.update({"code": 0, "description": str(e_sz)[:160]})
        return None

    if tam_bytes <= 0:
        if isinstance(error_out, dict):
            error_out.update({"code": 0, "description": "Archivo vacío (0 bytes)"})
        return None
    if tam_bytes > 49 * 1024 * 1024:
        if isinstance(error_out, dict):
            error_out.update({"code": 413, "description": f"Archivo supera 49 MB ({tam_bytes / (1024 * 1024):.1f} MB)"})
        print(f"Nota enviando media ({endpoint}) con bot: archivo demasiado grande ({tam_bytes / (1024 * 1024):.1f} MB)")
        return None

    target_chat = str(chat_id or CHAT_ID or "").strip()
    if not target_chat:
        if isinstance(error_out, dict):
            error_out.update({"code": 0, "description": "chat_id vacío"})
        return None

    try:
        with open(ruta_archivo, "rb") as f:
            file_bytes = f.read()
    except OSError as e_rd:
        if isinstance(error_out, dict):
            error_out.update({"code": 0, "description": str(e_rd)[:160]})
        return None

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{endpoint}"
    filename = (custom_filename or os.path.basename(ruta_archivo)).replace('"', "_")
    cur_caption = str(caption or "").strip()
    if len(cur_caption) > 1000:
        cur_caption = cur_caption[:999].rstrip() + "…"
    cur_markup = reply_markup
    cur_extra = dict(extra_fields) if isinstance(extra_fields, dict) else {}
    intentos_max = max(1, int(max_retries or 1))
    intento = 0

    while intento < intentos_max:
        intento += 1
        boundary = f"----TobyMedia{uuid.uuid4().hex}"
        body = bytearray()
        body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{target_chat}\r\n'.encode("utf-8"))
        if cur_caption:
            body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="caption"\r\n\r\n{cur_caption}\r\n'.encode("utf-8"))
        if cur_markup:
            body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="reply_markup"\r\n\r\n{json.dumps(cur_markup, ensure_ascii=False)}\r\n'.encode("utf-8"))
        for k_ex, v_ex in cur_extra.items():
            if v_ex is None or v_ex == "":
                continue
            body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{k_ex}"\r\n\r\n{v_ex}\r\n'.encode("utf-8"))
        body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\nContent-Type: {mime_type}\r\n\r\n'.encode("utf-8"))
        body.extend(file_bytes)
        body.extend(f"\r\n--{boundary}--\r\n".encode("utf-8"))

        req = urllib.request.Request(
            url,
            data=bytes(body),
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "User-Agent": "TobySalaBot/1.0",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as r:
                raw_resp = r.read().decode("utf-8", errors="replace")
                print(f"Media ({endpoint}) enviado con bot exitosamente:", r.status)
                try:
                    data_r = json.loads(raw_resp)
                    return (data_r.get("result") or {}).get("message_id")
                except Exception:
                    return None
        except urllib.error.HTTPError as e_http:
            raw_err = ""
            try:
                raw_err = e_http.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            desc = ""
            retry_after = 0.0
            try:
                err_json = json.loads(raw_err) if raw_err else {}
                desc = str(err_json.get("description") or "").strip()
                retry_after = float((err_json.get("parameters") or {}).get("retry_after") or 0.0)
            except Exception:
                desc = raw_err.strip()
            if not desc:
                desc = f"HTTP {e_http.code}"
            if BOT_TOKEN:
                desc = desc.replace(BOT_TOKEN, "[REDACTED]")
            desc = desc[:200]
            if isinstance(error_out, dict):
                error_out.update({"code": int(e_http.code), "description": desc})
            print(f"Nota enviando media ({endpoint}) HTTP {e_http.code} (intento {intento}/{intentos_max}): {desc}")

            if e_http.code == 429 and intento < intentos_max:
                time.sleep(min(max(1.0, retry_after + 1.0), 45.0))
                continue
            if e_http.code == 400 and intento < intentos_max:
                if cur_markup:
                    cur_markup = None
                    continue
                if cur_extra.get("reply_to_message_id"):
                    cur_extra.pop("reply_to_message_id", None)
                    continue
                if cur_caption and len(cur_caption) > 200:
                    cur_caption = cur_caption[:180].rstrip() + "…"
                    continue
                break
            if e_http.code >= 500 and intento < intentos_max:
                time.sleep(min(2.0 * intento, 6.0))
                continue
            break
        except (urllib.error.URLError, TimeoutError, OSError) as e_net:
            msg_net = str(e_net)
            if BOT_TOKEN:
                msg_net = msg_net.replace(BOT_TOKEN, "[REDACTED]")
            msg_net = msg_net[:200]
            if isinstance(error_out, dict):
                error_out.update({"code": 0, "description": msg_net})
            print(f"Nota enviando media ({endpoint}) error de red (intento {intento}/{intentos_max}): {msg_net}")
            if intento < intentos_max:
                time.sleep(min(2.0 * intento, 6.0))
                continue
            break
        except Exception as e:
            msg_gen = str(e)
            if BOT_TOKEN:
                msg_gen = msg_gen.replace(BOT_TOKEN, "[REDACTED]")
            if isinstance(error_out, dict):
                error_out.update({"code": 0, "description": msg_gen[:200]})
            print(f"Nota enviando media ({endpoint}) con bot:", msg_gen[:200])
            break
    return None


def enviar_foto_con_bot(
    ruta_foto: str,
    caption: str = "",
    reply_markup: dict = None,
    chat_id: str | int | None = None,
    error_out: dict | None = None,
) -> int | None:
    return _enviar_media_con_bot(
        "sendPhoto",
        "photo",
        ruta_foto,
        "image/jpeg",
        caption=caption,
        reply_markup=reply_markup,
        timeout_sec=45,
        chat_id=chat_id,
        error_out=error_out,
    )


def enviar_video_con_bot(
    ruta_video: str,
    caption: str = "",
    reply_markup: dict = None,
    duration: int = 0,
    width: int = 1280,
    height: int = 720,
    supports_streaming: bool = True,
    reply_to_message_id: int = None,
    chat_id: str | int | None = None,
    error_out: dict | None = None,
) -> int | None:
    extra = {
        "supports_streaming": "true" if supports_streaming else None,
        "width": str(int(width)) if width > 0 else None,
        "height": str(int(height)) if height > 0 else None,
        "duration": str(int(duration)) if duration > 0 else None,
        "reply_to_message_id": str(int(reply_to_message_id)) if reply_to_message_id else None,
    }
    return _enviar_media_con_bot(
        "sendVideo",
        "video",
        ruta_video,
        "video/mp4",
        caption=caption,
        reply_markup=reply_markup,
        timeout_sec=120,
        extra_fields=extra,
        chat_id=chat_id,
        error_out=error_out,
    )


def enviar_audio_con_bot(
    ruta_audio: str,
    caption: str = "",
    title: str = "",
    performer: str = "",
    duration: int = 0,
    reply_to_message_id: int = None,
    custom_filename: str = None,
    reply_markup: dict = None,
    chat_id: str | int | None = None,
    error_out: dict | None = None,
) -> int | None:
    extra = {
        "title": str(title)[:120] if title else None,
        "performer": str(performer)[:120] if performer else None,
        "duration": str(int(duration)) if duration > 0 else None,
        "reply_to_message_id": str(int(reply_to_message_id)) if reply_to_message_id else None,
    }
    res_id = _enviar_media_con_bot(
        "sendAudio",
        "audio",
        ruta_audio,
        "audio/mpeg",
        caption=caption,
        reply_markup=reply_markup,
        timeout_sec=90,
        extra_fields=extra,
        custom_filename=custom_filename,
        chat_id=chat_id,
        error_out=error_out,
    )
    if res_id is None and reply_to_message_id:
        extra.pop("reply_to_message_id", None)
        res_id = _enviar_media_con_bot(
            "sendAudio",
            "audio",
            ruta_audio,
            "audio/mpeg",
            caption=caption,
            reply_markup=reply_markup,
            timeout_sec=90,
            extra_fields=extra,
            custom_filename=custom_filename,
            chat_id=chat_id,
            error_out=error_out,
        )
    return res_id


def enviar_documento_con_bot(
    ruta_archivo: str,
    caption: str = "",
    reply_to_message_id: int = None,
    custom_filename: str = None,
    reply_markup: dict = None,
    chat_id: str | int | None = None,
    error_out: dict | None = None,
) -> int | None:
    extra = {
        "reply_to_message_id": str(int(reply_to_message_id)) if reply_to_message_id else None,
    }
    return _enviar_media_con_bot(
        "sendDocument",
        "document",
        ruta_archivo,
        "application/octet-stream",
        caption=caption,
        reply_markup=reply_markup,
        timeout_sec=90,
        extra_fields=extra,
        custom_filename=custom_filename,
        chat_id=chat_id,
        error_out=error_out,
    )


def generar_sonido_campana_gong(ruta_salida: str = os.path.join(CARPETA_MEDITACIONES, "campana.wav"), duracion: float = 3.5) -> str:
    """Genera sintéticamente un tono armónico de cuenco tibetano / campana zen a 432 Hz."""
    dir_salida = os.path.dirname(ruta_salida)
    if dir_salida:
        os.makedirs(dir_salida, exist_ok=True)
    sample_rate = 44100
    num_samples = int(sample_rate * duracion)
    try:
        with wave.open(ruta_salida, "w") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sample_rate)
            frames = bytearray()
            for i in range(num_samples):
                t = i / sample_rate
                envelope = math.exp(-t / 1.1)
                sig = (
                    0.60 * math.sin(2 * math.pi * 432.0 * t) +
                    0.25 * math.sin(2 * math.pi * 864.0 * t) +
                    0.15 * math.sin(2 * math.pi * 1296.0 * t)
                ) * envelope
                sample = int(sig * 32767 * 0.7)
                sample = max(-32768, min(32767, sample))
                frames.extend(struct.pack("<h", sample))
            w.writeframes(frames)
        return ruta_salida
    except Exception as e:
        print("Nota generando campana gong:", e)
        return ruta_salida


def obtener_duracion_segundos(ruta_audio: str) -> float:
    """Obtiene la duración en segundos de un archivo de audio usando ffprobe."""
    if not ruta_audio or not os.path.exists(ruta_audio):
        return 3.5
    try:
        fbin = shutil.which("ffprobe") or "ffprobe"
        cmd = [
            fbin, "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            ruta_audio
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        if res.returncode == 0 and res.stdout.strip():
            return float(res.stdout.strip())
    except Exception:
        pass
    return 3.5


def obtener_sonido_campana_inicio() -> str:
    """Busca el archivo de sonido para el inicio de la meditación o genera uno por defecto."""
    candidatos = [
        "preset_soft_chime_before.wav",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "preset_soft_chime_before.wav"),
        os.path.join("data", "preset_soft_chime_before.wav"),
        os.path.join(CARPETA_MEDITACIONES, "preset_soft_chime_before.wav"),
    ]
    for c in candidatos:
        if os.path.exists(c) and os.path.getsize(c) > 1000:
            return os.path.abspath(c)
    return generar_sonido_campana_gong()


def obtener_sonido_campana_salida() -> str:
    """Busca el archivo de sonido para el final de la meditación o genera uno por defecto."""
    candidatos = [
        "preset_soft_chime_after.wav",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "preset_soft_chime_after.wav"),
        os.path.join("data", "preset_soft_chime_after.wav"),
        os.path.join(CARPETA_MEDITACIONES, "preset_soft_chime_after.wav"),
    ]
    for c in candidatos:
        if os.path.exists(c) and os.path.getsize(c) > 1000:
            return os.path.abspath(c)
    return generar_sonido_campana_gong()


def obtener_pitido_inicial_oracion() -> str | None:
    """Retorna la ruta absoluta del pitido inicial de oración si existe."""
    candidatos = [
        "PITIDO INICIAL ORACION.wav",
        os.path.join("data", "PITIDO INICIAL ORACION.wav"),
        os.path.join(CARPETA_MEDITACIONES, "PITIDO INICIAL ORACION.wav"),
    ]
    for c in candidatos:
        if os.path.exists(c) and os.path.getsize(c) > 1000:
            return os.path.abspath(c)
    return None


def obtener_pitido_final_oracion() -> str | None:
    """Retorna la ruta absoluta del pitido final de oración si existe."""
    candidatos = [
        "PITIDO FINAL ORACION.wav",
        os.path.join("data", "PITIDO FINAL ORACION.wav"),
        os.path.join(CARPETA_MEDITACIONES, "PITIDO FINAL ORACION.wav"),
    ]
    for c in candidatos:
        if os.path.exists(c) and os.path.getsize(c) > 1000:
            return os.path.abspath(c)
    return None


_lock_gongs = threading.Lock()


def agregar_gongs_al_audio(ruta_audio: str) -> str:
    """Inserta sonido de inicio y salida antes y después de la meditación de forma atómica y segura."""
    if not os.path.exists(ruta_audio):
        return ruta_audio
    with _lock_gongs:
        ruta_con_gong = os.path.join(CARPETA_MEDITACIONES, "meditacion_con_gong.mp3")
        ruta_con_gong_tmp = os.path.join(CARPETA_MEDITACIONES, "meditacion_con_gong.tmp.mp3")
        s_inicio = obtener_sonido_campana_inicio()
        s_salida = obtener_sonido_campana_salida()
        dur_base = obtener_duracion_segundos(ruta_audio)
        try:
            mtime_max = max(
                os.path.getmtime(ruta_audio),
                os.path.getmtime(s_inicio) if os.path.exists(s_inicio) else 0,
                os.path.getmtime(s_salida) if os.path.exists(s_salida) else 0,
            )
            # Reutilizar si ya fue generado válidamente (tamaño > 5000 y duración completa comprobada)
            if os.path.exists(ruta_con_gong) and os.path.getsize(ruta_con_gong) > 5000 and os.path.getmtime(ruta_con_gong) >= mtime_max:
                dur_existente = obtener_duracion_segundos(ruta_con_gong)
                if dur_base <= 0 or dur_existente >= (dur_base - 5.0):
                    return ruta_con_gong
        except Exception:
            pass
        try:
            fbin = shutil.which("ffmpeg") or "ffmpeg"
            filter_str = (
                "[0:a]aformat=sample_rates=48000:channel_layouts=stereo[a0];"
                "[1:a]aformat=sample_rates=48000:channel_layouts=stereo[a1];"
                "[2:a]aformat=sample_rates=48000:channel_layouts=stereo[a2];"
                "[a0][a1][a2]concat=n=3:v=0:a=1,dynaudnorm=f=150:g=15:m=10.0:p=0.95[out]"
            )
            cmd = [
                fbin, "-y",
                "-i", s_inicio,
                "-i", ruta_audio,
                "-i", s_salida,
                "-filter_complex", filter_str,
                "-map", "[out]",
                "-c:a", "libmp3lame", "-b:a", "320k",
                ruta_con_gong_tmp,
            ]
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
            if res.returncode == 0 and os.path.exists(ruta_con_gong_tmp) and os.path.getsize(ruta_con_gong_tmp) > 5000:
                dur_tmp = obtener_duracion_segundos(ruta_con_gong_tmp)
                # Validación de seguridad: no reemplazar si la duración quedó truncada respecto al audio base
                if dur_base > 0 and dur_tmp < (dur_base - 5.0):
                    print(f"⚠️ Audio ensamblado incompleto ({dur_tmp:.1f}s vs {dur_base:.1f}s base). Descartando temporal.")
                    if os.path.exists(ruta_con_gong_tmp):
                        try:
                            os.remove(ruta_con_gong_tmp)
                        except Exception:
                            pass
                    return ruta_audio

                if os.path.exists(ruta_con_gong):
                    try:
                        os.remove(ruta_con_gong)
                    except Exception:
                        pass
                os.replace(ruta_con_gong_tmp, ruta_con_gong)
                try:
                    print(f"🎵 Audio ensamblado con sonidos: Inicio ({os.path.basename(s_inicio)}) + Meditación ({dur_tmp:.1f}s) + Salida ({os.path.basename(s_salida)})")
                except Exception:
                    print("Audio ensamblado con sonidos: Inicio + Meditacion + Salida")
                return ruta_con_gong
        except Exception as e:
            print("Nota combinando gong con audio:", e)
        finally:
            if os.path.exists(ruta_con_gong_tmp):
                try:
                    os.remove(ruta_con_gong_tmp)
                except Exception:
                    pass
        return ruta_audio


def convertir_audio_a_pcm(ruta_audio: str) -> str:
    """Convierte cualquier archivo de audio (MP3, WAV, M4A) a PCM s16le 48kHz estéreo para PyTgCalls FileReader nativo."""
    if not os.path.exists(ruta_audio):
        return ruta_audio
    ruta_raw = ruta_audio.rsplit(".", 1)[0] + ".raw"
    try:
        if os.path.exists(ruta_raw) and os.path.getsize(ruta_raw) > 5000 and os.path.getmtime(ruta_raw) >= os.path.getmtime(ruta_audio):
            return ruta_raw
    except Exception:
        pass

    fbin = shutil.which("ffmpeg") or "ffmpeg"
    cmd = [
        fbin, "-y",
        "-i", ruta_audio,
        "-f", "s16le",
        "-ac", "2",
        "-ar", "48000",
        ruta_raw
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        if res.returncode == 0 and os.path.exists(ruta_raw) and os.path.getsize(ruta_raw) > 5000:
            print(f"Audio convertido exitosamente a PCM nativo: {ruta_raw} ({os.path.getsize(ruta_raw)} bytes)")
            return ruta_raw
    except Exception as e:
        print("Nota convirtiendo audio a PCM:", e)
    return ruta_audio


# Parámetros PCM de la grabación de voces entrantes (mono 48 kHz s16le: suficiente para voz, ~5.7 MB/min en crudo)
GRAB_SAMPLE_RATE = 48000
GRAB_CANALES = 1


def mezclar_pcm_s16le(chunks: list[bytes]) -> bytes:
    """Mezcla varios bloques PCM s16le (uno por participante/SSRC) en un solo bloque con saturación."""
    chunks = [c for c in chunks if c]
    if not chunks:
        return b""
    if len(chunks) == 1:
        return chunks[0]
    n = min(len(c) for c in chunks)
    n -= n % 2
    try:
        import audioop  # Disponible hasta Python 3.12 (runner de GitHub Actions)
        out = chunks[0][:n]
        for c in chunks[1:]:
            out = audioop.add(out, c[:n], 2)
        return out
    except ImportError:
        from array import array
        acumulado = array("h", chunks[0][:n])
        for c in chunks[1:]:
            otro = array("h", c[:n])
            for i in range(len(acumulado)):
                v = acumulado[i] + otro[i]
                acumulado[i] = 32767 if v > 32767 else (-32768 if v < -32768 else v)
        return acumulado.tobytes()


def asegurar_mp3_desde_raw(ruta_mp3: str) -> str:
    """Si existe un archivo .raw (PCM capturado de los frames entrantes), lo convierte a .mp3 para almacenamiento y Gemini."""
    ruta_raw = ruta_mp3.rsplit(".", 1)[0] + ".raw"
    if os.path.exists(ruta_raw) and os.path.getsize(ruta_raw) > 5000:
        fbin = shutil.which("ffmpeg") or "ffmpeg"
        cmd = [
            fbin, "-y",
            "-f", "s16le",
            "-ar", str(GRAB_SAMPLE_RATE),
            "-ac", str(GRAB_CANALES),
            "-i", ruta_raw,
            "-codec:a", "libmp3lame",
            "-b:a", "64k",
            ruta_mp3
        ]
        try:
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=900)
            if res.returncode == 0 and os.path.exists(ruta_mp3) and os.path.getsize(ruta_mp3) > 1000:
                print(f"Grabación convertida exitosamente de RAW a MP3: {ruta_mp3}")
                return ruta_mp3
        except Exception as e:
            print("Nota convirtiendo RAW a MP3:", e)
    return ruta_mp3


def generar_imagen_podio(fecha_str: str, duracion_min: int, total_personas: int, hubo_meditacion: bool, top_puntuales: list, ruta_salida: str = os.path.join(CARPETA_ASISTENCIAS, "podio_hoy.png")) -> str | None:
    try:
        from PIL import Image, ImageDraw, ImageFont
        dir_salida = os.path.dirname(ruta_salida)
        if dir_salida:
            os.makedirs(dir_salida, exist_ok=True)
        width, height = 1080, 1190
        img = Image.new("RGB", (width, height), color=(15, 23, 42))
        draw = ImageDraw.Draw(img)

        # Cargar fuentes compatibles
        font_title = font_sub = font_stats = font_badge = font_name = font_info = font_footer = None
        for font_candidate in ["segoeuib.ttf", "arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans.ttf"]:
            try:
                font_title = ImageFont.truetype(font_candidate, 36)
                font_sub = ImageFont.truetype(font_candidate, 22)
                font_stats = ImageFont.truetype(font_candidate, 20)
                font_badge = ImageFont.truetype(font_candidate, 28)
                font_name = ImageFont.truetype(font_candidate, 24)
                font_info = ImageFont.truetype(font_candidate, 18)
                font_footer = ImageFont.truetype(font_candidate, 18)
                break
            except Exception:
                continue
        if not font_title:
            font_title = font_sub = font_stats = font_badge = font_name = font_info = font_footer = ImageFont.load_default()

        # Header Box
        draw.rounded_rectangle([(40, 35), (1040, 165)], radius=20, fill=(30, 27, 75), outline=(79, 70, 229), width=2)
        draw.text((70, 55), "PODIO DE PUNTUALIDAD (TOP 9)", fill=(251, 191, 36), font=font_title)
        draw.text((70, 115), f"Fecha: {fecha_str} | Apertura: 7:56 PM • Comunidad", fill=(199, 210, 254), font=font_sub)

        # Stats Summary Box
        draw.rounded_rectangle([(40, 185), (1040, 255)], radius=15, fill=(30, 41, 59), outline=(51, 65, 85), width=2)
        med_txt = "Sí (+30 pts)" if hubo_meditacion else "No"
        stats_line = f"Duracion: {duracion_min} min   |   Asistentes: {total_personas} personas   |   Meditacion: {med_txt}"
        draw.text((70, 210), stats_line, fill=(241, 245, 249), font=font_stats)

        colors_top3 = [
            ((69, 26, 3), (245, 158, 11), (245, 158, 11), (15, 23, 42), "#1", (254, 243, 199)),
            ((30, 41, 59), (148, 163, 184), (148, 163, 184), (15, 23, 42), "#2", (241, 245, 249)),
            ((67, 20, 7), (217, 119, 6), (217, 119, 6), (15, 23, 42), "#3", (255, 237, 213)),
        ]

        y_start = 275
        row_h = 82
        row_gap = 10

        for i in range(9):
            top_y = y_start + i * (row_h + row_gap)
            bot_y = top_y + row_h
            if i < 3:
                bg, border, badge_bg, badge_txt, badge_label, info_color = colors_top3[i]
            else:
                bg = (24, 32, 47)
                border = (51, 65, 85)
                badge_bg = (30, 41, 59)
                badge_txt = (203, 213, 225)
                badge_label = f"#{i+1}"
                info_color = (148, 163, 184)

            draw.rounded_rectangle([(40, top_y), (1040, bot_y)], radius=16, fill=bg, outline=border, width=2)
            draw.rounded_rectangle([(55, top_y + 14), (160, bot_y - 14)], radius=10, fill=badge_bg)
            draw.text((85 if len(badge_label) == 2 else 75, top_y + 22), badge_label, fill=badge_txt, font=font_badge)

            if i < len(top_puntuales):
                p = top_puntuales[i]
                nombre = str(p.get("nombre", "Participante"))[:30]
                hora_str = ""
                pe = p.get("primera_entrada")
                if hasattr(pe, "strftime"):
                    hora_str = pe.strftime("%I:%M:%S %p")
                elif pe:
                    hora_str = str(pe)

                rango_str = str(p.get("rango", "Bronce")).split()[-1]
                pts = p.get("pts_hoy", 0)

                draw.text((185, top_y + 15), nombre, fill=(255, 255, 255), font=font_name)
                detalles = f"Entrada: {hora_str}"
                if pts:
                    detalles += f"   •   +{pts} pts hoy"
                if rango_str:
                    detalles += f"   •   Rango: {rango_str}"
                draw.text((185, top_y + 48), detalles, fill=info_color, font=font_info)
            else:
                draw.text((185, top_y + 26), "Lugar Disponible (Únete a las 7:56 PM)", fill=(100, 116, 139), font=font_name)

        draw.text((280, 1125), "¡Nos vemos mañana a las 7:56 PM! • Bot Oficial de Asistencia", fill=(148, 163, 184), font=font_footer)
        img.save(ruta_salida, "PNG")
        return ruta_salida
    except Exception as e:
        print("Nota generando imagen del podio:", e)
        return None


def generar_barra_progreso(segundos_actual: float, segundos_total: float, ancho: int = 14) -> str:
    if segundos_total <= 0:
        return "🔘" + "─" * (ancho - 1)
    ratio = max(0.0, min(1.0, segundos_actual / segundos_total))
    pos_bolita = int(round(ratio * (ancho - 1)))
    barra = ""
    for i in range(ancho):
        if i == pos_bolita:
            barra += "🔘"
        elif i < pos_bolita:
            barra += "━"
        else:
            barra += "─"
    return barra


def formatear_tiempo_mm_ss(segundos: float) -> str:
    s = max(0, int(round(segundos)))
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def generar_tag_pista(
    tipo: str = "MEDITACION",
    numero: str = "",
    video_id: str = "",
    titulo: str = "",
    maestro: str = "",
    pista_idx: int = 0,
    ruta_audio: str = "",
) -> str:
    """Genera un tag determinista y 100% único por pista para evitar colisiones de carátulas."""
    tipo_norm = str(tipo or "MEDITACION").strip().upper()
    es_msg = "MENSAJE" in tipo_norm
    tipo_tag = "mensaje" if es_msg else "meditacion"

    num_str = str(numero or "").strip()
    vid_str = str(video_id or "").strip()

    # Si es Pista #1 y tiene número oficial, preservar tag clásico para compatibilidad con pre-render
    if num_str and pista_idx == 0:
        return f"{tipo_tag}_{num_str}"

    pista_num = pista_idx + 1
    import unicodedata
    tit_norm = unicodedata.normalize('NFKD', str(titulo or "")).encode('ASCII', 'ignore').decode('utf-8').lower()
    tit_clean = re.sub(r"[^a-z0-9]", "", tit_norm)[:30]

    m_norm = unicodedata.normalize('NFKD', str(maestro or "")).encode('ASCII', 'ignore').decode('utf-8').lower()
    m_clean = re.sub(r"[^a-z0-9]", "", m_norm)[:20]

    aud_base = os.path.basename(ruta_audio or "").lower() if ruta_audio else ""

    raw_key = f"{tipo_tag}|{num_str}|{vid_str}|{tit_clean}|{m_clean}|{aud_base}|pista{pista_num}"
    import hashlib
    h_slug = hashlib.md5(raw_key.encode("utf-8", errors="ignore")).hexdigest()[:8]

    if num_str:
        return f"{tipo_tag}_pista{pista_num}_{num_str}_{h_slug}"
    elif vid_str:
        vid_safe = re.sub(r"[^a-zA-Z0-9_-]", "_", vid_str)[:16]
        return f"{tipo_tag}_pista{pista_num}_{vid_safe}_{h_slug}"
    elif tit_clean:
        return f"{tipo_tag}_pista{pista_num}_{tit_clean[:12]}_{h_slug}"
    else:
        return f"{tipo_tag}_pista{pista_num}_{h_slug}"


def generar_caratula_meditacion(
    numero: str,
    titulo: str,
    maestro: str,
    duracion_seg: float = 0.0,
    ruta_salida: str = None,
    tipo: str = "MEDITACION",
    video_id: str = None,
    pista_idx: int = 0,
    ruta_audio: str = None,
) -> str | None:
    dur_s = float(duracion_seg) if duracion_seg > 0 else 1800.0
    if 0 < dur_s <= 120.0:
        dur_s *= 60.0

    tipo_norm = str(tipo or "MEDITACION").strip().upper()
    tag = generar_tag_pista(
        tipo=tipo_norm,
        numero=numero,
        video_id=video_id,
        titulo=titulo,
        maestro=maestro,
        pista_idx=pista_idx,
        ruta_audio=ruta_audio,
    )

    # 1. Intentar reutilizar video animado MP4 si ya fue generado para esta pista específica
    if ruta_salida and ruta_salida.lower().endswith(".mp4"):
        ruta_mp4 = ruta_salida
    else:
        ruta_mp4 = os.path.join(CARPETA_MEDITACIONES, f"caratula_{tag}.mp4")

    # Si es Pista #1 oficial y no tiene archivo con tag pero existe con video_id
    if not os.path.exists(ruta_mp4) and video_id and pista_idx == 0:
        cand_vid = os.path.join(CARPETA_MEDITACIONES, f"caratula_mensaje_{video_id}.mp4")
        if os.path.exists(cand_vid):
            ruta_mp4 = cand_vid

    if os.path.exists(ruta_mp4) and os.path.getsize(ruta_mp4) > 50000:
        dur_existente = obtener_duracion_segundos(ruta_mp4)
        if abs(dur_existente - dur_s) <= 60.0 or dur_existente >= dur_s:
            print(f"🎬 Carátula de video MP4 ({tag}) ya existente y sincronizada ({dur_existente:.1f}s), reutilizando.")
            return ruta_mp4

    # 2. Generar video animado MP4 dinámico con reloj y barra de progreso animada en tiempo real
    try:
        from astronomia_luna import generar_video_meditacion_luna
        print(f"🎬 Generando video animado dinámico ({tag}) con barra de progreso y reloj ({dur_s:.1f}s)...")
        vid = generar_video_meditacion_luna(
            numero=numero,
            titulo=titulo,
            maestro=maestro,
            duracion_seg=dur_s,
            ruta_salida=ruta_mp4,
            tipo=tipo_norm,
        )
        if vid and os.path.exists(vid) and os.path.getsize(vid) > 50000:
            print(f"✅ Video animado dinámico ({tag}) generado exitosamente: {vid} ({round(os.path.getsize(vid)/(1024*1024), 2)} MB).")
            return vid
    except Exception as e_v:
        print(f"Nota generando video animado ({tag}), usando fallback a carátula estática:", e_v)

    # 3. Fallback a imagen estática JPG de alta calidad solo si ffmpeg falla completamente
    try:
        from astronomia_luna import generar_caratula_meditacion_luna
        ruta_jpg = os.path.join(CARPETA_MEDITACIONES, f"caratula_{tag}.jpg")
        return generar_caratula_meditacion_luna(
            numero=numero,
            titulo=titulo,
            maestro=maestro,
            duracion_seg=dur_s,
            progreso_seg=0.0,
            ruta_salida=ruta_jpg,
            tipo=tipo_norm,
        )
    except Exception as e:
        print(f"Nota generando carátula lunar ({tag}) con astronomia_luna:", e)
        return None


def pre_generar_caratulas_cola(cola: list[dict]) -> None:
    """Pre-genera en segundo plano las carátulas de video para todas las pistas en la cola para transición instantánea."""
    if not isinstance(cola, list):
        return
    for idx, item in enumerate(cola):
        if not isinstance(item, dict):
            continue
        try:
            inf = item.get("info") or {}
            num = inf.get("numero", "")
            tit = inf.get("titulo") or item.get("titulo", "")
            m = inf.get("maestro") or ("JESUS MARIO CARRILLO DURAN" if inf.get("es_mario") else "Alaniso")
            tipo = inf.get("tipo") or ("MENSAJE" if "MENSAJE" in str(tit).upper() else "MEDITACION")
            vid = inf.get("video_id") or ""
            r_aud = item.get("ruta") or ""
            dur = obtener_duracion_segundos(r_aud) if r_aud and os.path.exists(r_aud) else 1800.0
            if dur <= 0:
                dur = 1800.0
            generar_caratula_meditacion(
                numero=num,
                titulo=tit,
                maestro=m,
                duracion_seg=dur,
                tipo=tipo,
                video_id=vid,
                pista_idx=idx,
                ruta_audio=r_aud,
            )
        except Exception as e_pre:
            print(f"Nota pre-generando carátula pista {idx+1}:", e_pre)


def obtener_rango(puntos: int) -> str:
    if puntos >= 1800:
        return "💎 Diamante"
    if puntos >= 750:
        return "🥇 Oro"
    if puntos >= 250:
        return "🥈 Plata"
    return "🥉 Bronce"


def cargar_puntos() -> dict:
    if os.path.exists(RUTA_PUNTOS):
        try:
            with open(RUTA_PUNTOS, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print("Error leyendo puntos.json, inicializando nuevo:", e)
    return {"version": 2, "usuarios": {}}


def guardar_puntos(data: dict) -> None:
    os.makedirs(os.path.dirname(RUTA_PUNTOS), exist_ok=True)
    with open(RUTA_PUNTOS, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def generar_texto_miperfil(user_id: int, db_puntos: dict, user_nombre: str = "", username: str = "", es_admin: bool = False) -> str:
    if es_admin:
        nombre = user_nombre or "Administrador"
        return (
            f"👑 **PERFIL DE MODERACIÓN: {nombre}**\n"
            "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
            "🛡️ **Rol:** Administrador / Moderador de la Sala\n\n"
            "ℹ️ *Los administradores y moderadores están exentos del sistema de puntos y no participan en los rankings ni podios de puntualidad, garantizando una competencia justa y transparente para toda la comunidad.*"
        )

    usuarios = db_puntos.get("usuarios", {})
    str_uid = str(user_id)
    u = usuarios.get(str_uid)
    if not u:
        nombre = user_nombre or "Compañero"
        return (
            f"👤 **Perfil de Asistencia:** {nombre}\n\n"
            f"Aún no registras asistencias válidas en las llamadas.\n"
            f"¡Únete hoy a las 7:56 PM para ganar tus primeros puntos y subir de rango!"
        )
    nombre = u.get("nombre", user_nombre or "Usuario")
    pts_mes = u.get("puntos_mes", u.get("puntos_totales", 0))
    pts_tot = u.get("puntos_totales", 0)
    rango = obtener_rango(pts_tot)
    racha = u.get("racha_actual", 0)
    asistencias_mes = u.get("asistencias_mes", 0)
    asistencias_tot = u.get("asistencias_totales", 0)
    medallas = u.get("medallas", [])
    txt_medallas = "\n• " + "\n• ".join(medallas) if medallas else "Ninguna aún"

    return (
        f"👤 **FICHA DE USUARIO: {nombre}**\n"
        f"▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
        f"🎖️ **Rango actual:** {rango}\n"
        f"🏆 **Puntos del mes:** {pts_mes} pts\n"
        f"⏳ricos:** {pts_tot} pts\n"
        f"🔥 **Racha actual:** {racha} días consecutivos\n"
        f"📅 **Asistencias:** {asistencias_mes} este mes ({asistencias_tot} en total)\n\n"
        f"🏅 **Medallas obtenidas:**{txt_medallas}"
    )


def generar_texto_ranking(db_puntos: dict, admin_ids: set = None) -> str:
    usuarios = db_puntos.get("usuarios", {})
    if not usuarios:
        return "🏆 **Ranking Mensual:** Aún no hay registros de asistencia este mes."

    if admin_ids:
        usuarios_filtrados = [u for u in usuarios.values() if int(u.get("id", 0)) not in admin_ids]
    else:
        usuarios_filtrados = list(usuarios.values())

    if not usuarios_filtrados:
        return "🏆 **Ranking Mensual:** Aún no hay registros de participantes de la comunidad este mes."

    top = sorted(usuarios_filtrados, key=lambda x: x.get("puntos_mes", x.get("puntos_totales", 0)), reverse=True)[:10]
    lineas = [
        "🏆 **TOP 10 DE ASISTENCIA Y PUNTOS (ESTE MES)** 🏆",
        "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬",
    ]
    medallas_top = ["🥇", "🥈", "🥉"] + [f"{i}." for i in range(4, 11)]
    for i, u in enumerate(top):
        pts = u.get("puntos_mes", u.get("puntos_totales", 0))
        rango = obtener_rango(u.get("puntos_totales", 0))
        medallas = " ".join([m.split()[0] for m in u.get("medallas", [])])
        lineas.append(f"{medallas_top[i]} {rango} **{u['nombre']}** — {pts} pts {medallas}".strip())

    lineas.append("\n💡 Escribe `/puntos` para ver tus estadísticas personales.")
    return "\n".join("> " + line if line.strip() else ">" for line in lineas)


def generar_texto_reglas() -> str:
    return (
        "📜 **SISTEMA DE PUNTOS Y REGLAS DE LA COMUNIDAD**\n"
        "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
        "Cada noche a las 7:56 PM se abre la llamada diaria. ¡Participa y suma puntos!\n\n"
        "⏰ **PUNTUALIDAD:**\n"
        "• Entrar en los primeros 5 min: **+25 pts**\n"
        "• Entrar entre min 5 y 10: **+15 pts**\n\n"
        "🌟 **PERMANENCIA:**\n"
        "• Permanencia completa (>75% de la sesión): **+50 pts**\n"
        "• Asistencia parcial: **+20 a +35 pts**\n\n"
        "🎙️ **MICRÓFONO / VOZ:**\n"
        "• Hablar y aportar activamente: **+20 pts**\n\n"
        "🧘 **MEDITACIÓN DIARIA (8:32 PM):**\n"
        "• Participar en la meditación: **+30 pts**\n\n"
        "🔥 **RACHAS:**\n"
        "• Asistir días seguidos: **+5 pts extra por día consecutivo**\n\n"
        "🏅 **MEDALLAS ESPECIALES:**\n"
        "• 🛡️ *Puntualidad de Hierro:* 5 días seguidos en el podio (Top 9 de puntualidad).\n"
        "• 🎙️ *Voz de la Comunidad:* Hablar en 7 llamadas consecutivas.\n"
        "• 🧘 *Mente Serena:* Completar 10 meditaciones en el mes.\n"
        "• 👑 *Centinela:* Asistir a más del 90% de las reuniones del mes.\n\n"
        "👑 **ADMINISTRADORES Y MODERADORES:**\n"
        "• Los administradores y moderadores están exentos del sistema de puntos y no participan en rankings ni podios, garantizando una competencia comunitaria justa.\n\n"
        "✋ **TURNOS Y PARTICIPACIÓN:**\n"
        "• Escribe `/turno` en el grupo o levanta la mano ✋ en la sala para coordinar la palabra en orden.\n"
        "• Micrófonos 100% libres y sin cortes automáticos: cada participante gestiona su micrófono de forma responsable.\n\n"
        "📝 **MINUTAS Y ACTAS CON IA:**\n"
        "• Al finalizar la llamada, la IA de Google Gemini genera un resumen y acta oficial de la sesión.\n"
        "• Escribe `/buscar <palabra>` para encontrar temas tratados en llamadas anteriores.\n"
        "• Escribe `/acta [fecha]` para consultar el documento formal.\n\n"
        "👑 **GRABACIÓN (SOLO ADMINS):**\n"
        "• `/estadograbacion` — Consultar estado actual.\n"
        "• `/pausargrabacion` — Pausar grabación (ej. tema confidencial).\n"
        "• `/reanudargrabacion` — Reanudar grabación.\n"
        "• `/cancelargrabacion` — Cancelar y eliminar grabación de hoy.\n\n"
        "💎 **RANGOS:** Bronce (<250) | Plata (250+) | Oro (750+) | Diamante (1800+)\n"
        "¡Los 3 primeros del mes reciben mención de honor!"
    )


async def obtener_full_chat(client, entidad):
    for intento_fc in range(1, 4):
        try:
            if isinstance(entidad, Channel):
                full = await client(GetFullChannelRequest(entidad))
                return full.full_chat
            elif isinstance(entidad, Chat):
                full = await client(GetFullChatRequest(entidad.id))
                return full.full_chat
            return None
        except Exception as e_fc:
            print(f"Nota en obtener_full_chat (intento {intento_fc}/3): {type(e_fc).__name__}: {e_fc}")
            segs_fc = getattr(e_fc, "seconds", None) or (2 * intento_fc)
            if intento_fc < 3:
                await asyncio.sleep(min(int(segs_fc), 15))
    return None


def plural_personas(n: int) -> str:
    return f"{n} persona" if n == 1 else f"{n} personas"


async def obtener_todos_participantes_llamada(client, input_call) -> tuple[list, dict, dict]:
    """
    Obtiene TODOS los participantes conectados a la llamada de voz en Telegram
    (tanto oradores como oyentes silenciosos) usando GetGroupParticipantsRequest con paginación.
    Retorna (lista_participantes, dict_usuarios, dict_chats).
    """
    participantes_completos = []
    users_dict = {}
    chats_dict = {}
    offset = ""
    max_paginas = 15  # Hasta 1500 participantes

    for _ in range(max_paginas):
        try:
            res = await client(GetGroupParticipantsRequest(
                call=input_call,
                ids=[],
                sources=[],
                offset=offset,
                limit=100
            ))
            if not res or not getattr(res, "participants", None):
                break
            for p in res.participants:
                participantes_completos.append(p)
            for u in getattr(res, "users", []):
                users_dict[u.id] = u
            for c in getattr(res, "chats", []):
                chats_dict[c.id] = c
            next_off = getattr(res, "next_offset", "")
            if not next_off or next_off == offset:
                break
            offset = next_off
        except Exception as e:
            print("Nota obteniendo participantes con GetGroupParticipantsRequest:", e)
            break

    return participantes_completos, users_dict, chats_dict


def guardar_cola_hoy(cola: list[dict], fecha_destino: str = None) -> None:
    """Guarda la lista de reproducción del día en cola_hoy.json y meta_hoy.json."""
    try:
        os.makedirs(CARPETA_MEDITACIONES, exist_ok=True)
        tz_col = ZoneInfo("America/Bogota")
        ahora = datetime.now(tz_col)
        if ahora.hour < 4:
            ahora -= timedelta(days=1)
        fecha = fecha_destino or ahora.strftime("%d/%m/%Y")
        payload = {
            "fecha": fecha,
            "cola": cola
        }
        ruta_cola = os.path.join(CARPETA_MEDITACIONES, "cola_hoy.json")
        with open(ruta_cola, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        if cola:
            ruta_meta = os.path.join(CARPETA_MEDITACIONES, "meta_hoy.json")
            info_meta = dict(cola[0].get("info") or {})
            info_meta["fecha_tarea_admin"] = fecha
            if len(cola) > 1:
                info_meta["cola_audios"] = [c.get("info") for c in cola if c.get("info")]
            else:
                info_meta.pop("cola_audios", None)
            with open(ruta_meta, "w", encoding="utf-8") as fm:
                json.dump(info_meta, fm, ensure_ascii=False, indent=2)
    except Exception as e:
        print("Nota guardando cola_hoy.json:", e)


def guardar_cola_manana(cola: list[dict], fecha_destino: str = None) -> None:
    """Guarda la lista de reproducción programada para mañana en cola_manana.json y meta_manana.json."""
    try:
        os.makedirs(CARPETA_MEDITACIONES, exist_ok=True)
        tz_col = ZoneInfo("America/Bogota")
        ahora = datetime.now(tz_col)
        if ahora.hour < 4:
            ahora -= timedelta(days=1)
        fecha = fecha_destino or (ahora + timedelta(days=1)).strftime("%d/%m/%Y")
        payload = {
            "fecha": fecha,
            "cola": cola
        }
        ruta_manana = os.path.join(CARPETA_MEDITACIONES, "cola_manana.json")
        with open(ruta_manana, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        if cola:
            ruta_meta_manana = os.path.join(CARPETA_MEDITACIONES, "meta_manana.json")
            info_meta = dict(cola[0].get("info") or {})
            info_meta["fecha_tarea_admin"] = fecha
            if len(cola) > 1:
                info_meta["cola_audios"] = [c.get("info") for c in cola if c.get("info")]
            else:
                info_meta.pop("cola_audios", None)
            with open(ruta_meta_manana, "w", encoding="utf-8") as fm:
                json.dump(info_meta, fm, ensure_ascii=False, indent=2)
    except Exception as e:
        print("Nota guardando cola_manana.json:", e)


def cargar_cola_hoy() -> list[dict]:
    """Carga y valida los audios previamente guardados en cola_hoy.json o promociona cola_manana.json si corresponde a hoy."""
    try:
        tz_col = ZoneInfo("America/Bogota")
        ahora = datetime.now(tz_col)
        if ahora.hour < 4:
            ahora -= timedelta(days=1)
        hoy_str = ahora.strftime("%d/%m/%Y")

        # 1. Si existe cola_manana.json y su fecha coincide con HOY, promocionarla a la lista de hoy
        ruta_manana = os.path.join(CARPETA_MEDITACIONES, "cola_manana.json")
        if os.path.exists(ruta_manana):
            try:
                with open(ruta_manana, "r", encoding="utf-8") as fm:
                    d_manana = json.load(fm)
                fecha_m = d_manana.get("fecha") if isinstance(d_manana, dict) else None
                lista_m = d_manana.get("cola", []) if isinstance(d_manana, dict) else (d_manana if isinstance(d_manana, list) else [])
                if fecha_m == hoy_str and lista_m:
                    validos_m = [
                        d for d in lista_m
                        if isinstance(d, dict) and d.get("ruta")
                        and os.path.exists(d["ruta"]) and os.path.getsize(d["ruta"]) > 5000
                    ]
                    if validos_m:
                        print(f"Promocionando {len(validos_m)} audios de cola_manana.json a la lista oficial de hoy ({hoy_str}).")
                        guardar_cola_hoy(validos_m, fecha_destino=hoy_str)
                        try:
                            os.remove(ruta_manana)
                        except Exception:
                            pass
                        return validos_m
            except Exception as em:
                print("Nota procesando cola_manana.json:", em)

        # 2. Revisar cola_hoy.json
        ruta_cola = os.path.join(CARPETA_MEDITACIONES, "cola_hoy.json")
        if os.path.exists(ruta_cola):
            with open(ruta_cola, "r", encoding="utf-8") as f:
                datos = json.load(f)
            if isinstance(datos, dict):
                fecha_guardada = datos.get("fecha")
                if fecha_guardada == hoy_str:
                    lista = datos.get("cola", [])
                    validos = [
                        d for d in lista
                        if isinstance(d, dict) and d.get("ruta")
                        and os.path.exists(d["ruta"]) and os.path.getsize(d["ruta"]) > 5000
                    ]
                    if validos:
                        return validos
            elif isinstance(datos, list):
                # Compatibilidad hacia atrás: verificar si fue modificado en la fecha de hoy
                mtime = os.path.getmtime(ruta_cola)
                dt_mod = datetime.fromtimestamp(mtime, tz_col)
                if dt_mod.strftime("%d/%m/%Y") == hoy_str:
                    validos = [
                        d for d in datos
                        if isinstance(d, dict) and d.get("ruta")
                        and os.path.exists(d["ruta"]) and os.path.getsize(d["ruta"]) > 5000
                    ]
                    if validos:
                        return validos
    except Exception as e:
        print("Nota cargando cola_hoy.json:", e)
    return []


def obtener_pista_oficial_3am(ahora: datetime | None = None) -> dict | None:
    """
    Obtiene de forma determinista e inquebrantable la Pista #1 oficial programada a las 3:00 AM para el día actual.
    Jerarquía de resolución:
    1. Si existe meta_hoy.json con fecha de HOY y un override explícito de administrador (admin_override=True), lo respeta.
    2. En cualquier otro caso, usa el número oficial del calendario matemático de las 3:00 AM (obtener_numero_meditacion_fecha).
    Retorna el diccionario de pista listo para ser Pista #1 en cola_reproduccion, con 'es_oficial_3am': True.
    """
    try:
        os.makedirs(CARPETA_MEDITACIONES, exist_ok=True)
        tz_col = ZoneInfo("America/Bogota")
        if ahora is None:
            ahora = datetime.now(tz_col)
            if ahora.hour < 4:
                ahora -= timedelta(days=1)
        hoy_str = ahora.strftime("%d/%m/%Y")
        hoy_iso = ahora.strftime("%Y-%m-%d")

        from schedule_meditaciones import obtener_tipo_y_numero_fecha
        tipo_oficial, num_oficial = obtener_tipo_y_numero_fecha(ahora.date())
        info_oficial = None

        ruta_meta = os.path.join(CARPETA_MEDITACIONES, "meta_hoy.json")
        if os.path.exists(ruta_meta):
            try:
                with open(ruta_meta, "r", encoding="utf-8") as fm:
                    meta = json.load(fm)
                f_meta = meta.get("fecha_tarea_admin") or meta.get("fecha_iso")
                if f_meta and (f_meta == hoy_str or f_meta == hoy_iso):
                    if meta.get("admin_override") and meta.get("numero") and meta.get("tipo"):
                        num_oficial = int(meta["numero"])
                        tipo_oficial = str(meta["tipo"]).upper()
                        info_oficial = dict(meta)
                    elif str(meta.get("numero", "")).strip() == str(num_oficial):
                        if meta.get("tipo"):
                            tipo_oficial = str(meta["tipo"]).upper()
                        info_oficial = dict(meta)
            except Exception as e_m:
                print("Nota leyendo meta_hoy.json en obtener_pista_oficial_3am:", e_m)

        if not info_oficial:
            info_oficial = identificar_audio_catalogo(f"{tipo_oficial.lower()} {num_oficial}") or {
                "numero": num_oficial,
                "tipo": tipo_oficial,
                "titulo": f"{tipo_oficial.title()} #{num_oficial}",
                "fecha": ahora.strftime("%d/%m/%y"),
                "maestro": "Alaniso",
                "detectado_como": tipo_oficial,
            }

        info_oficial.pop("cola_audios", None)
        info_oficial["fecha_tarea_admin"] = hoy_str
        info_oficial["fecha_iso"] = hoy_iso
        info_oficial["es_oficial_3am"] = True
        info_oficial["es_adicional"] = False
        info_oficial["es_mario"] = False

        print(f"🌟 Asegurando Pista #1 Oficial de las 3:00 AM: {tipo_oficial} #{num_oficial} (para hoy {hoy_str})...")
        r_drive = obtener_o_descargar_audio(tipo_oficial, int(num_oficial))
        if r_drive and os.path.exists(r_drive) and os.path.getsize(r_drive) > 5000:
            return {
                "ruta": r_drive,
                "info": info_oficial,
                "titulo": info_oficial.get("titulo", f"{tipo_oficial} #{num_oficial}"),
                "es_oficial_3am": True,
            }
    except Exception as e_of:
        print("Nota en obtener_pista_oficial_3am:", e_of)
    return None


def obtener_pista_meditacion_pareja_3am(ahora: datetime | None = None) -> dict | None:
    """
    Para los días del Mensaje #1101 al #1113 (29 nov al 11 dic 2026), construye y descarga
    de forma determinista la Pista #2 oficial: la Meditación del MISMO número, programada para
    reproducirse automáticamente 30 minutos después de finalizar el Mensaje #N.
    """
    try:
        os.makedirs(CARPETA_MEDITACIONES, exist_ok=True)
        tz_col = ZoneInfo("America/Bogota")
        if ahora is None:
            ahora = datetime.now(tz_col)
            if ahora.hour < 4:
                ahora -= timedelta(days=1)
        hoy_str = ahora.strftime("%d/%m/%Y")
        hoy_iso = ahora.strftime("%Y-%m-%d")

        from schedule_meditaciones import (
            obtener_tipo_y_numero_fecha,
            es_dia_con_meditacion_pareja,
            ESPERA_MEDITACION_PAREJA_MIN,
        )
        tipo_oficial, num_oficial = obtener_tipo_y_numero_fecha(ahora.date())

        # Respetar override explícito de administrador si cambió el audio principal fuera de 1101..1113
        ruta_meta = os.path.join(CARPETA_MEDITACIONES, "meta_hoy.json")
        if os.path.exists(ruta_meta):
            try:
                with open(ruta_meta, "r", encoding="utf-8") as fm:
                    meta = json.load(fm)
                f_meta = meta.get("fecha_tarea_admin") or meta.get("fecha_iso")
                if f_meta and (f_meta == hoy_str or f_meta == hoy_iso) and meta.get("admin_override"):
                    if meta.get("numero") and meta.get("tipo"):
                        num_oficial = int(meta["numero"])
                        tipo_oficial = str(meta["tipo"]).upper()
            except Exception:
                pass

        if not es_dia_con_meditacion_pareja(tipo_oficial, num_oficial):
            return None

        info_med = identificar_audio_catalogo(f"meditacion {num_oficial}") or {
            "numero": int(num_oficial),
            "tipo": "MEDITACION",
            "titulo": f"Meditación #{num_oficial}",
            "fecha": ahora.strftime("%d/%m/%y"),
            "maestro": "Alaniso",
            "detectado_como": "MEDITACION",
        }
        info_med = dict(info_med)
        info_med.pop("cola_audios", None)
        info_med["tipo"] = "MEDITACION"
        info_med["numero"] = int(num_oficial)
        info_med["fecha_tarea_admin"] = hoy_str
        info_med["fecha_iso"] = hoy_iso
        info_med["es_oficial_3am"] = False
        info_med["es_oficial_pareja_30m"] = True
        info_med["es_adicional"] = True
        info_med["es_mario"] = False
        info_med["espera_post_meditacion_min"] = ESPERA_MEDITACION_PAREJA_MIN

        print(f"🧘 Asegurando Pista #2 Oficial (+{ESPERA_MEDITACION_PAREJA_MIN} min): MEDITACION #{num_oficial} (para hoy {hoy_str})...")
        r_drive = obtener_o_descargar_audio("MEDITACION", int(num_oficial))
        if r_drive and os.path.exists(r_drive) and os.path.getsize(r_drive) > 5000:
            return {
                "ruta": r_drive,
                "info": info_med,
                "titulo": info_med.get("titulo", f"Meditación #{num_oficial}"),
                "es_oficial_3am": False,
                "es_oficial_pareja_30m": True,
            }
    except Exception as e_mp:
        print("Nota en obtener_pista_meditacion_pareja_3am:", e_mp)
    return None


_PREFIJOS_PUBLICACION_IGNORADA = (
    "📺", "🎬", "🎧", "📝", "📸",
    "✅", "📢", "🕊️", "▶️", "🔍", "📋", "🧘✨", "🎙️", "ℹ️", "⚠️", "⛔", "[", "🔴", "⚪",
)

_MARCADORES_PUBLICACION_IGNORADA = (
    "CAPTURADO DEL",
    "MENSAJE ESPECIAL GUARDADO",
    "TEXTO DEL CLIP",
    "RADIO3",
    "VOXORBITA",
    "AUDIO MP3 ·",
    "TRAMO:",
    "DETECTADO POR:",
    "CAPTURADO POR:",
    "CANAL DE TV ALANISO",
    "DESDE GOOGLE DRIVE",
    "OBTENIDOS DESDE",
    "BUSCANDO AUDIO",
    "TAREA DEL DÍA",
    "TAREA DEL DIA",
    "LISTA DE REPRODUCCIÓN",
    "PROGRAMADOS PARA REPRODUCIRSE",
)


def es_publicacion_o_clip_ignorado(texto: str, nombre_archivo: str = "") -> bool:
    """Devuelve True si el texto o archivo corresponde a una publicación, captura/clip o mensaje automático."""
    texto_raw = (texto or "").strip()
    if texto_raw and any(texto_raw.startswith(p) for p in _PREFIJOS_PUBLICACION_IGNORADA):
        return True
    combinado_up = f"{texto_raw} {nombre_archivo or ''}".upper()
    return any(k in combinado_up for k in _MARCADORES_PUBLICACION_IGNORADA)


def _es_stream_ended_video(update) -> bool:
    """Devuelve True si un evento StreamEnded corresponde exclusivamente al fin de la pista de video."""
    st = getattr(update, "stream_type", None)
    if st is None:
        return False
    nombre = str(getattr(st, "name", "") or "").upper()
    return "VIDEO" in nombre or str(st).upper().endswith("VIDEO")


async def sincronizar_cola_con_render_y_grupo(client, entidad, cola_actual: list, hoy_str: str | None = None) -> list[dict]:
    """
    Sincroniza la cola de reproducción local (en GitHub Actions) con:
    1) La Pista #1 Oficial programada a las 3:00 AM (prioridad absoluta e inquebrantable).
    2) El endpoint /estado_cola de Render (https://bot-meditaciones.onrender.com/estado_cola).
    3) Los últimos 50 mensajes del grupo en Telegram (detectando audios adicionales del Maestro Mario Carrillo subidos hoy).
    Garantiza SIEMPRE que la Meditación Oficial de las 3:00 AM sea Pista #1 y cualquier otro audio sea Pista #2+.
    """
    try:
        os.makedirs(CARPETA_MEDITACIONES, exist_ok=True)
        tz_col = ZoneInfo("America/Bogota")
        ahora = datetime.now(tz_col)
        if ahora.hour < 4:
            ahora -= timedelta(days=1)
        if not hoy_str:
            hoy_str = ahora.strftime("%d/%m/%Y")

        from schedule_meditaciones import (
            obtener_tipo_y_numero_fecha,
            es_dia_con_meditacion_pareja,
            ESPERA_MEDITACION_PAREJA_MIN,
        )
        tipo_oficial_3am, num_oficial_3am = obtener_tipo_y_numero_fecha(ahora.date())
        requiere_pareja_30m = es_dia_con_meditacion_pareja(tipo_oficial_3am, num_oficial_3am)

        def _es_pista_oficial_3am(item_p: dict) -> bool:
            if not isinstance(item_p, dict):
                return False
            inf_p = item_p.get("info") or {}
            if item_p.get("es_oficial_pareja_30m") or inf_p.get("es_oficial_pareja_30m"):
                return False
            if item_p.get("es_oficial_3am"):
                return True
            if inf_p.get("es_oficial_3am"):
                return True
            if inf_p.get("es_mario") or inf_p.get("es_adicional"):
                return False
            num_p = str(inf_p.get("numero") or "").strip()
            tipo_p = str(inf_p.get("tipo") or "").strip().upper()
            return bool(num_p and num_p == str(num_oficial_3am) and (not tipo_p or tipo_p == tipo_oficial_3am))

        def _es_pista_pareja_30m(item_p: dict) -> bool:
            if not isinstance(item_p, dict):
                return False
            inf_p = item_p.get("info") or {}
            if item_p.get("es_oficial_pareja_30m") or inf_p.get("es_oficial_pareja_30m"):
                return True
            if not requiere_pareja_30m or inf_p.get("es_mario"):
                return False
            num_p = str(inf_p.get("numero") or "").strip()
            tipo_p = str(inf_p.get("tipo") or "").strip().upper()
            return bool(num_p == str(num_oficial_3am) and "MEDITACI" in tipo_p)

        import unicodedata
        def _norm_tit_cmp(texto: str) -> str:
            if not texto:
                return ""
            t = unicodedata.normalize('NFKD', str(texto).lower()).encode('ASCII', 'ignore').decode('utf-8')
            for w in ["mensaje", "meditacion", "del", "maestro", "carrillo", "duran", "jesus", "alaniso", "de", "la", "el", "los", "las", "en"]:
                t = re.sub(rf"\b{w}\b", " ", t)
            return re.sub(r"[^a-z0-9]", "", t)

        def _ya_en_cola(inf_cand: dict, tit_cand: str = "", msg_id_cand: int | None = None) -> bool:
            vid_c = str((inf_cand or {}).get("video_id") or "").strip()
            mid_c = str(msg_id_cand or (inf_cand or {}).get("msg_id_audio") or "").strip()
            num_c = str((inf_cand or {}).get("numero") or "").strip()
            tipo_c = str((inf_cand or {}).get("tipo") or "").strip().upper()
            tit_c_norm = _norm_tit_cmp(tit_cand or (inf_cand or {}).get("titulo") or "")
            for it_ex in cola_actual:
                inf_ex = it_ex.get("info") or {}
                if vid_c and str(inf_ex.get("video_id") or "").strip() == vid_c:
                    return True
                if mid_c and str(inf_ex.get("msg_id_audio") or "").strip() == mid_c:
                    return True
                num_ex = str(inf_ex.get("numero") or "").strip()
                tipo_ex = str(inf_ex.get("tipo") or "").strip().upper()
                if num_c and num_ex == num_c and tipo_ex == tipo_c:
                    return True
                # No confundir MENSAJE #N con MEDITACION #N por coincidencia parcial de título
                if num_c and num_ex and tipo_c and tipo_ex and tipo_c != tipo_ex:
                    continue
                tit_ex_norm = _norm_tit_cmp(it_ex.get("titulo") or inf_ex.get("titulo") or "")
                if tit_c_norm and tit_ex_norm and len(tit_c_norm) > 5:
                    if tit_c_norm == tit_ex_norm or tit_c_norm in tit_ex_norm or tit_ex_norm in tit_c_norm:
                        return True
                    if len(tit_c_norm) >= 12 and len(tit_ex_norm) >= 12 and tit_c_norm[:12] == tit_ex_norm[:12]:
                        return True
            return False

        hubo_cambios = False

        # 0. BLINDAJE INQUEBRANTABLE: Garantizar Pista #1 Oficial de las 3:00 AM y (para 1101..1113) Pista #2 Meditación (+30 min)
        if not any(_es_pista_oficial_3am(it) for it in cola_actual):
            pista_3am = await asyncio.to_thread(obtener_pista_oficial_3am, ahora)
            if pista_3am:
                cola_actual.insert(0, pista_3am)
                hubo_cambios = True
                print(f"🛡️ Blindaje 3:00 AM: Pista #1 oficial insertada al frente -> {pista_3am.get('titulo')}")

        if requiere_pareja_30m and not any(_es_pista_pareja_30m(it) for it in cola_actual):
            pista_pareja = await asyncio.to_thread(obtener_pista_meditacion_pareja_3am, ahora)
            if pista_pareja:
                pos_ins = 1 if cola_actual and _es_pista_oficial_3am(cola_actual[0]) else len(cola_actual)
                cola_actual.insert(pos_ins, pista_pareja)
                hubo_cambios = True
                print(f"🛡️ Blindaje 3:00 AM (+{ESPERA_MEDITACION_PAREJA_MIN} min): Meditación pareja #{num_oficial_3am} insertada -> {pista_pareja.get('titulo')}")

        # 1. Consultar /estado_cola en Render
        def _fetch_estado_render():
            try:
                url_r = "https://bot-meditaciones.onrender.com/estado_cola"
                req_r = urllib.request.Request(url_r, headers={"User-Agent": "LlamadaSync"})
                with urllib.request.urlopen(req_r, timeout=6) as r:
                    return json.loads(r.read().decode("utf-8"))
            except Exception:
                return {}

        datos_render = await asyncio.to_thread(_fetch_estado_render)
        if isinstance(datos_render, dict) and datos_render.get("status") == "ok" and datos_render.get("fecha") == hoy_str:
            items_remotos = []
            vistos_r_keys = set()
            def _key_remoto(inf_obj: dict) -> str:
                vid_k = str(inf_obj.get("video_id") or "").strip().lower()
                if vid_k:
                    return f"vid:{vid_k}"
                num_k = str(inf_obj.get("numero") or "").strip()
                tipo_k = str(inf_obj.get("tipo") or "").strip().lower()
                if num_k:
                    return f"{tipo_k}:{num_k}"
                return _norm_tit_cmp(inf_obj.get("titulo") or "").strip().lower()
            for c_rem in (datos_render.get("cola_hoy") or []):
                if isinstance(c_rem, dict) and c_rem.get("info"):
                    inf_c = c_rem["info"]
                    k_c = _key_remoto(inf_c)
                    if k_c and k_c not in vistos_r_keys:
                        vistos_r_keys.add(k_c)
                        items_remotos.append(inf_c)
            info_h_rem = datos_render.get("info_hoy") or {}
            for c_aud in (info_h_rem.get("cola_audios") or []):
                if isinstance(c_aud, dict):
                    k_c = _key_remoto(c_aud)
                    if k_c and k_c not in vistos_r_keys:
                        vistos_r_keys.add(k_c)
                        items_remotos.append(c_aud)

            for inf_r in items_remotos:
                if _ya_en_cola(inf_r):
                    continue
                vid_r = str(inf_r.get("video_id") or "").strip()
                mid_r = inf_r.get("msg_id_audio")
                ruta_local_r = None

                if vid_r:
                    for cand_nom in (f"yt_clean_{vid_r}.mp3", f"yt_dl_{vid_r}.mp3"):
                        cand_yt = os.path.join(CARPETA_MEDITACIONES, cand_nom)
                        if os.path.exists(cand_yt) and os.path.getsize(cand_yt) > 5000:
                            ruta_local_r = cand_yt
                            break

                if not ruta_local_r and mid_r:
                    try:
                        msg_tg = await client.get_messages(entidad, ids=int(mid_r))
                        if msg_tg and (msg_tg.audio or msg_tg.voice or msg_tg.document):
                            dest_dl = os.path.join(CARPETA_MEDITACIONES, f"yt_clean_{vid_r or mid_r}.mp3")
                            await client.download_media(msg_tg, file=dest_dl)
                            if os.path.exists(dest_dl) and os.path.getsize(dest_dl) > 5000:
                                ruta_local_r = dest_dl
                    except Exception as e_dl_r:
                        print(f"Nota descargando msg_id_audio={mid_r} desde grupo:", e_dl_r)

                if not ruta_local_r and vid_r:
                    dest_cdn = os.path.join(CARPETA_MEDITACIONES, f"yt_clean_{vid_r}.mp3")
                    for rama_cdn in ("media-cache", "main"):
                        try:
                            url_raw_git = f"https://raw.githubusercontent.com/arguellosolanogerardo-cloud/llamada-telegram/{rama_cdn}/data/meditaciones/yt_clean_{vid_r}.mp3"
                            req_c = urllib.request.Request(url_raw_git, headers={"User-Agent": "LlamadaSync"})
                            with urllib.request.urlopen(req_c, timeout=30) as r_c:
                                if r_c.status == 200:
                                    with open(dest_cdn, "wb") as f_cdn:
                                        while True:
                                            chunk = r_c.read(65536)
                                            if not chunk:
                                                break
                                            f_cdn.write(chunk)
                            if os.path.exists(dest_cdn) and os.path.getsize(dest_cdn) > 5000:
                                ruta_local_r = dest_cdn
                                break
                        except Exception as e_cdn:
                            print(f"Nota descargando vid={vid_r} desde GitHub CDN ({rama_cdn}) en llamada:", e_cdn)

                if not ruta_local_r and vid_r:
                    try:
                        from bot_comandos import descargar_audio_youtube_robusto as _dl_yt_sync
                        r_yt, _ = await asyncio.to_thread(_dl_yt_sync, vid_r, inf_r.get("titulo", ""), None, False)
                        if r_yt and os.path.exists(r_yt) and os.path.getsize(r_yt) > 5000:
                            ruta_local_r = r_yt
                    except Exception as e_yt_sync:
                        print(f"Nota descargando vid={vid_r} directo desde YouTube en llamada:", e_yt_sync)

                if not ruta_local_r and inf_r.get("numero") and inf_r.get("tipo") and not inf_r.get("es_mario"):
                    try:
                        r_drv = obtener_o_descargar_audio(inf_r["tipo"], int(inf_r["numero"]))
                        if r_drv and os.path.exists(r_drv) and os.path.getsize(r_drv) > 5000:
                            ruta_local_r = r_drv
                    except Exception:
                        pass

                if ruta_local_r and os.path.exists(ruta_local_r) and os.path.getsize(ruta_local_r) > 5000:
                    inf_copia = dict(inf_r)
                    if str(inf_copia.get("numero") or "").strip() != str(num_oficial_3am):
                        inf_copia["es_adicional"] = True
                    cola_actual.append({
                        "ruta": ruta_local_r,
                        "info": inf_copia,
                        "titulo": inf_copia.get("titulo") or f"Pista #{len(cola_actual) + 1}"
                    })
                    hubo_cambios = True
                    print(f"🔄 Pista sincronizada desde Render (/estado_cola): {inf_copia.get('titulo')} -> {ruta_local_r}")

        # 2. Escanear los últimos 50 mensajes del grupo buscando audios adicionales subidos hoy (incluso por BOT_ID)
        audios_extra_grupo = []
        try:
            async for msg_g in client.iter_messages(entidad, limit=50):
                if not (msg_g.audio or msg_g.voice or (msg_g.document and getattr(msg_g.document, "mime_type", "") and "audio" in msg_g.document.mime_type)):
                    continue
                txt_g = (msg_g.raw_text or "").strip()
                if es_publicacion_o_clip_ignorado(txt_g):
                    continue
                txt_g_up = txt_g.upper()
                es_msg_oficial_bot = bool(BOT_ID and getattr(msg_g, "sender_id", None) == BOT_ID)
                es_adicional_mario = (
                    (
                        "AUDIO ADICIONAL PREPARADO PARA SONAR" in txt_g_up
                        or "ENCOLADO +30 MIN" in txt_g_up
                    )
                    or (
                        es_msg_oficial_bot
                        and "MENSAJE DEL MAESTRO JESUS MARIO CARRILLO" in txt_g_up
                    )
                )
                if not es_adicional_mario:
                    continue
                fecha_m = extraer_fecha_de_texto(txt_g, fecha_referencia=msg_g.date)
                if not fecha_m and msg_g.date:
                    dt_m = msg_g.date.astimezone(tz_col) if msg_g.date.tzinfo else msg_g.date.replace(tzinfo=tz_col)
                    if dt_m.hour < 4:
                        dt_m -= timedelta(days=1)
                    fecha_m = dt_m.strftime("%d/%m/%Y")
                if fecha_m == hoy_str:
                    audios_extra_grupo.append(msg_g)
        except Exception as e_sc_g:
            print("Nota escaneando grupo para audios adicionales:", e_sc_g)

        for m_ext in reversed(audios_extra_grupo):
            txt_ext = (m_ext.raw_text or "").strip()
            m_tit = re.search(r"«([^»]+)»", txt_ext)
            tit_ext = m_tit.group(1).strip() if m_tit else (getattr(m_ext.audio, "title", "") or getattr(m_ext.audio, "file_name", "") or f"Mensaje Maestro Mario Carrillo #{m_ext.id}")
            m_yt = re.search(r"(?:v=|\/)([a-zA-Z0-9_-]{11})", txt_ext)
            vid_ext = m_yt.group(1) if m_yt else ""
            inf_cand = {
                "numero": "",
                "tipo": "MENSAJE",
                "titulo": tit_ext,
                "maestro": "JESUS MARIO CARRILLO DURAN",
                "fecha": hoy_str,
                "fecha_tarea_admin": hoy_str,
                "es_mario": True,
                "es_adicional": True,
                "espera_post_meditacion_min": 30,
                "msg_id_audio": m_ext.id,
                "video_id": vid_ext
            }
            if _ya_en_cola(inf_cand, tit_cand=tit_ext, msg_id_cand=m_ext.id):
                continue
            dest_ext = os.path.join(CARPETA_MEDITACIONES, f"meditacion_extra_{m_ext.id}.mp3")
            if not (os.path.exists(dest_ext) and os.path.getsize(dest_ext) > 5000):
                try:
                    await client.download_media(m_ext, file=dest_ext)
                except Exception as e_dl_ext:
                    print(f"Nota descargando audio adicional msg={m_ext.id}:", e_dl_ext)
            if os.path.exists(dest_ext) and os.path.getsize(dest_ext) > 5000:
                cola_actual.append({
                    "ruta": dest_ext,
                    "info": inf_cand,
                    "titulo": tit_ext
                })
                hubo_cambios = True
                print(f"🔄 Audio adicional detectado en el grupo y encolado para hoy: «{tit_ext}» (msg_id={m_ext.id})")

        # 3. Deduplicación global exhaustiva y garantía inquebrantable de Pista #1
        cola_limpia = []
        vistos_vid = set()
        vistos_mid = set()
        vistos_num_tipo = set()
        vistos_tit_norm = set()

        for it_c in cola_actual:
            if not isinstance(it_c, dict):
                continue
            inf_c = it_c.get("info") or {}
            vid_c = str(inf_c.get("video_id") or "").strip()
            mid_c = str(inf_c.get("msg_id_audio") or "").strip()
            num_c = str(inf_c.get("numero") or "").strip()
            tipo_c = str(inf_c.get("tipo") or "").strip().upper()
            t_norm = _norm_tit_cmp(it_c.get("titulo") or inf_c.get("titulo") or "")

            if _es_pista_oficial_3am(it_c) or _es_pista_pareja_30m(it_c):
                if num_c and f"{tipo_c}_{num_c}" in vistos_num_tipo:
                    hubo_cambios = True
                    continue
                cola_limpia.append(it_c)
                if vid_c: vistos_vid.add(vid_c)
                if num_c: vistos_num_tipo.add(f"{tipo_c}_{num_c}")
                if t_norm: vistos_tit_norm.add(t_norm)
                continue

            es_dup = False
            if vid_c and vid_c in vistos_vid:
                es_dup = True
            elif mid_c and mid_c in vistos_mid:
                es_dup = True
            elif num_c and f"{tipo_c}_{num_c}" in vistos_num_tipo:
                es_dup = True
            elif t_norm and len(t_norm) > 5 and any(t_norm == vn or t_norm in vn or vn in t_norm or (len(t_norm) >= 12 and len(vn) >= 12 and t_norm[:12] == vn[:12]) for vn in vistos_tit_norm):
                es_dup = True

            if es_dup:
                hubo_cambios = True
                print(f"🗑️ Descartando audio duplicado en cola_actual: {it_c.get('titulo')}")
                continue

            if vid_c: vistos_vid.add(vid_c)
            if mid_c: vistos_mid.add(mid_c)
            if num_c: vistos_num_tipo.add(f"{tipo_c}_{num_c}")
            if t_norm: vistos_tit_norm.add(t_norm)
            cola_limpia.append(it_c)

        if len(cola_limpia) > 1:
            pistas_3am = [c for c in cola_limpia if _es_pista_oficial_3am(c)]
            pistas_pareja = [c for c in cola_limpia if _es_pista_pareja_30m(c) and not _es_pista_oficial_3am(c)]
            adicionales = [c for c in cola_limpia if not _es_pista_oficial_3am(c) and not _es_pista_pareja_30m(c)]
            if pistas_3am:
                for pp in pistas_pareja:
                    if isinstance(pp.get("info"), dict):
                        pp["info"]["es_oficial_pareja_30m"] = True
                        pp["info"]["es_adicional"] = True
                        if not pp["info"].get("espera_post_meditacion_min"):
                            pp["info"]["espera_post_meditacion_min"] = ESPERA_MEDITACION_PAREJA_MIN
                for ad in adicionales:
                    if isinstance(ad.get("info"), dict):
                        ad["info"]["es_adicional"] = True
                cola_limpia = [pistas_3am[0]] + pistas_pareja[:1] + adicionales

        if cola_actual != cola_limpia:
            cola_actual[:] = cola_limpia
            hubo_cambios = True

        if hubo_cambios and cola_actual:
            guardar_cola_hoy(cola_actual, fecha_destino=hoy_str)
            if len(cola_actual) > 1:
                asyncio.create_task(asyncio.to_thread(pre_generar_caratulas_cola, list(cola_actual)))
    except Exception as e_sync_all:
        print("Nota en sincronizar_cola_con_render_y_grupo:", e_sync_all)
    return cola_actual


async def buscar_audio_meditacion(client, entidad, admin_ids) -> tuple[str | None, dict | None, list[dict]]:
    """
    Resuelve la lista de reproducción de hoy con PRIORIDAD ABSOLUTA E INQUEBRANTABLE
    para la meditación programada a las 3:00 AM como Pista #1:
    1. Obtiene siempre la Meditación Oficial de las 3:00 AM (calendario oficial / meta_hoy.json) y la fija como Pista #1.
    2. Si existían pistas adicionales en cola_hoy.json para hoy, las conserva como Pista #2+.
    3. Sincroniza con Render (/estado_cola) y los audios adicionales del grupo (Maestro Mario Carrillo), siempre detrás de la Pista #1.
    Retorna (ruta_primera, info_primera, lista_cola_completa).
    """
    try:
        os.makedirs(CARPETA_MEDITACIONES, exist_ok=True)
        tz_col = ZoneInfo("America/Bogota")
        ahora = datetime.now(tz_col)
        if ahora.hour < 4:
            ahora -= timedelta(days=1)
        hoy_str = ahora.strftime("%d/%m/%Y")

        cola_base = []

        # 1. PRIORIDAD #1 INQUEBRANTABLE: Mensaje/Meditación Oficial programada a las 3:00 AM
        pista_oficial = await asyncio.to_thread(obtener_pista_oficial_3am, ahora)
        if pista_oficial:
            cola_base.append(pista_oficial)

        # 1b. PISTA #2 OFICIAL (+30 MIN): Para MENSAJE #1101..#1113, anexar automáticamente MEDITACION #N
        pista_pareja = await asyncio.to_thread(obtener_pista_meditacion_pareja_3am, ahora)
        if pista_pareja:
            cola_base.append(pista_pareja)

        # 2. Conservar únicamente pistas adicionales legítimas guardadas previamente en cola_hoy.json para hoy
        cola_guardada = cargar_cola_hoy()
        if cola_guardada:
            inf_of = (pista_oficial or {}).get("info") or {}
            num_of = str(inf_of.get("numero") or "").strip()
            tipo_of = str(inf_of.get("tipo") or "").strip().upper()
            inf_par = (pista_pareja or {}).get("info") or {}
            num_par = str(inf_par.get("numero") or "").strip()
            tipo_par = str(inf_par.get("tipo") or "").strip().upper()
            for item_g in cola_guardada:
                inf_g = item_g.get("info") or {}
                num_g = str(inf_g.get("numero") or "").strip()
                tipo_g = str(inf_g.get("tipo") or "").strip().upper()
                if num_of and num_g == num_of and (not tipo_g or not tipo_of or tipo_g == tipo_of) and not inf_g.get("es_mario"):
                    continue  # Ya está en Pista #1
                if num_par and num_g == num_par and tipo_g == tipo_par and not inf_g.get("es_mario"):
                    continue  # Ya está en Pista #2 (Meditación pareja +30 min)
                if isinstance(inf_g, dict):
                    inf_g["es_adicional"] = True
                cola_base.append(item_g)

        # 3. Sincronizar SIEMPRE con Render (/estado_cola) y los audios adicionales del grupo en Telegram
        cola_base = await sincronizar_cola_con_render_y_grupo(client, entidad, cola_base, hoy_str=hoy_str)

        if cola_base:
            guardar_cola_hoy(cola_base, fecha_destino=hoy_str)
            primera = cola_base[0]
            return primera["ruta"], primera.get("info"), cola_base

    except Exception as e:
        print("Nota buscando audio de meditación:", e)

    return None, None, []


def generar_texto_turnos(cola: list, oradores: list) -> str:
    lineas = [
        "🎙️ **LISTA DE TURNOS EN VIVO** ✋",
        "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬",
    ]
    if oradores:
        txt_oradores = ", ".join([f"**{o}**" for o in oradores])
        lineas.append(f"🗣️ **Hablando ahora:** {txt_oradores}")
    else:
        lineas.append("🗣️ **Hablando ahora:** Micrófono libre 🎙️")

    lineas.append("\n⏳ **En lista de espera:**")
    if cola:
        for idx, item in enumerate(cola, 1):
            nom_u = item['nombre']
            if idx == 1:
                # PRIMER TURNO: Máximo realce visual
                lineas.append("")
                lineas.append(f"✨👉 1️⃣ **{nom_u.upper()}** 👈✨")
                lineas.append(f"      🌟 *(¡LE TOCA A CONTINUACIÓN!)* 🌟")
                lineas.append(f"      ━━━━━━━━━━━━━━━━━━━━━━")
            else:
                lineas.append(f"{idx}. ✋ **{nom_u}**")
    else:
        lineas.append("Nadie en lista de espera.")

    lineas.append("")
    lineas.append("💡 Escribe `/turno` en el grupo o levanta la mano ✋ en la sala para pedir la palabra.")
    return "\n".join("> " + line if line.strip() else ">" for line in lineas)


def notificar_alerta_dueno(mensaje: str) -> None:
    """Envía una alerta técnica directa al administrador principal (8204833441) vía Bot API."""
    if not BOT_TOKEN:
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    for dest_id in (8204833441,):
        try:
            payload = json.dumps({"chat_id": dest_id, "text": mensaje[:4000]}).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json", "User-Agent": "BotLlamadaAlerta"},
            )
            with urllib.request.urlopen(req, timeout=10) as _:
                pass
        except Exception as e_al:
            print(f"Nota enviando alerta al dueño ({dest_id}): {e_al}")


@asynccontextmanager
async def _conectar_cliente_robusto():
    """Conecta a Telegram con reintentos, sin llamar nunca a input() en entorno desatendido."""
    if not API_ID or not API_HASH or not SESSION:
        msg_err = (
            "🚨 ALERTA CRÍTICA (Llamada 7:56 PM):\n"
            f"Faltan credenciales en el entorno: "
            f"TG_API_ID={bool(API_ID)}, TG_API_HASH={bool(API_HASH)}, TG_SESSION={bool(SESSION)}."
        )
        print(msg_err)
        notificar_alerta_dueno(msg_err)
        raise RuntimeError(msg_err)

    client = None
    ultimo_error = None
    for intento in range(1, 6):
        try:
            print(f"🔌 Conectando a Telegram MTProto (intento {intento}/5)...")
            client = TelegramClient(
                StringSession(SESSION),
                API_ID,
                API_HASH,
                connection_retries=5,
                retry_delay=2,
                timeout=20,
                auto_reconnect=True,
            )
            await client.connect()
            autorizado = await client.is_user_authorized()
            if not autorizado:
                msg_unauth = (
                    "🚨 ALERTA CRÍTICA (Llamada 7:56 PM):\n"
                    "La sesión TG_SESSION de Telegram NO está autorizada (fue cerrada o revocada en Ajustes > Dispositivos).\n"
                    "Por favor ejecuta generar_sesion.py y actualiza el Secret TG_SESSION en GitHub."
                )
                print(msg_unauth)
                notificar_alerta_dueno(msg_unauth)
                try:
                    await client.disconnect()
                except Exception:
                    pass
                sys.exit(2)

            me_check = await client.get_me()
            if me_check is None:
                raise RuntimeError("get_me() devolvió None tras conectar.")
            print(f"✅ Conectado a Telegram como: {getattr(me_check, 'first_name', '')} (ID: {me_check.id})")
            break
        except Exception as e_conn:
            ultimo_error = e_conn
            nom_err = type(e_conn).__name__
            print(f"⚠️ Error conectando en intento {intento}/5 ({nom_err}): {e_conn}")
            if client:
                try:
                    await client.disconnect()
                except Exception:
                    pass
                client = None
            if "TG_SESSION no autorizada" in str(e_conn):
                raise
            if nom_err in ("AuthKeyDuplicatedError", "AuthKeyUnregisteredError", "SessionRevokedError"):
                msg_fatal = (
                    f"🚨 ALERTA CRÍTICA (Llamada 7:56 PM):\n"
                    f"La sesión TG_SESSION fue invalidada por Telegram ({nom_err}) por uso simultáneo en dos IPs o revocación.\n"
                    f"No se reintenta porque esta sesión ya no sirve.\n"
                    f"Acción requerida: ejecuta generar_sesion.py en tu PC y actualiza el Secret TG_SESSION en GitHub."
                )
                print(msg_fatal)
                notificar_alerta_dueno(msg_fatal)
                sys.exit(2)
            segs_espera = getattr(e_conn, "seconds", None) or (4 * intento)
            if intento < 5:
                print(f"⏳ Esperando {segs_espera}s antes de reintentar conexión...")
                await asyncio.sleep(min(int(segs_espera), 30))
    else:
        msg_fail = (
            f"🚨 ALERTA CRÍTICA (Llamada 7:56 PM):\n"
            f"No se pudo conectar a Telegram tras 5 intentos.\n"
            f"Último error ({type(ultimo_error).__name__}): {ultimo_error}"
        )
        print(msg_fail)
        notificar_alerta_dueno(msg_fail)
        raise RuntimeError(msg_fail) from ultimo_error

    try:
        yield client
    finally:
        if client:
            try:
                await client.disconnect()
            except Exception:
                pass


async def _resolver_entidad_grupo_robusta(client, grupo_raw: str):
    """Resuelve la entidad del grupo con múltiples respaldos (get_entity, diálogos activos, archivados y PeerChannel)."""
    try:
        destino = int(str(grupo_raw).strip())
    except ValueError:
        destino = str(grupo_raw).strip()

    ultimo_err = None
    for intento in range(1, 5):
        try:
            try:
                dialogs = await client.get_dialogs(limit=200)
            except Exception as e_dlg:
                print(f"Nota en get_dialogs(limit=200) (intento {intento}): {e_dlg}")
                dialogs = []

            try:
                ent = await client.get_entity(destino)
                if ent:
                    print(f"✅ Grupo resuelto directamente: {getattr(ent, 'title', destino)} (ID: {getattr(ent, 'id', destino)})")
                    return ent
            except Exception as e_ge:
                ultimo_err = e_ge
                print(f"Nota en get_entity({destino}) directo: {type(e_ge).__name__}: {e_ge}")

            if isinstance(destino, int):
                id_str = str(abs(destino))
                id_canal_puro = int(id_str[3:]) if id_str.startswith("100") and len(id_str) > 3 else abs(destino)
                ids_objetivo = {destino, abs(destino), id_canal_puro, -id_canal_puro, int(f"-100{id_canal_puro}")}

                for d in (dialogs or []):
                    ent_d = getattr(d, "entity", None)
                    if ent_d and (getattr(d, "id", None) in ids_objetivo or getattr(ent_d, "id", None) in ids_objetivo):
                        print(f"✅ Grupo resuelto vía diálogos activos: {getattr(ent_d, 'title', destino)}")
                        return ent_d

                for folder_id in (1, 0):
                    try:
                        async for d in client.iter_dialogs(limit=400, folder=folder_id):
                            ent_d = getattr(d, "entity", None)
                            if ent_d and (getattr(d, "id", None) in ids_objetivo or getattr(ent_d, "id", None) in ids_objetivo):
                                print(f"✅ Grupo resuelto vía iter_dialogs(folder={folder_id}): {getattr(ent_d, 'title', destino)}")
                                return ent_d
                    except Exception:
                        pass

                try:
                    ent = await client.get_entity(PeerChannel(id_canal_puro))
                    if ent:
                        print(f"✅ Grupo resuelto vía PeerChannel({id_canal_puro}): {getattr(ent, 'title', destino)}")
                        return ent
                except Exception as e_pc:
                    ultimo_err = e_pc
        except Exception as e_loop:
            ultimo_err = e_loop

        if intento < 4:
            await asyncio.sleep(3 * intento)

    msg_err_ent = (
        f"🚨 ALERTA CRÍTICA (Llamada 7:56 PM):\n"
        f"No se pudo resolver el grupo ({grupo_raw}) desde la cuenta TG_SESSION.\n"
        f"Verifica que la cuenta sea miembro y administrador del grupo.\n"
        f"Detalle: {type(ultimo_err).__name__}: {ultimo_err}"
    )
    print(msg_err_ent)
    notificar_alerta_dueno(msg_err_ent)
    raise RuntimeError(msg_err_ent)


async def main() -> None:
    tz_col = ZoneInfo("America/Bogota")
    ahora_real = datetime.now(tz_col)

    # Guardia horaria para ejecuciones automáticas (cron): evitar abrir sala de madrugada por retrasos de GitHub Actions
    es_cron_llamada = (
        os.environ.get("CALL_EVENT_NAME") == "schedule"
        or os.environ.get("FORZAR_APERTURA", "").strip().lower() == "false"
    )
    if es_cron_llamada and not (19 <= ahora_real.hour <= 23):
        print(
            f"⛔ [Guardia Horaria] Cron de llamada disparado fuera de horario nocturno "
            f"({ahora_real.strftime('%Y-%m-%d %H:%M')} Colombia). Ventana permitida: 19:00-23:59. Omitiendo apertura."
        )
        return

    inicio_llamada = ahora_real
    if inicio_llamada.hour < 4:
        inicio_llamada -= timedelta(days=1)
    fecha_hoy = inicio_llamada.strftime("%Y-%m-%d")
    fecha_ayer = (inicio_llamada - timedelta(days=1)).strftime("%Y-%m-%d")

    async with _conectar_cliente_robusto() as client:
        try:
            destino = int(GRUPO)
        except ValueError:
            destino = GRUPO
        entidad = await _resolver_entidad_grupo_robusta(client, GRUPO)

        # 0. Obtener IDs de Administradores
        admin_ids = set()
        checked_admins_cache = set()
        me = await client.get_me()
        if me:
            admin_ids.add(me.id)
        if hasattr(entidad, "id"):
            admin_ids.add(entidad.id)
            try:
                from telethon.utils import get_peer_id
                admin_ids.add(get_peer_id(entidad))
            except Exception:
                pass
            try:
                admin_ids.add(int(f"-100{entidad.id}"))
                admin_ids.add(-int(entidad.id))
            except Exception:
                pass
        admin_ids.add(1087968824)  # @GroupAnonymousBot (modo anónimo)

        env_admins = os.environ.get("ADMIN_IDS", "") or os.environ.get("ADMIN_ID", "")
        for aid_str in env_admins.replace(",", " ").split():
            if aid_str.strip().isdigit():
                admin_ids.add(int(aid_str.strip()))

        # Lista de Administradores Permanentes conocidos (Gerardo, Claudia, Maricela, Mario Carrillo) para protección total
        for hard_admin in (8204833441, 8278899029, 8916842088, 8384683142, 1779560581, 6902578190):
            admin_ids.add(hard_admin)

        # Cargar administradores oficiales vía Bot API si BOT_TOKEN está configurado
        if BOT_TOKEN and hasattr(entidad, "id"):
            try:
                import urllib.request
                import json
                for c_id in (entidad.id, f"-100{entidad.id}", f"-{entidad.id}"):
                    try:
                        url_adm = f"https://api.telegram.org/bot{BOT_TOKEN}/getChatAdministrators?chat_id={c_id}"
                        req_adm = urllib.request.Request(url_adm, headers={"User-Agent": "BotLlamada"})
                        with urllib.request.urlopen(req_adm, timeout=6) as r_adm:
                            data_adm = json.loads(r_adm.read().decode())
                            if data_adm.get("ok"):
                                for item_adm in data_adm.get("result", []):
                                    u_adm = item_adm.get("user", {})
                                    if u_adm.get("id"):
                                        admin_ids.add(int(u_adm["id"]))
                                        print(f"👑 Admin detectado vía Bot API: {u_adm.get('first_name', '')} ({u_adm['id']})")
                                break
                    except Exception:
                        pass
            except Exception as e_adm_api:
                print("Nota obteniendo administradores vía bot API:", e_adm_api)

        try:
            if isinstance(entidad, (Channel, Chat)):
                async for admin in client.iter_participants(entidad, filter=ChannelParticipantsAdmins):
                    admin_ids.add(admin.id)
        except Exception as e:
            print("Nota obteniendo administradores:", e)
        async def background_admin_refresher():
            while True:
                await asyncio.sleep(60)
                try:
                    if isinstance(entidad, (Channel, Chat)):
                        async for admin in client.iter_participants(entidad, filter=ChannelParticipantsAdmins):
                            admin_ids.add(admin.id)
                except Exception:
                    pass
        client.loop.create_task(background_admin_refresher())

        ADMINS_OFICIALES_FIJOS = {8204833441, 8278899029, 8916842088, 8384683142, 1779560581, 6902578190, 8953593022}
        for hard_admin in ADMINS_OFICIALES_FIJOS:
            admin_ids.add(hard_admin)

        async def es_admin_seguro(ev, sender_obj=None) -> bool:
            try:
                # 0. Chequeo directo si ev es un ID numérico
                if isinstance(ev, int):
                    if ev in admin_ids or ev in ADMINS_OFICIALES_FIJOS:
                        return True
                    uid = ev
                else:
                    uid = getattr(sender_obj, "id", None) if sender_obj else getattr(ev, "sender_id", None)

                # 1. Chequeo si el emisor es el bot mismo
                if uid and (uid == me.id or (BOT_ID and uid == BOT_ID)):
                    return True

                # 2. Si el mensaje es una publicación del canal o enviado en nombre del grupo (modo anónimo)
                # En Telegram, SOLO los administradores pueden enviar mensajes en nombre del grupo o como canal anónimo
                if getattr(ev.message, "post", False):
                    return True

                # Telegram @GroupAnonymousBot o Servicio de Telegram
                if uid in (1087968824, 777000):
                    return True

                # Comparación con IDs del chat/canal (si se envía como el grupo)
                chat_id = getattr(ev, "chat_id", None)
                entidad_id = getattr(entidad, "id", None) if hasattr(entidad, "id") else None

                ids_grupo_posibles = set()
                if chat_id is not None:
                    ids_grupo_posibles.add(chat_id)
                    ids_grupo_posibles.add(abs(chat_id))
                if entidad_id is not None:
                    ids_grupo_posibles.add(entidad_id)
                    ids_grupo_posibles.add(-abs(entidad_id))
                    try:
                        ids_grupo_posibles.add(int(f"-100{entidad_id}"))
                    except Exception:
                        pass

                if uid is not None and uid in ids_grupo_posibles:
                    return True

                from_id = getattr(ev.message, "from_id", None)
                if from_id is None and getattr(ev, "is_group", False):
                    return True
                if isinstance(from_id, PeerChannel):
                    p_cid = getattr(from_id, "channel_id", None)
                    if p_cid and (p_cid == entidad_id or p_cid == abs(chat_id or 0)):
                        return True

                # 3. Si sender_obj es un Channel o Chat (enviado como canal o identidad de grupo)
                if sender_obj is None:
                    try:
                        sender_obj = await ev.get_sender()
                    except Exception:
                        sender_obj = None

                if isinstance(sender_obj, (Channel, Chat)):
                    s_id = getattr(sender_obj, "id", None)
                    if s_id and s_id in ids_grupo_posibles:
                        return True
                    s_tit = (getattr(sender_obj, "title", "") or "").lower()
                    if any(k in s_tit for k in ("verdad", "carrillo", "mario", "libres", "gerardo", "claudia", "maricela")):
                        if s_id:
                            admin_ids.add(s_id)
                        return True

                # 4. Chequeo por lista admin_ids o IDs duros de los 7 administradores
                if uid is not None and (uid in admin_ids or uid in ADMINS_OFICIALES_FIJOS):
                    admin_ids.add(uid)
                    return True

                # 5. Chequeo por Nombre, Apellido, Username o Título del emisor
                if sender_obj:
                    tokens = [
                        getattr(sender_obj, "first_name", "") or "",
                        getattr(sender_obj, "last_name", "") or "",
                        getattr(sender_obj, "username", "") or "",
                        getattr(sender_obj, "title", "") or "",
                    ]
                    nombre_completo = " ".join(tokens).lower()
                    if any(k in nombre_completo for k in ("gerardo", "mario", "claudia", "maricela", "carrillo")):
                        if uid:
                            admin_ids.add(uid)
                        return True

                # 6. Verificación dinámica en vivo con Telegram
                if uid:
                    for dest_cand in (entidad, chat_id):
                        if dest_cand is None:
                            continue
                        try:
                            perm_sender = await client.get_permissions(dest_cand, uid)
                            if (
                                getattr(perm_sender, "is_admin", False)
                                or getattr(perm_sender, "is_creator", False)
                                or getattr(perm_sender, "manage_call", False)
                                or getattr(perm_sender, "change_info", False)
                                or getattr(perm_sender, "delete_messages", False)
                            ):
                                admin_ids.add(uid)
                                return True
                        except Exception:
                            pass
            except Exception as e_chk:
                print("Nota en verificación de admin:", e_chk)

            return False

        full_chat = await obtener_full_chat(client, entidad)
        if not full_chat:
            msg_nfc = "🚨 ALERTA CRÍTICA (Llamada 7:56 PM): No se pudo obtener información completa del grupo (obtener_full_chat devolvió None)."
            print(msg_nfc)
            notificar_alerta_dueno(msg_nfc)
            raise RuntimeError(msg_nfc)

        modo_diagnostico = ("--check-only" in sys.argv) or (
            os.environ.get("MODO_DIAGNOSTICO", "").strip().lower() in ("1", "true", "si", "yes")
        )
        if modo_diagnostico:
            tiene_call = bool(getattr(full_chat, "call", None))
            perm_call = False
            try:
                if me:
                    p_me = await client.get_permissions(entidad, me.id)
                    perm_call = bool(
                        getattr(p_me, "manage_call", False)
                        or getattr(p_me, "is_creator", False)
                        or getattr(p_me, "is_admin", False)
                    )
            except Exception as e_pm:
                print(f"Nota verificando permisos en modo diagnóstico: {e_pm}")
            resumen_diag = (
                f"✅ DIAGNÓSTICO DE SESIÓN Y SALA EXITOSO:\n"
                f"• Cuenta MTProto: {getattr(me, 'first_name', '')} (ID: {getattr(me, 'id', None)})\n"
                f"• Grupo: {getattr(entidad, 'title', destino)} (ID: {getattr(entidad, 'id', destino)})\n"
                f"• Permiso admin/llamadas: {perm_call}\n"
                f"• Sala activa actualmente: {tiene_call}\n"
                f"• Administradores detectados: {len(admin_ids)}"
            )
            print(resumen_diag)
            print(
                f"::notice title=DiagnosticoSesion::OK | Cuenta={getattr(me, 'first_name', '')} ({getattr(me, 'id', None)}) "
                f"| Grupo={getattr(entidad, 'title', destino)} ({getattr(entidad, 'id', destino)}) "
                f"| PermisoLlamadas={perm_call} | SalaActiva={tiene_call} | Admins={len(admin_ids)}"
            )
            return

        # 1. Crear o reutilizar la sala de voz (con hasta 4 intentos resilientes)
        sala_ya_existia = bool(full_chat and full_chat.call)
        ultimo_error_call = None
        if not full_chat.call:
            for intento_call in range(1, 5):
                try:
                    await client(
                        CreateGroupCallRequest(
                            peer=entidad,
                            random_id=random.randint(1, 2**31 - 1),
                            title=TITULO,
                        )
                    )
                    print(f"✅ Chat de voz creado exitosamente (intento {intento_call}/4).")
                    break
                except RPCError as e:
                    ultimo_error_call = e
                    print(f"⚠️ Error creando el chat de voz (intento {intento_call}/4): {type(e).__name__}: {e}")
                    segs_wait = getattr(e, "seconds", None) or (3 * intento_call)
                    await asyncio.sleep(min(int(segs_wait), 20))
                    full_chat_chk = await obtener_full_chat(client, entidad)
                    if full_chat_chk and full_chat_chk.call:
                        full_chat = full_chat_chk
                        print("✅ Se detectó chat de voz activo tras verificación.")
                        break
                except Exception as e_gen:
                    ultimo_error_call = e_gen
                    print(f"⚠️ Excepción inesperada creando chat de voz (intento {intento_call}/4): {e_gen}")
                    await asyncio.sleep(3)

            for _ in range(4):
                if full_chat and full_chat.call:
                    break
                await asyncio.sleep(2)
                full_chat = await obtener_full_chat(client, entidad) or full_chat
        else:
            print("Ya existía un chat de voz activo en el grupo.")

        if not full_chat or not full_chat.call:
            msg_nocall = (
                "🚨 ALERTA CRÍTICA (Llamada 7:56 PM):\n"
                "No se pudo abrir ni detectar la sala de voz tras 4 intentos.\n"
                f"Último error: {type(ultimo_error_call).__name__ if ultimo_error_call else 'N/A'}: {ultimo_error_call}\n"
                "Verifica que la cuenta de TG_SESSION tenga el permiso 'Administrar chats de voz' activo en el grupo."
            )
            print(msg_nocall)
            notificar_alerta_dueno(msg_nocall)
            raise RuntimeError(msg_nocall)

        # Enviar aviso inicial con panel interactivo (evitar duplicar en reintentos si la sala ya estaba activa)
        url_llamada = await obtener_url_llamada(client, entidad, full_chat)
        print("Enlace de llamada obtenido para el botón:", url_llamada)
        try:
            intento_actual = int(os.environ.get("LLAMADA_INTENTO", "1") or "1")
        except Exception:
            intento_actual = 1
        if intento_actual == 1 or not sala_ya_existia:
            avisar_con_bot(AVISO, boton_url=url_llamada, es_efimero=False)
        else:
            print(f"ℹ️ Reintento #{intento_actual} con sala ya activa; omitiendo reenvío de aviso inicial.")

        input_call = full_chat.call
        try:
            from telethon.tl.functions.phone import EditGroupCallTitleRequest
            await client(EditGroupCallTitleRequest(call=input_call, title=TITULO))
            print(f"🏷️ Título de la sala de voz configurado a: '{TITULO}'.")
        except Exception as e_tit:
            print(f"Nota actualizando título de sala: {e_tit}")
        try:
            await client(ToggleGroupCallSettingsRequest(call=input_call, join_muted=False))
            print("🔓 Configuración de sala: join_muted=False (micrófonos libres al entrar).")
        except Exception as e_tg:
            print("Nota configurando join_muted=False:", e_tg)

        print(f"Iniciando monitoreo de la sala (Máx: {DURACION_MAXIMA_MINUTOS} min)...")

        # Estado del sistema de moderación de voz y turnos
        participantes = {}
        participantes_conectados = set()  # uids actualmente conectados a la sala
        users_cache = {}  # uid -> User
        chats_cache = {}  # cid -> Chat / Channel

        def es_participante_admin(uid, nombre="", peer=None) -> bool:
            """True si hay CUALQUIER indicio de que el participante es administrador (o una identidad
            no-usuario como canal/anónimo). Estos participantes NUNCA se silencian."""
            try:
                if uid in admin_ids or uid in ADMINS_OFICIALES_FIJOS:
                    return True
                # Identidad de canal/chat/anónimo en la llamada: no se puede verificar permisos -> proteger
                if peer is not None and not isinstance(peer, PeerUser):
                    return True
                nom = (nombre or "").lower()
                if any(k in nom for k in NOMBRES_ADMIN_PROTEGIDOS):
                    admin_ids.add(uid)
                    return True
                u_obj = users_cache.get(uid)
                if u_obj is not None:
                    nom_u = f"{getattr(u_obj, 'first_name', '') or ''} {getattr(u_obj, 'last_name', '') or ''}".lower()
                    if any(k in nom_u for k in NOMBRES_ADMIN_PROTEGIDOS):
                        admin_ids.add(uid)
                        return True
            except Exception as e_adm:
                print("Nota en es_participante_admin (se protege por defecto):", e_adm)
                return True
            return False
        cola_turnos = []  # [{"id": uid, "nombre": nom, "username": usr}]
        oradores_activos = set()  # uids actualmente hablando
        segundos_inactividad_mic = {}  # uid -> segundos con mic abierto y sin voz
        avisados_auto_mute = set()  # uids notificados cordialmente
        mutes_manuales_hasta = {}  # uid -> monotonic timestamp hasta cuando respetar /mutear manual
        ultimo_intento_desbloqueo = {}  # uid -> monotonic timestamp del ultimo intento automatico de desbloqueo
        ultimo_fix_join_muted = 0.0
        msg_turnos = None  # Mensaje en vivo con la cola de turnos
        lista_turnos_activa = False  # Inicia por defecto desactivado; se activa a conveniencia con /activarturnos
        lock_turnos = asyncio.Lock()
        mensajes_chat_recientes = 0
        ultimo_envio_turnos = 0
        bloqueo_flood_hasta = 0.0
        ultimo_texto_turnos = None
        INTERVALO_MIN_REPUBLICAR = 90  # segundos mínimos entre republicaciones al fondo

        async def actualizar_mensaje_turnos(forzar_al_fondo: bool = False):
            nonlocal msg_turnos, mensajes_chat_recientes, ultimo_envio_turnos, bloqueo_flood_hasta, ultimo_texto_turnos
            if not lista_turnos_activa:
                return
            async with lock_turnos:
                nombres_oradores = [
                    participantes[u]["nombre"] if u in participantes else f"ID {u}"
                    for u in oradores_activos
                ]
                txt = generar_texto_turnos(cola_turnos, nombres_oradores)
                ahora = time.time()

                # Anti-spam: respetar FloodWait de Telegram y no repetir texto idéntico
                if ahora < bloqueo_flood_hasta:
                    return
                if msg_turnos and txt == ultimo_texto_turnos:
                    return
                ultimo_texto_turnos = txt

                puede_republicar = (ahora - ultimo_envio_turnos) >= INTERVALO_MIN_REPUBLICAR
                if not msg_turnos or ((forzar_al_fondo or mensajes_chat_recientes >= 5) and puede_republicar):
                    if msg_turnos:
                        try:
                            await client.delete_messages(entidad, msg_turnos)
                            ids_mensajes_efimeros.discard(getattr(msg_turnos, "id", None))
                        except Exception:
                            pass
                    try:
                        msg_turnos = await client.send_message(entidad, txt)
                        ultimo_envio_turnos = ahora
                        mensajes_chat_recientes = 0
                    except Exception as e:
                        segs = getattr(e, "seconds", None)
                        if segs:
                            bloqueo_flood_hasta = time.time() + int(segs) + 5
                        ultimo_texto_turnos = None
                        print("Nota publicando mensaje de turnos al fondo:", e)
                else:
                    try:
                        await client.edit_message(entidad, msg_turnos, txt)
                    except Exception as e:
                        segs = getattr(e, "seconds", None)
                        if segs:
                            bloqueo_flood_hasta = time.time() + int(segs) + 5
                            ultimo_texto_turnos = None
                        elif "not modified" in str(e).lower():
                            pass
                        elif puede_republicar:
                            try:
                                msg_turnos = await client.send_message(entidad, txt)
                                ultimo_envio_turnos = ahora
                                mensajes_chat_recientes = 0
                            except Exception as e2:
                                print("Nota reenviando mensaje de turnos:", e2)

        async def cambiar_estado_lista_turnos(activar: bool | None = None) -> tuple[bool, str]:
            nonlocal lista_turnos_activa, msg_turnos, ultimo_texto_turnos, ultimo_envio_turnos
            nuevo_estado = (not lista_turnos_activa) if activar is None else bool(activar)
            lista_turnos_activa = nuevo_estado
            if not lista_turnos_activa:
                if msg_turnos:
                    try:
                        await client.delete_messages(entidad, msg_turnos)
                        ids_mensajes_efimeros.discard(getattr(msg_turnos, "id", None))
                    except Exception:
                        pass
                    msg_turnos = None
                ultimo_texto_turnos = None
                return False, "📴 **Cartel de `LISTA DE TURNOS EN VIVO` desactivado y ocultado del grupo.**\n*(Para volver a encenderlo escribe `/activarturnos` o presiona el botón en `/panel`)*."
            else:
                ultimo_texto_turnos = None
                ultimo_envio_turnos = 0
                await actualizar_mensaje_turnos(forzar_al_fondo=True)
                return True, "✅ **Cartel de `LISTA DE TURNOS EN VIVO` activado y visible en el grupo.**\n*(Para ocultarlo escribe `/apagarturnos` o presiona el botón en `/panel`)*."

        # Mensaje fijado dinámico en el grupo
        msg_fijado = None
        texto_fijado_base = (
            "🎙️ **ESTADO DE LA SALA EN VIVO**\n"
            "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
            f"📅 Fecha: {fecha_hoy} | ⏰ Inicio: {inicio_llamada.strftime('%I:%M %p')}\n"
            "👥 **Conectados ahora:** 0 personas\n"
            "⏳ **Fase actual:** 💬 Charla inicial y bienvenida\n"
            "🧘 **Meditación programada:** 8:32 PM\n\n"
            "🟢 Entra al chat de voz tocando el botón del anuncio principal."
        )
        try:
            msg_fijado = await client.send_message(entidad, texto_fijado_base)
            await client.pin_message(entidad, msg_fijado, notify=False)
            print("Mensaje de estado fijado dinámicamente en el grupo.")
        except Exception as e:
            print("Nota fijando mensaje de estado:", e)

        # Publicar mensaje de lista de turnos en vivo en el grupo solo si inicia activa
        if lista_turnos_activa:
            try:
                msg_turnos = await client.send_message(entidad, generar_texto_turnos(cola_turnos, []))
                print("Mensaje de turnos en vivo publicado en el grupo.")
            except Exception as e:
                print("Nota publicando mensaje de turnos:", e)
        else:
            print("ℹ️ Módulo de turnos iniciado en reposo (desactivado por defecto). Usa /activarturnos para encenderlo.")

        # Rutas y control para grabación selectiva de voz (excluyendo meditación)
        os.makedirs(CARPETA_ASISTENCIAS, exist_ok=True)
        ruta_grabacion_pre = os.path.join(CARPETA_ASISTENCIAS, f"grabacion_pre_{fecha_hoy}.mp3")
        ruta_grabacion_post = os.path.join(CARPETA_ASISTENCIAS, f"grabacion_post_{fecha_hoy}.mp3")
        ruta_grabacion_completa = os.path.join(CARPETA_ASISTENCIAS, f"audio_sesion_{fecha_hoy}.mp3")

        grabacion_activa = True
        grabacion_pausada = False
        grabacion_cancelada = False
        segmentos_grabados = [ruta_grabacion_pre]
        contador_segmentos = 0

        # ── Grabador por frames entrantes (Direction.INCOMING / Device.MICROPHONE) ──
        # RecordStream(ruta) delegaba en un ffmpeg vía shell que en el runner terminaba con archivos vacíos.
        # Ahora PyTgCalls entrega los frames PCM por SSRC y los mezclamos/escribimos nosotros en un .raw.
        grabador = {
            "fh": None,
            "ruta_mp3": None,
            "frames": 0,
            "bytes": 0,
            "ultimo_log": 0.0,
            "ultimo_frame_ts": 0.0,
            "ultimo_reassert": 0.0,
            "suscrito": False,
        }

        def cerrar_segmento_grabacion():
            fh = grabador.get("fh")
            if fh:
                try:
                    fh.flush()
                    fh.close()
                except Exception as e_close:
                    print("Nota cerrando segmento de grabación:", e_close)
            grabador["fh"] = None
            grabador["ruta_mp3"] = None

        def abrir_segmento_grabacion(ruta_mp3: str):
            if grabador.get("ruta_mp3") == ruta_mp3 and grabador.get("fh"):
                return  # Ya se está grabando en este segmento (evita reabrir/sobrescribir)
            cerrar_segmento_grabacion()
            os.makedirs(os.path.dirname(os.path.abspath(ruta_mp3)), exist_ok=True)
            ruta_raw = ruta_mp3.rsplit(".", 1)[0] + ".raw"
            grabador["fh"] = open(ruta_raw, "ab")
            grabador["ruta_mp3"] = ruta_mp3

        async def reasegurar_record_stream(motivo: str = ""):
            """Re-inyecta input_call y asegura que PyTgCalls siga entregando frames entrantes (RecordStream)."""
            if not tgcalls:
                return
            grabador["ultimo_reassert"] = time.time()
            try:
                resolved_id_rec = await tgcalls.resolve_chat_id(destino)
                if hasattr(tgcalls, "_app") and hasattr(tgcalls._app, "_bind_client") and hasattr(tgcalls._app._bind_client, "_cache"):
                    tgcalls._app._bind_client._cache.set_cache(resolved_id_rec, input_call)
                    tgcalls._app._bind_client._cache.set_cache(destino, input_call)
            except Exception:
                pass
            from pytgcalls.types import RecordStream
            from pytgcalls.types.raw import AudioParameters as _AP
            await tgcalls.record(destino, RecordStream(True, _AP(GRAB_SAMPLE_RATE, GRAB_CANALES)))
            if motivo:
                print(f"🎙️ RecordStream asegurado ({motivo}).")

        async def iniciar_segmento_grabacion(ruta_mp3: str):
            """Abre el .raw del segmento y asegura que PyTgCalls entregue frames entrantes (RecordStream EXTERNAL)."""
            abrir_segmento_grabacion(ruta_mp3)
            await reasegurar_record_stream()

        def pausar_grabacion_por_reproduccion(motivo: str = "reproduccion"):
            """Cierra temporalmente el segmento actual al iniciar meditación/oración sin marcar pausa manual."""
            if grabador.get("fh"):
                cerrar_segmento_grabacion()
                print(f"🎙️ Segmento de grabación cerrado temporalmente ({motivo}).")

        async def reanudar_grabacion_automatica(motivo: str = "post_audio"):
            """Abre un nuevo segmento consecutivo y reactiva PyTgCalls RecordStream para capturar intervenciones hasta cerrar la sala."""
            nonlocal contador_segmentos, grabacion_activa
            if grabacion_cancelada or grabacion_pausada or reproduciendo_meditacion or oracion_activa_hoy:
                return
            if not tgcalls:
                return
            try:
                if not grabador.get("fh"):
                    contador_segmentos += 1
                    nueva_ruta = os.path.join(CARPETA_ASISTENCIAS, f"grabacion_seg_{contador_segmentos}_{fecha_hoy}.mp3")
                    if nueva_ruta not in segmentos_grabados:
                        segmentos_grabados.append(nueva_ruta)
                    await iniciar_segmento_grabacion(nueva_ruta)
                    grabacion_activa = True
                    print(f"🎙️ Grabación automática reanudada ({motivo}) -> {os.path.basename(nueva_ruta)}")
                else:
                    await reasegurar_record_stream(motivo)
            except Exception as e_ra:
                print(f"Nota reanudando grabación automática ({motivo}):", e_ra)

        async def pausar_grabacion():
            nonlocal grabacion_pausada
            if grabacion_cancelada:
                return False, "🛑 La grabación ya fue cancelada definitivamente para la sesión de hoy."
            if grabacion_pausada:
                return False, "ℹ️ La grabación ya se encuentra pausada."
            grabacion_pausada = True
            cerrar_segmento_grabacion()
            print("Grabación pausada manualmente por un administrador.")
            return True, "⏸️ **Grabación de audio pausada por administración.**\nLos temas compartidos durante esta pausa no quedarán registrados en el audio ni en la minuta."

        async def reanudar_grabacion():
            nonlocal grabacion_pausada, contador_segmentos
            if grabacion_cancelada:
                return False, "🛑 La grabación fue cancelada definitivamente para esta sesión."
            if not grabacion_pausada:
                return False, "ℹ️ La grabación ya está activa y grabando."
            grabacion_pausada = False
            contador_segmentos += 1
            nueva_ruta = os.path.join(CARPETA_ASISTENCIAS, f"grabacion_seg_{contador_segmentos}_{fecha_hoy}.mp3")
            segmentos_grabados.append(nueva_ruta)
            try:
                await iniciar_segmento_grabacion(nueva_ruta)
            except Exception as e:
                print("Nota reanudando grabación:", e)
            print("Grabación reanudada manualmente por un administrador.")
            return True, "▶️ **Grabación de audio reanudada por administración.**\nSe continúa documentando la sesión con normalidad."

        async def cancelar_grabacion():
            nonlocal grabacion_cancelada, grabacion_activa, grabacion_pausada
            grabacion_cancelada = True
            grabacion_activa = False
            grabacion_pausada = False
            cerrar_segmento_grabacion()
            for s in segmentos_grabados:
                try:
                    if os.path.exists(s):
                        os.remove(s)
                    s_raw = s.rsplit(".", 1)[0] + ".raw"
                    if os.path.exists(s_raw):
                        os.remove(s_raw)
                except Exception:
                    pass
            for f_tmp in (ruta_grabacion_pre, ruta_grabacion_post, ruta_grabacion_completa):
                try:
                    if os.path.exists(f_tmp):
                        os.remove(f_tmp)
                    f_raw = f_tmp.rsplit(".", 1)[0] + ".raw"
                    if os.path.exists(f_raw):
                        os.remove(f_raw)
                except Exception:
                    pass
            print("Grabación cancelada y eliminada por un administrador.")
            return True, "🛑 **Grabación cancelada y eliminada para la sesión de hoy.**\nNo se generará audio ni minuta con IA al finalizar la sala."

        def estado_grabacion_str():
            if grabacion_cancelada:
                return "🔴 **Estado de Grabación:** Cancelada / Desactivada (no se procesará con IA hoy)."
            elif grabacion_pausada:
                return "⏸️ **Estado de Grabación:** Pausada temporalmente (espacio confidencial)."
            elif grabacion_activa:
                return "🔴 **Estado de Grabación:** Activa (documentando charla comunitaria)."
            return "⚪ **Estado de Grabación:** Inactiva."

        # Iniciar servicio PyTgCalls si está disponible
        tgcalls = None
        if PYTGCALLS_AVAILABLE:
            try:
                tgcalls = PyTgCalls(client)
                await tgcalls.start()
                print("Servicio de audio PyTgCalls iniciado exitosamente.")

                # Inyectar input_call en el caché de PyTgCalls de inmediato
                try:
                    resolved_id = await tgcalls.resolve_chat_id(destino)
                    if hasattr(tgcalls, "_app") and hasattr(tgcalls._app, "_bind_client") and hasattr(tgcalls._app._bind_client, "_cache"):
                        tgcalls._app._bind_client._cache.set_cache(resolved_id, input_call)
                        tgcalls._app._bind_client._cache.set_cache(destino, input_call)
                        print(f"input_call registrado en caché de PyTgCalls para {resolved_id}.")
                except Exception as e_c:
                    print("Nota registrando input_call en PyTgCalls:", e_c)

                # Iniciar grabación de audio pre-meditación
                try:
                    from pytgcalls import filters as pt_filters
                    from pytgcalls.types import Direction, Device

                    @tgcalls.on_update(pt_filters.stream_frame(Direction.INCOMING, Device.MICROPHONE))
                    async def _on_frames_entrantes(_, update):
                        try:
                            bloque = mezclar_pcm_s16le([fr.frame for fr in update.frames])
                            if bloque:
                                if ring_buffer_vivo is not None and not grabacion_cancelada:
                                    ring_buffer_vivo.append(bloque)
                                fh = grabador.get("fh")
                                if fh and not grabacion_pausada and not grabacion_cancelada:
                                    fh.write(bloque)
                                    grabador["frames"] += 1
                                    grabador["bytes"] += len(bloque)
                                    grabador["ultimo_frame_ts"] = time.time()
                            ahora_g = time.time()
                            if ahora_g - grabador["ultimo_log"] > 300:
                                grabador["ultimo_log"] = ahora_g
                                print(f"🎙️ Grabación activa: {grabador['frames']} bloques, {grabador['bytes'] // 1024} KB capturados.")
                        except Exception as e_fr:
                            print("Nota escribiendo frames de grabación:", e_fr)

                    grabador["suscrito"] = True
                except Exception as e_sub:
                    print(f"⚠️ No se pudo suscribir el handler de frames de grabación: {e_sub}")

                if not grabacion_cancelada:
                    try:
                        await iniciar_segmento_grabacion(ruta_grabacion_pre)
                        grabacion_activa = True
                        print(f"🎙️ Grabación PRE-meditación iniciada correctamente con PyTgCalls -> {ruta_grabacion_pre}")
                    except Exception as e_rec:
                        print(f"⚠️ Error iniciando grabación pre-meditación con PyTgCalls: {e_rec}")
            except Exception as e:
                print("Nota iniciando PyTgCalls:", e)

        # Buscar si ya existe un audio o cola de meditación subida hoy por administradores
        ruta_meditacion, info_catalogo_hoy, cola_reproduccion = await buscar_audio_meditacion(client, entidad, admin_ids)
        indice_pista_actual = 0
        pistas_completadas: set[int] = set()
        tarea_espera_post_meditacion: asyncio.Task | None = None
        reproduciendo_meditacion = False
        token_reproduccion = 0  # Se incrementa en cada reproducción; invalida watchdogs de reproducciones anteriores
        segundos_mic_abierto_med = {}  # uid -> segundos continuos con mic abierto durante la meditación (usuarios normales)
        reproduccion_iniciada = False
        aviso_oracion_enviado = False
        aviso_espera_enviado = False
        aviso_meditacion_enviado = False
        alerta_falta_audio_enviada = False
        meditacion_activa_hoy = False
        oracion_activa_hoy = False

        def cancelar_espera_post_meditacion():
            nonlocal tarea_espera_post_meditacion
            try:
                tarea_actual = asyncio.current_task()
            except RuntimeError:
                tarea_actual = None
            if tarea_espera_post_meditacion and not tarea_espera_post_meditacion.done():
                if tarea_espera_post_meditacion is not tarea_actual:
                    tarea_espera_post_meditacion.cancel()
            tarea_espera_post_meditacion = None

        # ---------------- Ecualizador automático de voz (mejorar_audio.py) ----------------
        eq_estado = {
            "manual": None,      # AjusteEQ elegido por un admin con /eq (None = automático)
            "auto": None,        # AjusteEQ calculado por el análisis del audio
            "offset": 0.0,       # segundo del audio con el que arrancó el stream actual
            "t_play": None,
            "t_pausa": None,
            "seg_pausa": 0.0,
            "cambiando": False,  # True mientras se cambia de stream (evita falso "StreamEnded")
        }
        lock_eq = asyncio.Lock()
        lock_fin_pista = asyncio.Lock()
        DURACION_GONG_SEG = obtener_duracion_segundos(obtener_sonido_campana_inicio())  # duración real del audio de inicio (s)
        volumen_actual = 200
        dur_pista_actual = 0.0
        ruta_activa_audio = ""
        ruta_caratula_actual = ""
        ruta_caratula_base = ""
        msg_panel_meditacion_id = None
        ultimo_texto_panel = ""
        tarea_panel_progreso = None
        tarea_callbacks_bot = None
        tarea_preparacion_recursos: asyncio.Task | None = None
        recursos_meditacion_preparados: dict = {}

        try:
            from captura_viral import (
                RingBufferAudioVivo,
                calcular_ventana_menos2_mas1,
                calcular_ventana_retroactiva,
                comprimir_mp4_para_telegram,
                construir_markup_compartir,
                formatear_mm_ss,
                formatear_transcripcion_expandible,
                generar_captura_momento,
                generar_nombre_archivo_mp3,
                generar_subtitulos_ass,
                recortar_audio_mp3,
                recortar_caption_telegram,
                recortar_clip_retroactivo,
                transcribir_tramo_audio,
            )
            ring_buffer_vivo = RingBufferAudioVivo(max_seconds=180.0, sample_rate=GRAB_SAMPLE_RATE, channels=GRAB_CANALES)
        except Exception as e_cv_imp:
            print("Nota importando captura_viral:", e_cv_imp)
            ring_buffer_vivo = None

        URL_RENDER_VIRAL = os.environ.get("URL_RENDER_BOT", "https://bot-meditaciones.onrender.com").rstrip("/")
        _jobs_captura_procesados: set[str] = set()
        _jobs_captura_orden: list[str] = []
        _jobs_captura_ack_pendientes: set[str] = set()
        ultimo_audio_clip_ref: dict = {"ruta": None, "caratula": None, "duracion": 0.0, "info": {}}

        def _editar_aviso_captura(chat_dst, msg_id, texto: str) -> None:
            if not BOT_TOKEN or not chat_dst or not msg_id:
                return
            try:
                url_ed = f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageText"
                payload_ed = json.dumps({
                    "chat_id": str(chat_dst),
                    "message_id": int(msg_id),
                    "text": texto,
                    "parse_mode": "Markdown",
                    "disable_web_page_preview": True,
                }).encode("utf-8")
                urllib.request.urlopen(
                    urllib.request.Request(
                        url_ed,
                        data=payload_ed,
                        headers={"Content-Type": "application/json", "User-Agent": "TobySalaBot/1.0"},
                    ),
                    timeout=12,
                ).close()
            except Exception as e_ed:
                print("Nota editando aviso captura:", e_ed)

        def _borrar_aviso_captura(chat_dst, msg_id) -> None:
            if not BOT_TOKEN or not chat_dst or not msg_id:
                return
            try:
                url_del = f"https://api.telegram.org/bot{BOT_TOKEN}/deleteMessage"
                payload_del = json.dumps({
                    "chat_id": str(chat_dst),
                    "message_id": int(msg_id),
                }).encode("utf-8")
                urllib.request.urlopen(
                    urllib.request.Request(
                        url_del,
                        data=payload_del,
                        headers={"Content-Type": "application/json", "User-Agent": "TobySalaBot/1.0"},
                    ),
                    timeout=10,
                ).close()
            except Exception:
                pass

        def procesar_solicitud_captura_sync(job: dict) -> None:
            modo_j = str(job.get("modo", "reproduccion")).strip().lower()
            uid_j = int(job.get("user_id", 0) or 0)
            uname_j = str(job.get("user_name") or "Participante").strip()
            status_msg_id = job.get("status_msg_id")
            chat_dst = job.get("chat_id") or CHAT_ID
            es_adm_j = bool(job.get("es_admin")) or (uid_j in admin_ids)
            if modo_j == "vivo" and not es_adm_j:
                print(f"Captura vivo rechazada para uid={uid_j} (no admin)")
                _editar_aviso_captura(chat_dst, status_msg_id, "🔒 Solo administradores pueden capturar micrófonos en vivo.")
                return

            ventana_j = float(job.get("ventana_seg", 120.0) or 120.0)
            pre_seg_job = job.get("pre_seg")
            post_seg_job = job.get("post_seg")
            ts_id = int(time.time() * 1000)
            carp_tmp = os.path.join(CARPETA_MEDITACIONES, "capturas_virales")
            os.makedirs(carp_tmp, exist_ok=True)
            ruta_jpg = os.path.join(carp_tmp, f"captura_{ts_id}.jpg")
            ruta_mp4 = os.path.join(carp_tmp, f"clip_{ts_id}.mp4")
            ruta_mp3 = os.path.join(carp_tmp, f"audio_{ts_id}.mp3")
            ruta_ass_tmp = os.path.join(carp_tmp, f"sub_{ts_id}.ass")
            ruta_wav_tmp = None

            pista_obj = cola_reproduccion[indice_pista_actual] if (0 <= indice_pista_actual < len(cola_reproduccion)) else {}
            info_obj = (pista_obj or {}).get("info") or {}
            titulo_custom = str(job.get("titulo") or "").strip()
            titulo_j = titulo_custom or str(info_obj.get("titulo") or (pista_obj or {}).get("titulo") or "Sesión en Sala").strip()
            maestro_j = str(info_obj.get("maestro") or "").strip()

            def _notificar_fallo_captura(msg_err: str) -> None:
                if status_msg_id:
                    _editar_aviso_captura(chat_dst, status_msg_id, msg_err)
                else:
                    try:
                        avisar_con_bot(msg_err)
                    except Exception:
                        pass

            try:
                # Respaldos anti-silencio si la pista terminó justo antes de recibir el job
                ruta_src_rep = ruta_activa_audio if (ruta_activa_audio and os.path.exists(ruta_activa_audio)) else None
                dur_src_rep = dur_pista_actual
                car_src_rep = (
                    ruta_caratula_base
                    if (ruta_caratula_base and os.path.exists(ruta_caratula_base))
                    else (ruta_caratula_actual if (ruta_caratula_actual and os.path.exists(ruta_caratula_actual)) else None)
                )
                if modo_j == "reproduccion" and not ruta_src_rep:
                    r_fb = ultimo_audio_clip_ref.get("ruta")
                    if r_fb and os.path.exists(r_fb):
                        ruta_src_rep = r_fb
                        dur_src_rep = float(ultimo_audio_clip_ref.get("duracion") or dur_src_rep or 0.0)
                        car_fb = ultimo_audio_clip_ref.get("caratula")
                        if car_fb and os.path.exists(car_fb):
                            car_src_rep = car_fb
                        inf_fb = ultimo_audio_clip_ref.get("info") or {}
                        if not titulo_custom and inf_fb.get("titulo"):
                            titulo_j = str(inf_fb.get("titulo")).strip()
                        if not maestro_j and inf_fb.get("maestro"):
                            maestro_j = str(inf_fb.get("maestro")).strip()
                    elif ring_buffer_vivo is not None and ring_buffer_vivo.duration_seconds() >= 2.0:
                        modo_j = "vivo"

                if modo_j == "reproduccion" and ruta_src_rep:
                    t_ini_job = job.get("t_inicio")
                    t_fin_job = job.get("t_fin")
                    t_ref = float(job.get("timestamp_t") or posicion_actual() or 0.0)
                    if t_ini_job is not None and t_fin_job is not None and float(t_fin_job) > float(t_ini_job):
                        t_ini = max(0.0, float(t_ini_job))
                        t_fin = float(t_fin_job)
                        if dur_src_rep > 0:
                            t_fin = min(dur_src_rep, t_fin)
                        if t_fin - t_ini > 300.0:
                            t_ini = t_fin - 300.0
                        if t_fin - t_ini < 1.0:
                            t_ini, t_fin = calcular_ventana_retroactiva(t_ref, ventana_j, dur_src_rep)
                    elif pre_seg_job is not None or post_seg_job is not None:
                        pre_s = float(pre_seg_job if pre_seg_job is not None else 120.0)
                        post_s = float(post_seg_job if post_seg_job is not None else 60.0)
                        t_ini, t_fin = calcular_ventana_menos2_mas1(t_ref, pre_s, post_s, dur_src_rep)
                    else:
                        t_ini, t_fin = calcular_ventana_retroactiva(t_ref, ventana_j, dur_src_rep)
                    ruta_src_audio = ruta_src_rep
                    ruta_src_video = car_src_rep
                elif modo_j == "vivo" and ring_buffer_vivo is not None and ring_buffer_vivo.duration_seconds() >= 2.0:
                    espera_post = min(60.0, max(0.0, float(post_seg_job or 0.0)))
                    if espera_post > 0.0:
                        t_limite = time.time() + espera_post
                        while time.time() < t_limite and not reproduciendo_meditacion:
                            time.sleep(min(1.0, max(0.1, t_limite - time.time())))
                    seg_exportar = (
                        min(180.0, float(pre_seg_job or 120.0) + espera_post)
                        if (pre_seg_job is not None or post_seg_job is not None)
                        else ventana_j
                    )
                    ruta_wav_tmp = os.path.join(carp_tmp, f"vivo_{ts_id}.wav")
                    dur_exp = ring_buffer_vivo.export_wav(ruta_wav_tmp, last_seconds=seg_exportar)
                    if dur_exp <= 1.0:
                        _notificar_fallo_captura("⚠️ No hay suficiente audio grabado en el búfer en vivo para recortar este clip.")
                        return
                    if status_msg_id:
                        _editar_aviso_captura(chat_dst, status_msg_id, "🎬 Audio en vivo capturado. Transcribiendo y generando video karaoke + MP3...")
                    t_ini, t_fin = 0.0, dur_exp
                    titulo_j = titulo_custom or "Momento en Vivo (Micrófono de Sala)"
                    maestro_j = "Participación en Directo"
                    ruta_src_audio = ruta_wav_tmp
                    ruta_src_video = None
                else:
                    _notificar_fallo_captura("⚠️ No hay audio activo ni búfer en vivo suficiente para recortar este clip.")
                    return

                dur_clip_int = max(1, int(round(t_fin - t_ini)))
                img_gen = None
                if not (ruta_src_video and os.path.exists(ruta_src_video)):
                    img_gen = generar_captura_momento(
                        ruta_salida=ruta_jpg,
                        titulo=titulo_j,
                        maestro=maestro_j,
                        t_inicio=t_ini,
                        t_fin=t_fin,
                        capturado_por=uname_j,
                        ruta_video=ruta_src_video,
                        modo=modo_j,
                    )

                mp3_gen = recortar_audio_mp3(ruta_src_audio, t_ini, t_fin, ruta_mp3)
                segmentos_tr = transcribir_tramo_audio(ruta_src_audio, t_ini, t_fin)
                ass_gen = generar_subtitulos_ass(segmentos_tr, ruta_ass_tmp) if segmentos_tr else None
                texto_expandible = formatear_transcripcion_expandible(segmentos_tr, t_ini) if segmentos_tr else ""
                print(
                    f"🎬 Generando clip viral: tramo={t_ini:.1f}s→{t_fin:.1f}s "
                    f"video={os.path.basename(ruta_src_video) if ruta_src_video else 'fallback'} "
                    f"mp3={'sí' if mp3_gen else 'no'} "
                    f"segmentos_tr={len(segmentos_tr)} ass={'sí' if ass_gen else 'no'}"
                )
                clip_gen = recortar_clip_retroactivo(
                    ruta_audio=ruta_src_audio,
                    t_inicio=t_ini,
                    t_fin=t_fin,
                    ruta_salida=ruta_mp4,
                    ruta_video=ruta_src_video,
                    ruta_imagen_fallback=img_gen,
                    ruta_ass=ass_gen,
                )
                if not clip_gen:
                    print(f"⚠️ No se pudo generar el clip MP4 para {titulo_j} ({t_ini:.1f}s→{t_fin:.1f}s).")
                    if not img_gen:
                        try:
                            img_gen = generar_captura_momento(
                                ruta_salida=ruta_jpg,
                                titulo=titulo_j,
                                maestro=maestro_j,
                                t_inicio=t_ini,
                                t_fin=t_fin,
                                capturado_por=uname_j,
                                ruta_video=ruta_src_video,
                                modo=modo_j,
                            )
                        except Exception as e_img_fb:
                            print("Nota generando imagen fallback de captura:", e_img_fb)

                rango_str = f"{formatear_mm_ss(t_ini)} → {formatear_mm_ss(t_fin)}"
                caption = recortar_caption_telegram(
                    f"✨ Mensaje Especial Detectado\n"
                    f"🎵 {titulo_j}\n"
                    f"⏱️ Tramo: {rango_str} ({formatear_mm_ss(dur_clip_int)})\n"
                    f"📸 Capturado por: {uname_j}",
                    1000,
                )
                markup_share = construir_markup_compartir(titulo_j, rango_str)
                chat_entrega = str(chat_dst or CHAT_ID)

                solo_descarga = bool(job.get("solo_descarga"))
                if not solo_descarga:
                    vid_msg_id = None
                    aud_msg_id = None
                    err_vid: dict = {}
                    err_aud: dict = {}
                    if clip_gen and os.path.exists(clip_gen):
                        vid_msg_id = enviar_video_con_bot(
                            clip_gen,
                            caption=caption,
                            reply_markup=markup_share,
                            duration=dur_clip_int,
                            width=1280,
                            height=720,
                            supports_streaming=True,
                            chat_id=chat_entrega,
                            error_out=err_vid,
                        )
                        if vid_msg_id is None and os.path.exists(clip_gen) and os.path.getsize(clip_gen) > 20 * 1024 * 1024:
                            mp4_opt = comprimir_mp4_para_telegram(clip_gen, max_bytes=20 * 1024 * 1024)
                            if mp4_opt and os.path.exists(mp4_opt):
                                vid_msg_id = enviar_video_con_bot(
                                    mp4_opt,
                                    caption=caption,
                                    reply_markup=markup_share,
                                    duration=dur_clip_int,
                                    width=854,
                                    height=480,
                                    supports_streaming=True,
                                    chat_id=chat_entrega,
                                    error_out=err_vid,
                                )

                    if vid_msg_id is None:
                        if not (img_gen and os.path.exists(img_gen)):
                            try:
                                img_gen = generar_captura_momento(
                                    ruta_salida=ruta_jpg,
                                    titulo=titulo_j,
                                    maestro=maestro_j,
                                    t_inicio=t_ini,
                                    t_fin=t_fin,
                                    capturado_por=uname_j,
                                    ruta_video=ruta_src_video,
                                    modo=modo_j,
                                )
                            except Exception as e_img_fb2:
                                print("Nota generando foto fallback tras fallo sendVideo:", e_img_fb2)
                        if img_gen and os.path.exists(img_gen):
                            vid_msg_id = enviar_foto_con_bot(
                                img_gen,
                                caption=caption,
                                reply_markup=markup_share,
                                chat_id=chat_entrega,
                                error_out=err_vid,
                            )

                    if mp3_gen and os.path.exists(mp3_gen):
                        if vid_msg_id:
                            time.sleep(0.8)
                        nombre_mp3 = generar_nombre_archivo_mp3(titulo_j, t_ini)
                        caption_mp3 = caption if not vid_msg_id else recortar_caption_telegram(f"🎧 Audio MP3 · {titulo_j} ({rango_str})", 1000)
                        aud_msg_id = enviar_audio_con_bot(
                            mp3_gen,
                            caption=caption_mp3,
                            title=f"{titulo_j} ({rango_str})",
                            performer=maestro_j or "La Verdad Os Hará Libres",
                            duration=dur_clip_int,
                            reply_to_message_id=vid_msg_id,
                            custom_filename=nombre_mp3,
                            reply_markup=markup_share if not vid_msg_id else None,
                            chat_id=chat_entrega,
                            error_out=err_aud,
                        )
                        if aud_msg_id is None:
                            aud_msg_id = enviar_documento_con_bot(
                                mp3_gen,
                                caption=caption_mp3,
                                reply_to_message_id=vid_msg_id,
                                custom_filename=nombre_mp3,
                                chat_id=chat_entrega,
                                error_out=err_aud,
                            )

                    if not texto_expandible:
                        texto_expandible = (
                            "📝 <b>Texto del clip</b> (toca para expandir):\n"
                            "<blockquote expandable>(Tramo instrumental o en silencio — no se detectó voz hablada en este fragmento)</blockquote>"
                        )

                    reply_target_id = aud_msg_id or vid_msg_id
                    if texto_expandible:
                        if reply_target_id:
                            time.sleep(0.6)
                        enviado_tr = False
                        for target_rep in ([reply_target_id, None] if reply_target_id else [None]):
                            url_msg_tr = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
                            payload_obj = {
                                "chat_id": chat_entrega,
                                "text": texto_expandible,
                                "parse_mode": "HTML",
                                "disable_web_page_preview": True,
                            }
                            if target_rep:
                                payload_obj["reply_to_message_id"] = target_rep
                            payload_tr = json.dumps(payload_obj).encode("utf-8")
                            for _tr_try in range(2):
                                try:
                                    urllib.request.urlopen(
                                        urllib.request.Request(
                                            url_msg_tr,
                                            data=payload_tr,
                                            headers={"Content-Type": "application/json", "User-Agent": "TobySalaBot/1.0"},
                                        ),
                                        timeout=15,
                                    ).close()
                                    enviado_tr = True
                                    break
                                except urllib.error.HTTPError as e_tr_http:
                                    if e_tr_http.code == 429 and _tr_try == 0:
                                        retry_after_tr = 5.0
                                        try:
                                            err_tr = json.loads(e_tr_http.read().decode("utf-8", errors="replace"))
                                            retry_after_tr = float((err_tr.get("parameters") or {}).get("retry_after") or 5.0)
                                        except Exception:
                                            pass
                                        time.sleep(min(max(1.0, retry_after_tr + 1.0), 30.0))
                                        continue
                                    print("Nota enviando transcripción expandible HTML:", e_tr_http)
                                    break
                                except Exception as e_tr_msg:
                                    print("Nota enviando transcripción expandible HTML:", e_tr_msg)
                                    break
                            if enviado_tr:
                                break
                        if not enviado_tr:
                            try:
                                import html as _html_tr
                                import re as _re_tr
                                texto_plano = _re_tr.sub(r"<[^>]+>", "", texto_expandible)
                                texto_plano = _html_tr.unescape(texto_plano)[:4000]
                                url_msg_tr = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
                                payload_plain_obj = {
                                    "chat_id": chat_entrega,
                                    "text": texto_plano,
                                    "disable_web_page_preview": True,
                                }
                                payload_tr_plain = json.dumps(payload_plain_obj).encode("utf-8")
                                urllib.request.urlopen(
                                    urllib.request.Request(
                                        url_msg_tr,
                                        data=payload_tr_plain,
                                        headers={"Content-Type": "application/json", "User-Agent": "TobySalaBot/1.0"},
                                    ),
                                    timeout=15,
                                ).close()
                            except Exception as e_tr_plain:
                                print("Nota enviando transcripción texto plano:", e_tr_plain)

                    if vid_msg_id or aud_msg_id:
                        _borrar_aviso_captura(chat_dst, status_msg_id)
                    else:
                        detalle_err = (
                            err_vid.get("description")
                            or err_aud.get("description")
                            or ""
                        )
                        if BOT_TOKEN and detalle_err:
                            detalle_err = detalle_err.replace(BOT_TOKEN, "[REDACTED]")
                        detalle_err = str(detalle_err).strip()[:140]
                        sufijo_err = f" ({detalle_err})" if detalle_err else ""
                        _notificar_fallo_captura(
                            f"⚠️ No se pudo entregar el clip MP4 ni el audio MP3 a Telegram{sufijo_err}. Reintenta en unos momentos."
                        )
                if clip_gen:
                    try:
                        jid = urllib.parse.quote(str(job.get("id") or ""))
                        if jid and os.path.exists(clip_gen):
                            with open(clip_gen, "rb") as f_clip:
                                clip_bytes = f_clip.read()
                            req_up = urllib.request.Request(
                                f"{URL_RENDER_VIRAL}/api/subir_clip_listo?job_id={jid}",
                                data=clip_bytes,
                                headers={"Content-Type": "video/mp4", "User-Agent": "TobySalaSync/1.0"},
                                method="POST",
                            )
                            urllib.request.urlopen(req_up, timeout=30).close()
                    except Exception as e_up:
                        print("Nota subiendo clip MP4 a Render:", e_up)
            except Exception as e_proc_cap:
                print("Nota procesando captura viral:", e_proc_cap)
                _notificar_fallo_captura(f"⚠️ Error generando el clip: {e_proc_cap}")
            finally:
                for tmp_f in (ruta_wav_tmp, ruta_jpg, ruta_mp4, ruta_mp3, ruta_ass_tmp):
                    if tmp_f and os.path.exists(tmp_f):
                        try:
                            os.remove(tmp_f)
                        except Exception:
                            pass

        async def background_viral_sync():
            ultimo_audio_subido = ""
            ultimo_vivo_upload_ts = 0.0
            backoff_429_until = 0.0
            while True:
                await asyncio.sleep(3.0)
                if time.time() < backoff_429_until:
                    continue
                try:
                    pista_obj = cola_reproduccion[indice_pista_actual] if (0 <= indice_pista_actual < len(cola_reproduccion)) else {}
                    info_obj = (pista_obj or {}).get("info") or {}
                    es_repro = bool(reproduciendo_meditacion and ruta_activa_audio and os.path.exists(ruta_activa_audio))
                    if es_repro:
                        ultimo_audio_clip_ref["ruta"] = ruta_activa_audio
                        ultimo_audio_clip_ref["caratula"] = (
                            ruta_caratula_base
                            if (ruta_caratula_base and os.path.exists(ruta_caratula_base))
                            else ruta_caratula_actual
                        )
                        ultimo_audio_clip_ref["duracion"] = float(dur_pista_actual or 0.0)
                        ultimo_audio_clip_ref["info"] = dict(info_obj or {})
                    if es_repro and ruta_activa_audio != ultimo_audio_subido:
                        ultimo_audio_subido = ruta_activa_audio
                        ruta_subir_preview = ruta_activa_audio
                        def _subir_preview_bg(r_aud: str):
                            try:
                                if os.path.getsize(r_aud) <= 75 * 1024 * 1024:
                                    with open(r_aud, "rb") as f_ap:
                                        aud_bytes = f_ap.read()
                                    req_ap = urllib.request.Request(
                                        f"{URL_RENDER_VIRAL}/api/subir_audio_preview",
                                        data=aud_bytes,
                                        headers={"Content-Type": "audio/mpeg", "User-Agent": "TobySalaSync/1.0"},
                                        method="POST",
                                    )
                                    urllib.request.urlopen(req_ap, timeout=45).close()
                            except Exception as e_ap:
                                print("Nota subiendo audio preview a Render:", e_ap)
                        asyncio.create_task(asyncio.to_thread(_subir_preview_bg, ruta_subir_preview))
                    elif (not es_repro) and ring_buffer_vivo is not None and ring_buffer_vivo.duration_seconds() >= 5.0:
                        ahora_ts = time.time()
                        if (ahora_ts - ultimo_vivo_upload_ts) >= 20.0:
                            ultimo_vivo_upload_ts = ahora_ts
                            def _subir_vivo_bg():
                                tmp_w = os.path.join(CARPETA_MEDITACIONES, "capturas_virales", "prev_vivo.wav")
                                tmp_m = os.path.join(CARPETA_MEDITACIONES, "capturas_virales", "prev_vivo.mp3")
                                try:
                                    os.makedirs(os.path.dirname(tmp_w), exist_ok=True)
                                    d_exp = ring_buffer_vivo.export_wav(tmp_w, last_seconds=180.0)
                                    if d_exp >= 2.0:
                                        fbin = obtener_ffmpeg_bin()
                                        if fbin:
                                            subprocess.run([fbin, "-y", "-i", tmp_w, "-b:a", "64k", "-f", "mp3", tmp_m],
                                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
                                        src_up = tmp_m if (os.path.exists(tmp_m) and os.path.getsize(tmp_m) > 1000) else tmp_w
                                        with open(src_up, "rb") as f_vp:
                                            v_bytes = f_vp.read()
                                        req_vp = urllib.request.Request(
                                            f"{URL_RENDER_VIRAL}/api/subir_audio_preview",
                                            data=v_bytes,
                                            headers={"Content-Type": "audio/mpeg", "User-Agent": "TobySalaSync/1.0"},
                                            method="POST",
                                        )
                                        urllib.request.urlopen(req_vp, timeout=25).close()
                                except Exception:
                                    pass
                            asyncio.create_task(asyncio.to_thread(_subir_vivo_bg))

                    ack_enviados = list(_jobs_captura_ack_pendientes)
                    payload_sync = {
                        "activo": True if (es_repro or (ring_buffer_vivo and ring_buffer_vivo.duration_seconds() >= 2.0)) else False,
                        "modo": "reproduccion" if es_repro else "vivo",
                        "numero": str(info_obj.get("numero") or ""),
                        "tipo": str(info_obj.get("tipo") or "MEDITACION"),
                        "titulo": str(info_obj.get("titulo") or (pista_obj or {}).get("titulo") or "Micrófono en Vivo en Sala"),
                        "maestro": str(info_obj.get("maestro") or ("" if es_repro else "Sala en Directo")),
                        "posicion_seg": round(posicion_actual(), 2) if es_repro else round(ring_buffer_vivo.duration_seconds() if ring_buffer_vivo else 0.0, 2),
                        "duracion_seg": round(dur_pista_actual, 2) if es_repro else 180.0,
                        "en_pausa": bool(eq_estado.get("t_pausa") is not None),
                        "incluir_capturas_pendientes": True,
                        "ack_job_ids": ack_enviados,
                    }

                    def _enviar_ack_rapido(ids_ack: list[str]):
                        if not ids_ack:
                            return
                        try:
                            req_ack = urllib.request.Request(
                                f"{URL_RENDER_VIRAL}/api/ack_capturas",
                                data=json.dumps({"ack_job_ids": ids_ack}).encode("utf-8"),
                                headers={"Content-Type": "application/json", "User-Agent": "TobySalaSync/1.0"},
                                method="POST",
                            )
                            urllib.request.urlopen(req_ack, timeout=10).close()
                        except Exception:
                            pass

                    def _sync_y_poll():
                        nonlocal backoff_429_until
                        if not payload_sync["activo"]:
                            return []
                        hdrs = {"Content-Type": "application/json", "User-Agent": "TobySalaSync/1.0"}
                        try:
                            req_p = urllib.request.Request(
                                f"{URL_RENDER_VIRAL}/api/reproduccion_actual",
                                data=json.dumps(payload_sync).encode("utf-8"),
                                headers=hdrs,
                                method="POST",
                            )
                            with urllib.request.urlopen(req_p, timeout=20) as resp_p:
                                data_p = json.loads(resp_p.read().decode("utf-8"))
                            for aid in ack_enviados:
                                _jobs_captura_ack_pendientes.discard(aid)
                            if isinstance(data_p, dict) and "jobs" in data_p:
                                return data_p.get("jobs") or []
                        except Exception as e_sp:
                            if "429" in str(e_sp):
                                backoff_429_until = time.time() + 8.0
                                print("Nota sync viral Render 429 (aplicando backoff breve):", e_sp)
                                return []

                        try:
                            qs_ack = f"?ack={urllib.parse.quote(','.join(ack_enviados))}" if ack_enviados else ""
                            req_g = urllib.request.Request(
                                f"{URL_RENDER_VIRAL}/api/capturas_pendientes{qs_ack}",
                                headers={"User-Agent": "TobySalaSync/1.0"},
                                method="GET",
                            )
                            with urllib.request.urlopen(req_g, timeout=20) as resp:
                                data_g = json.loads(resp.read().decode("utf-8"))
                            for aid in ack_enviados:
                                _jobs_captura_ack_pendientes.discard(aid)
                            return data_g.get("jobs", [])
                        except Exception as e_gp:
                            if "429" in str(e_gp):
                                backoff_429_until = time.time() + 8.0
                            return []

                    jobs = await asyncio.to_thread(_sync_y_poll)
                    nuevos_acks = []
                    for jb in jobs or []:
                        jid = str(jb.get("id") or "").strip()
                        if jid:
                            _jobs_captura_ack_pendientes.add(jid)
                            nuevos_acks.append(jid)
                            if jid in _jobs_captura_procesados:
                                continue
                            _jobs_captura_procesados.add(jid)
                            _jobs_captura_orden.append(jid)
                            while len(_jobs_captura_orden) > 200:
                                viejo_id = _jobs_captura_orden.pop(0)
                                _jobs_captura_procesados.discard(viejo_id)
                        print(f"🎬 Procesando captura recibida: {jid or '(sin id)'} ({jb.get('modo')})")
                        asyncio.create_task(asyncio.to_thread(procesar_solicitud_captura_sync, jb))
                    if nuevos_acks:
                        asyncio.create_task(asyncio.to_thread(_enviar_ack_rapido, nuevos_acks))
                except Exception:
                    pass

        client.loop.create_task(background_viral_sync())

        def construir_teclado_reproduccion(en_pausa: bool):
            boton_play_pausa = (
                {"text": "▶️ Reanudar", "callback_data": "panel_play"}
                if en_pausa else
                {"text": "⏸️ Pausa", "callback_data": "panel_pausa"}
            )
            return {
                "inline_keyboard": [
                    [
                        {"text": "⏪ -30s", "callback_data": "panel_rewind"},
                        boton_play_pausa,
                        {"text": "⏩ +30s", "callback_data": "panel_forward"},
                    ],
                    [
                        {"text": "🔉 Vol -", "callback_data": "panel_voldown"},
                        {"text": "⏹️ Detener", "callback_data": "panel_stop"},
                        {"text": "🔊 Vol +", "callback_data": "panel_volup"},
                    ],
                    [
                        {"text": "➕ Encolar Audio", "callback_data": "panel_encolar"},
                        {"text": "📋 Ver Cola", "callback_data": "panel_vercola"},
                        {"text": "⏭️ Saltar", "callback_data": "panel_nextaudio"},
                    ],
                    [
                        {"text": "🗑️ Limpiar Cola", "callback_data": "panel_limpiarcola"},
                        {"text": "🎤 Sig. Turno", "callback_data": "panel_nextturno"},
                        {"text": "✋ Limpiar Turnos", "callback_data": "panel_limpiarturnos"},
                    ],
                    [
                        {"text": "🎬 PANTALLA EDITAR MENSAJE ESPECIAL", "url": f"{URL_RENDER_VIRAL}/webapp/captura"},
                        {"text": "🔴 CAPTURAR MOMENTO [- 2/+ 1]", "callback_data": "panel_capturar_viral", "style": "danger"},
                    ]
                ]
            }

        def construir_texto_panel(pos_s: float, dur_s: float, info: dict, en_pausa: bool, vol: int = 100) -> str:
            num = (info or {}).get("numero", "")
            tit = (info or {}).get("titulo", "Meditación Diaria")
            maestro = (info or {}).get("maestro", "Alaniso")
            tipo_pnl = str((info or {}).get("tipo", "MEDITACION")).strip().upper()
            if not tipo_pnl or tipo_pnl == "MEDITACION":
                if "MENSAJE" in str(tit).upper():
                    tipo_pnl = "MENSAJE"
            es_msg = "MENSAJE" in tipo_pnl

            icono_estado = "⏸️ *(En pausa)*" if en_pausa else "▶️ *(En reproducción)*"
            barra = generar_barra_progreso(pos_s, dur_s, ancho=14)
            t_act = formatear_tiempo_mm_ss(pos_s)
            t_tot = formatear_tiempo_mm_ss(dur_s)
            pct = int(round((pos_s / max(1.0, dur_s)) * 100))
            pct = max(0, min(100, pct))

            if es_msg:
                encabezado = f"📜✨ **MENSAJE #{num}** — *{tit}*" if num else f"📜✨ **{tit}**"
            else:
                encabezado = f"🧘✨ **MEDITACIÓN #{num}** — *{tit}*" if num else f"🧘✨ **{tit}**"

            # Información de la cola de reproducción
            total_cola = len(cola_reproduccion)
            if total_cola > 1:
                sig_txt = ""
                if indice_pista_actual + 1 < total_cola:
                    sig_item = cola_reproduccion[indice_pista_actual + 1]
                    sig_info = sig_item.get("info") or {}
                    sig_num = sig_info.get("numero")
                    sig_nom = sig_item.get("titulo") or sig_info.get("titulo") or "Audio"
                    sig_tipo_raw = str(sig_info.get("tipo", "")).upper()
                    sig_es_msg = "MENSAJE" in sig_tipo_raw or "MENSAJE" in str(sig_nom).upper()
                    sig_tipo = "Mensaje" if sig_es_msg else "Meditación"
                    pref_sig = f"{sig_tipo} #{sig_num}: " if sig_num else f"{sig_tipo}: "
                    sig_txt = f"\n⏳ **Próximo en cola:** *{pref_sig}{sig_nom}*"
                info_cola = f"📋 **Cola:** Pista {indice_pista_actual + 1} de {total_cola}{sig_txt}\n\n"
            else:
                info_cola = "📋 **Cola:** Pista 1 de 1 *(Prioridad oficial #1 activa)*\n\n"

            return (
                f"{encabezado}\n"
                f"👤 **Maestro:** {maestro}\n"
                f"🔊 **Volumen:** {vol}%\n\n"
                f"{icono_estado}\n"
                f"`{t_act}`  {barra}  `{t_tot}` ({pct}%)\n\n"
                f"{info_cola}"
                f"*(Controles táctiles solo para administradores)*"
            )

        async def actualizar_panel_progreso(forzar: bool = False):
            nonlocal msg_panel_meditacion_id, ultimo_texto_panel
            if not msg_panel_meditacion_id:
                return
            try:
                pos = posicion_actual()
                dur = dur_pista_actual or 1800.0
                en_pausa = eq_estado.get("t_pausa") is not None
                vol_pct = int(round((volumen_actual / 200.0) * 100)) if volumen_actual > 100 else volumen_actual
                nuevo_texto = construir_texto_panel(pos, dur, info_catalogo_hoy, en_pausa, vol_pct)
                if forzar or nuevo_texto != ultimo_texto_panel:
                    nuevo_teclado = construir_teclado_reproduccion(en_pausa)
                    exito = await editar_mensaje_bot(msg_panel_meditacion_id, nuevo_texto, reply_markup=nuevo_teclado)
                    if exito:
                        ultimo_texto_panel = nuevo_texto
            except Exception as e_pnl:
                print("Nota actualizando panel progreso:", e_pnl)

        async def _bucle_panel_progreso():
            nonlocal msg_panel_meditacion_id
            while reproduciendo_meditacion:
                try:
                    await asyncio.sleep(2)
                    if not reproduciendo_meditacion:
                        break
                    await actualizar_panel_progreso(forzar=False)
                except asyncio.CancelledError:
                    break
                except Exception as e_bucle:
                    print("Nota en bucle de panel de progreso:", e_bucle)

        def eq_efectivo():
            if not MEJORA_AUDIO:
                return None
            return eq_estado["manual"] or eq_estado["auto"]

        def iniciar_seguimiento_posicion(offset: float):
            eq_estado.update(offset=offset, t_play=time.monotonic(), t_pausa=None, seg_pausa=0.0)

        def marcar_pausa():
            if eq_estado["t_play"] and eq_estado["t_pausa"] is None:
                eq_estado["t_pausa"] = time.monotonic()

        def marcar_reanudacion():
            if eq_estado["t_pausa"] is not None:
                eq_estado["seg_pausa"] += time.monotonic() - eq_estado["t_pausa"]
                eq_estado["t_pausa"] = None

        def posicion_actual() -> float:
            if not eq_estado["t_play"]:
                return 0.0
            ref = eq_estado["t_pausa"] or time.monotonic()
            return max(0.0, eq_estado["offset"] + ref - eq_estado["t_play"] - eq_estado["seg_pausa"])

        async def cerrar_pantalla_emision_video():
            """Cierra de forma limpia la transmisión de video/pantalla compartida en Telegram sin salir de la llamada ni interrumpir micrófonos ni grabación."""
            nonlocal ruta_caratula_actual, ruta_caratula_base, tgcalls, destino, client, input_call
            print("📺 Cerrando pantalla de emisión de video en Telegram...")
            ruta_caratula_actual = ""
            ruta_caratula_base = ""

            # 1. Detener presentación a nivel PyTgCalls / WebRTC si estaba activa
            if tgcalls:
                try:
                    resolved_dest = await tgcalls.resolve_chat_id(destino)
                    if hasattr(tgcalls, "_join_presentation"):
                        await tgcalls._join_presentation(resolved_dest, False)
                    if hasattr(tgcalls, "_binding") and hasattr(tgcalls._binding, "stop_presentation"):
                        try:
                            await tgcalls._binding.stop_presentation(resolved_dest)
                        except Exception:
                            pass
                    if hasattr(tgcalls, "_presentations"):
                        tgcalls._presentations.discard(resolved_dest)
                        tgcalls._presentations.discard(destino)
                except Exception as e_tg_pres:
                    print("Nota cerrando presentación en PyTgCalls:", e_tg_pres)

            # 2. Dejar la presentación en Telegram MTProto para que la ventana de video se cierre en todos los dispositivos
            if client and input_call:
                try:
                    from telethon.tl.functions.phone import LeaveGroupCallPresentationRequest
                    await client(LeaveGroupCallPresentationRequest(call=input_call))
                    print("✅ Pantalla de emisión cerrada con LeaveGroupCallPresentationRequest.")
                except Exception as e_lv_pres:
                    print("Nota enviando LeaveGroupCallPresentationRequest:", e_lv_pres)

                # 3. Notificar video_stopped=True para el robot
                try:
                    from telethon.tl.types import InputPeerSelf
                    from telethon.tl.functions.phone import EditGroupCallParticipantRequest
                    await client(EditGroupCallParticipantRequest(
                        call=input_call,
                        participant=InputPeerSelf(),
                        video_stopped=True
                    ))
                    print("✅ Video confirmado detenido con EditGroupCallParticipantRequest(video_stopped=True).")
                except Exception as e_ed_vid:
                    print("Nota notificando video_stopped:", e_ed_vid)

        async def preparar_audio_eq(ruta_especifica: str | None = None) -> str:
            """Devuelve el audio ya mejorado (con caché) o el original si algo falla."""
            if not MEJORA_AUDIO:
                return ruta_especifica or (ruta_meditacion or "")

            if ruta_especifica is None:
                # Pre-procesa todas las pistas de la cola en segundo plano
                rutas_a_preparar = [p["ruta"] for p in cola_reproduccion if p.get("ruta") and os.path.exists(p["ruta"])]
                if not rutas_a_preparar and ruta_meditacion:
                    rutas_a_preparar = [ruta_meditacion]
                for r in rutas_a_preparar:
                    async with lock_eq:
                        try:
                            if eq_estado["manual"] is None and eq_estado["auto"] is None:
                                eq_estado["auto"] = await analizar_audio_async(r)
                            await mejorar_audio_async(r, eq_efectivo())
                        except Exception as e:
                            print(f"Nota pre-procesando {r}:", e)
                return cola_reproduccion[0]["ruta"] if cola_reproduccion else (ruta_meditacion or "")

            if not os.path.exists(ruta_especifica):
                return ruta_especifica
            async with lock_eq:
                try:
                    if eq_estado["manual"] is None and eq_estado["auto"] is None:
                        eq_estado["auto"] = await analizar_audio_async(ruta_especifica)
                    return await mejorar_audio_async(ruta_especifica, eq_efectivo())
                except Exception as e:
                    print(f"Nota preparando audio mejorado ({ruta_especifica}):", e)
                    return ruta_especifica

        async def aplicar_eq_en_vivo() -> str:
            """Re-procesa con los niveles actuales y cambia el stream desde el mismo segundo."""
            if not (MEJORA_AUDIO and tgcalls and reproduciendo_meditacion and ruta_meditacion):
                return "guardado"
            async with lock_eq:
                try:
                    nuevo = await mejorar_audio_async(ruta_meditacion, eq_efectivo())
                    if nuevo == ruta_meditacion:
                        return "error"
                    pos = posicion_actual()  # se calcula DESPUÉS del render para no perder continuidad
                    en_pausa = eq_estado["t_pausa"] is not None
                    destino_resto = os.path.join(CARPETA_MEDITACIONES, "meditacion_eq_resto.mp3")
                    ruta_resto = await recortar_desde_async(nuevo, pos, destino_resto)
                    if ruta_resto == nuevo and pos > 1:
                        return "error"
                    eq_estado["cambiando"] = True
                    try:
                        ruta_resto_pcm = await asyncio.to_thread(convertir_audio_a_pcm, ruta_resto)
                        if ruta_resto_pcm.endswith(".raw") and os.path.exists(ruta_resto_pcm):
                            stream_eq = Stream(
                                microphone=AudioStream(
                                    media_source=MediaSource.FILE,
                                    path=os.path.abspath(ruta_resto_pcm),
                                    parameters=AudioParameters(48000, 2)
                                )
                            )
                            await tgcalls.play(destino, stream_eq)
                        else:
                            await tgcalls.play(destino, ruta_resto)
                        iniciar_seguimiento_posicion(pos)
                        if en_pausa:
                            await tgcalls.pause(destino)
                            marcar_pausa()
                        await asyncio.sleep(3)
                    finally:
                        eq_estado["cambiando"] = False
                    return "ok"
                except Exception as e:
                    print("Error aplicando ecualizador en vivo:", e)
                    return "error"

        if (cola_reproduccion or ruta_meditacion):
            # Pre-procesa en segundo plano para que los recursos (audio con gong y video carátula) estén listos
            async def _preparar_meditacion_completa():
                try:
                    nonlocal ruta_caratula_actual, ruta_caratula_base, ruta_activa_audio
                    audio_base = (await preparar_audio_eq()) if MEJORA_AUDIO else (ruta_meditacion or (cola_reproduccion[0]["ruta"] if cola_reproduccion else ""))
                    if audio_base and os.path.exists(audio_base):
                        audio_con_gong = await asyncio.to_thread(agregar_gongs_al_audio, audio_base)
                        audio_con_gong = os.path.abspath(audio_con_gong)
                        recursos_meditacion_preparados["audio"] = audio_con_gong
                        ruta_activa_audio = audio_con_gong

                        p_act = cola_reproduccion[0] if cola_reproduccion else {}
                        inf_act = p_act.get("info") or info_catalogo_hoy or {}
                        n_act = inf_act.get("numero", "")
                        t_act = inf_act.get("titulo", "Meditación Diaria")
                        m_act = inf_act.get("maestro", "Alaniso")
                        tipo_act = inf_act.get("tipo") or ("MENSAJE" if "MENSAJE" in str(t_act).upper() else "MEDITACION")
                        dur_base_orig = obtener_duracion_segundos(audio_base)
                        dur_e = obtener_duracion_segundos(audio_con_gong if os.path.exists(audio_con_gong) else audio_base)
                        if dur_e < (dur_base_orig - 5.0):
                            dur_e = dur_base_orig
                        if dur_e <= 0:
                            dur_e = 1800.0
                        vid = await asyncio.to_thread(
                            generar_caratula_meditacion,
                            n_act, t_act, m_act, dur_e, None, tipo_act, None, 0, audio_con_gong
                        )
                        if vid and os.path.exists(vid) and vid.lower().endswith((".mp4", ".jpg", ".png")):
                            recursos_meditacion_preparados["video"] = os.path.abspath(vid)
                            ruta_caratula_actual = recursos_meditacion_preparados["video"]
                            ruta_caratula_base = recursos_meditacion_preparados["video"]
                        print(f"✨ Recursos ({tipo_act} #{n_act}) pre-generados exitosamente en segundo plano.")
                        # Pre-generar carátulas del resto de la cola en segundo plano
                        if cola_reproduccion and len(cola_reproduccion) > 1:
                            asyncio.create_task(asyncio.to_thread(pre_generar_caratulas_cola, list(cola_reproduccion)))
                except Exception as e_p:
                    print("Nota pre-procesando meditacion en segundo plano:", e_p)
            tarea_preparacion_recursos = asyncio.create_task(_preparar_meditacion_completa())

        async def _watchdog_fin_pista(p_idx: int, dur_s: float, mi_token: int):
            margen = 8.0
            espera = max(10.0, dur_s + margen)
            print(f"⏱️ Watchdog armado para pista {p_idx + 1}: dur={dur_s:.1f}s, espera={espera:.1f}s.")
            await asyncio.sleep(espera)
            nonlocal reproduciendo_meditacion, indice_pista_actual, token_reproduccion, tarea_panel_progreso, msg_panel_meditacion_id, tarea_espera_post_meditacion
            async with lock_fin_pista:
                if reproduciendo_meditacion and indice_pista_actual == p_idx and mi_token == token_reproduccion and p_idx not in pistas_completadas and not eq_estado["cambiando"]:
                    print(f"⏰ Watchdog: Tiempo cumplido para pista {p_idx + 1} ({dur_s:.1f}s). Finalizando automáticamente...")
                    pistas_completadas.add(p_idx)
                    eq_estado["cambiando"] = True
                    if cola_reproduccion and p_idx < len(cola_reproduccion):
                        cola_reproduccion[p_idx]["finalizado"] = True
                        cola_reproduccion[p_idx]["completado"] = True
                        guardar_cola_hoy(cola_reproduccion)
                    if tarea_panel_progreso and not tarea_panel_progreso.done():
                        tarea_panel_progreso.cancel()
                    if msg_panel_meditacion_id:
                        try:
                            t_tot_str = formatear_tiempo_mm_ss(dur_s)
                            inf_wd = (cola_reproduccion[p_idx].get("info") if (cola_reproduccion and p_idx < len(cola_reproduccion)) else (info_catalogo_hoy or {})) or {}
                            num_wd = inf_wd.get("numero", "")
                            tit_wd = inf_wd.get("titulo", "")
                            tipo_wd = str(inf_wd.get("tipo", "MEDITACION")).strip().upper()
                            if not tipo_wd or tipo_wd == "MEDITACION":
                                if "MENSAJE" in str(tit_wd).upper():
                                    tipo_wd = "MENSAJE"
                            es_msg_wd = "MENSAJE" in tipo_wd
                            lbl_item = "MENSAJE" if es_msg_wd else "MEDITACIÓN"
                            lbl_concluido = "CONCLUIDO" if es_msg_wd else "CONCLUIDA"
                            icono_item = "📜" if es_msg_wd else "🧘"
                            cabecera_fin = f"{icono_item} **{lbl_item} #{num_wd} {lbl_concluido}**" if num_wd else f"{icono_item} **{lbl_item} {lbl_concluido}**"
                            txt_fin = (
                                f"{cabecera_fin}\n\n"
                                f"⏱️ **Duración:** {t_tot_str}\n"
                                f"🔓 **Micrófonos restablecidos.** ¡Gracias por su práctica y presencia!"
                            )
                            await editar_mensaje_bot(msg_panel_meditacion_id, txt_fin, reply_markup={"inline_keyboard": []})
                        except Exception:
                            pass
                        msg_panel_meditacion_id = None

                    # Sincronizar cola por si se agregó un audio adicional durante la reproducción
                    await sincronizar_cola_con_render_y_grupo(client, entidad, cola_reproduccion)

                    if p_idx + 1 < len(cola_reproduccion):
                        sig_idx = p_idx + 1
                        indice_pista_actual = sig_idx  # Avanzar puntero inmediatamente a la siguiente pista
                        siguiente_item = cola_reproduccion[sig_idx]
                        inf_sig = siguiente_item.get("info")
                        tit_sig_raw = siguiente_item.get('titulo', 'Audio')
                        ico_sig = "📜" if (inf_sig and "MENSAJE" in str(inf_sig.get("tipo", "")).upper()) or ("MENSAJE" in str(tit_sig_raw).upper()) else "🧘"
                        txt_sig = formatear_info_audio(inf_sig) if inf_sig else f"{ico_sig} **Audio #{sig_idx + 1}:** {tit_sig_raw}"
                        espera_min = int((inf_sig or {}).get("espera_post_meditacion_min", 30 if p_idx == 0 else 0))
                        if espera_min > 0:
                            reproduciendo_meditacion = False
                            eq_estado["cambiando"] = False
                            await desbloquear_todos_los_participantes()
                            await _emitir_anuncio_cierre_tts(p_idx)
                            await reanudar_grabacion_automatica("watchdog_espera_entre_pistas")
                            avisar_con_bot(
                                f"🧘 **Primera reproducción finalizada.** Los micrófonos han sido restablecidos.\n\n"
                                f"⏳ **En {espera_min} minutos se reproducirá automáticamente el siguiente audio encolado:**\n{txt_sig}",
                                es_efimero=False
                            )
                            print(f"⏳ Esperando {espera_min} minutos antes de reproducir pista {sig_idx + 1}...")
                            cancelar_espera_post_meditacion()
                            async def _esperar_wd_sig(idx_target, mins):
                                nonlocal tarea_espera_post_meditacion
                                try:
                                    await asyncio.sleep(mins * 60)
                                    tarea_espera_post_meditacion = None
                                    if not reproduciendo_meditacion and idx_target not in pistas_completadas:
                                        print(f"⏰ Espera de {mins} min concluida (watchdog): iniciando automáticamente Pista #{idx_target + 1}...")
                                        await reproducir_meditacion(idx_target)
                                except asyncio.CancelledError:
                                    print(f"⏹️ Espera post-meditación (watchdog) de {mins} min cancelada por comando manual.")
                            tarea_espera_post_meditacion = asyncio.create_task(_esperar_wd_sig(sig_idx, espera_min))
                        else:
                            avisar_con_bot(
                                f"🔔 **Pista {p_idx + 1} finalizada.**\n\n▶️ **Continuando con la pista {sig_idx + 1} de {len(cola_reproduccion)}:**\n{txt_sig}\n\n{ico_sig} Por favor continúen en silencio...",
                                es_efimero=True
                            )
                            await reproducir_meditacion(sig_idx)
                    else:
                        reproduciendo_meditacion = False
                        eq_estado["cambiando"] = False
                        print("Watchdog: Sesión de meditación/mensaje concluida exitosamente.")
                        await desbloquear_todos_los_participantes()
                        await _emitir_anuncio_cierre_tts(p_idx)
                        avisar_con_bot("🧘 **Sesión finalizada:** Los micrófonos han sido restablecidos. ¡Esperamos que hayan tenido una gran sesión!", es_efimero=False)
                        await reanudar_grabacion_automatica("watchdog_fin_sesion")


        async def saltar_a_posicion(nueva_pos: float) -> bool:
            nonlocal token_reproduccion, dur_pista_actual, ruta_activa_audio, ruta_caratula_actual, ruta_caratula_base
            if not (tgcalls and reproduciendo_meditacion and ruta_activa_audio):
                return False
            try:
                en_pausa = eq_estado.get("t_pausa") is not None
                dur_total = dur_pista_actual or 1800.0
                nueva_pos = max(0.0, min(max(0.0, dur_total - 5.0), nueva_pos))
                token_seek = int(time.time() * 1000) % 1000000
                destino_seek = os.path.join(CARPETA_MEDITACIONES, f"meditacion_seek_{token_seek}.mp3")

                if nueva_pos <= 1.0:
                    ruta_seek = ruta_activa_audio
                else:
                    ruta_seek = await recortar_desde_async(ruta_activa_audio, nueva_pos, destino_seek)
                    if not os.path.exists(ruta_seek) or os.path.getsize(ruta_seek) < 5000:
                        ruta_seek = ruta_activa_audio

                try:
                    num_m = (info_catalogo_hoy or {}).get("numero", "")
                    tit_m = (info_catalogo_hoy or {}).get("titulo", "Meditación Diaria")
                    m_m = (info_catalogo_hoy or {}).get("maestro", "Alaniso")
                    tipo_m = (info_catalogo_hoy or {}).get("tipo") or ("MENSAJE" if "MENSAJE" in str(tit_m).upper() else "MEDITACION")
                    vid_seek = (cola_reproduccion[indice_pista_actual].get("info") or {}).get("video_id") or ""
                    tag_seek = generar_tag_pista(tipo_m, num_m, vid_seek, tit_m, m_m, indice_pista_actual, ruta_activa_audio)
                    ruta_video_base = (
                        ruta_caratula_base
                        if (ruta_caratula_base and os.path.exists(ruta_caratula_base) and ruta_caratula_base.lower().endswith(".mp4"))
                        else (
                            ruta_caratula_actual
                            if (ruta_caratula_actual and os.path.exists(ruta_caratula_actual) and ruta_caratula_actual.lower().endswith(".mp4") and "caratula_seek_" not in os.path.basename(ruta_caratula_actual))
                            else os.path.join(CARPETA_MEDITACIONES, f"caratula_{tag_seek}.mp4")
                        )
                    )
                    if os.path.exists(ruta_video_base) and "caratula_seek_" not in os.path.basename(ruta_video_base):
                        ruta_caratula_base = ruta_video_base
                    destino_video_seek = os.path.join(CARPETA_MEDITACIONES, f"caratula_seek_{token_seek}.mp4")
                    if os.path.exists(ruta_video_base) and os.path.getsize(ruta_video_base) > 5000:
                        import subprocess
                        cmd_seek_vid = [
                            "ffmpeg", "-y", "-ss", str(nueva_pos), "-i", ruta_video_base,
                            "-c", "copy", destino_video_seek
                        ]
                        await asyncio.to_thread(subprocess.run, cmd_seek_vid, capture_output=True)
                        if os.path.exists(destino_video_seek) and os.path.getsize(destino_video_seek) > 5000:
                            ruta_caratula_actual = destino_video_seek
                        else:
                            ruta_caratula_actual = ruta_video_base
                    else:
                        ruta_caratula_actual = await asyncio.to_thread(
                            generar_caratula_meditacion,
                            num_m, tit_m, m_m, dur_total, None, tipo_m, vid_seek, indice_pista_actual, ruta_activa_audio
                        )
                except Exception as e_car_seek:
                    print("Nota actualizando carátula en salto:", e_car_seek)

                from pytgcalls.types import MediaStream, AudioQuality
                from pytgcalls.types.raw import VideoParameters
                if ruta_caratula_actual and os.path.exists(ruta_caratula_actual):
                    ff_params_seek = "-loop 1" if ruta_caratula_actual.lower().endswith((".jpg", ".png", ".jpeg")) else None
                    stream_seek = MediaStream(
                        ruta_caratula_actual,
                        audio_path=ruta_seek,
                        video_parameters=VideoParameters(width=1280, height=720, frame_rate=15),
                        audio_parameters=AudioQuality.STUDIO,
                        ffmpeg_parameters=ff_params_seek,
                    )
                else:
                    stream_seek = MediaStream(
                        ruta_seek,
                        audio_parameters=AudioQuality.STUDIO,
                    )

                eq_estado["cambiando"] = True
                try:
                    await tgcalls.play(destino, stream_seek)
                    iniciar_seguimiento_posicion(nueva_pos)
                    try:
                        await tgcalls.unmute(destino)
                        await tgcalls.change_volume_call(destino, volumen_actual)
                    except Exception:
                        pass
                    if en_pausa:
                        await tgcalls.pause(destino)
                        marcar_pausa()
                    await asyncio.sleep(1.0)
                finally:
                    eq_estado["cambiando"] = False

                token_reproduccion += 1
                dur_restante = max(5.0, dur_total - nueva_pos)
                client.loop.create_task(_watchdog_fin_pista(indice_pista_actual, dur_restante, token_reproduccion))
                await actualizar_panel_progreso(forzar=True)
                return True
            except Exception as e_seek:
                print("Error en saltar_a_posicion:", e_seek)
                return False

        lock_panel_seek = asyncio.Lock()

        async def _bucle_callbacks_bot():
            """Monitorea eventos del panel de control vía IPC (control_panel_ipc.json) sin colisionar con el bot de Telegram."""
            ipc_file = os.path.join("data", "control_panel_ipc.json")
            ultimo_ts = time.time()
            print("🔘 Sistema de control del panel (⏪, ⏩, ▶️, ⏸️, ➕ Encolar, 🎤 Turnos) activo y sincronizado vía IPC.")

            while True:
                try:
                    await asyncio.sleep(0.2)
                    if not os.path.exists(ipc_file):
                        continue

                    try:
                        with open(ipc_file, "r", encoding="utf-8") as f_ipc:
                            ev_ipc = json.load(f_ipc)
                    except Exception:
                        continue

                    ts = ev_ipc.get("timestamp", 0)
                    if ts <= ultimo_ts:
                        continue

                    ultimo_ts = ts
                    accion = ev_ipc.get("accion", "")
                    cq_data = f"panel_{accion}"
                    sender_id = ev_ipc.get("sender_id")
                    nom_sender = ev_ipc.get("sender_nom", "Admin")

                    nonlocal volumen_actual, reproduciendo_meditacion, indice_pista_actual, token_reproduccion, oracion_activa_hoy

                    if cq_data == "panel_rewind":
                        async with lock_panel_seek:
                            if reproduciendo_meditacion:
                                pos_act = posicion_actual()
                                nueva_pos = max(0.0, pos_act - 30.0)
                                print(f"⏪ Botón [-30s] presionado por {nom_sender}. De {pos_act:.1f}s a {nueva_pos:.1f}s.")
                                await saltar_a_posicion(nueva_pos)
                    elif cq_data == "panel_forward":
                        async with lock_panel_seek:
                            if reproduciendo_meditacion:
                                pos_act = posicion_actual()
                                dur_tot = dur_pista_actual or 1800.0
                                nueva_pos = min(max(0.0, dur_tot - 5.0), pos_act + 30.0)
                                print(f"⏩ Botón [+30s] presionado por {nom_sender}. De {pos_act:.1f}s a {nueva_pos:.1f}s.")
                                await saltar_a_posicion(nueva_pos)
                    elif cq_data == "panel_pausa":
                        if tgcalls and reproduciendo_meditacion:
                            try:
                                await tgcalls.pause(destino)
                                marcar_pausa()
                                await actualizar_panel_progreso(forzar=True)
                                print(f"⏸️ Botón [Pausa] presionado por {nom_sender}.")
                            except Exception as e_p:
                                print("Error pausando desde botón:", e_p)
                    elif cq_data == "panel_play":
                        if tgcalls and reproduciendo_meditacion and eq_estado.get("t_pausa") is not None:
                            try:
                                await tgcalls.resume(destino)
                                marcar_reanudacion()
                                await actualizar_panel_progreso(forzar=True)
                                print(f"▶️ Botón [Reanudar] presionado por {nom_sender}.")
                            except Exception as e_r:
                                print("Error reanudando desde botón:", e_r)
                        elif not reproduciendo_meditacion:
                            cancelar_espera_post_meditacion()
                            await sincronizar_cola_con_render_y_grupo(client, entidad, cola_reproduccion)
                            while indice_pista_actual in pistas_completadas and indice_pista_actual + 1 < len(cola_reproduccion):
                                indice_pista_actual += 1
                            if cola_reproduccion and indice_pista_actual < len(cola_reproduccion):
                                await reproducir_meditacion(indice_pista_actual)
                    elif cq_data == "panel_voldown":
                        volumen_actual = max(10, volumen_actual - 20)
                        vol_pct = int(round((volumen_actual / 200.0) * 100)) if volumen_actual > 100 else volumen_actual
                        if tgcalls:
                            try:
                                await tgcalls.change_volume_call(destino, volumen_actual)
                                await actualizar_panel_progreso(forzar=True)
                                print(f"🔉 Botón [Vol -] presionado por {nom_sender}: {vol_pct}%.")
                            except Exception:
                                pass
                    elif cq_data == "panel_volup":
                        volumen_actual = min(200, volumen_actual + 20)
                        vol_pct = int(round((volumen_actual / 200.0) * 100)) if volumen_actual > 100 else volumen_actual
                        if tgcalls:
                            try:
                                await tgcalls.change_volume_call(destino, volumen_actual)
                                await actualizar_panel_progreso(forzar=True)
                                print(f"🔊 Botón [Vol +] presionado por {nom_sender}: {vol_pct}%.")
                            except Exception:
                                pass
                    elif cq_data == "panel_stop":
                        cancelar_espera_post_meditacion()
                        token_reproduccion += 1
                        reproduciendo_meditacion = False
                        print(f"⏹️ Botón [Detener] presionado por {nom_sender}.")
                        try:
                            await cerrar_pantalla_emision_video()
                        except Exception:
                            pass
                        if tgcalls:
                            try:
                                await tgcalls.leave_call(destino)
                            except Exception:
                                pass
                        await reanudar_grabacion_automatica("panel_stop")
                        if tarea_panel_progreso and not tarea_panel_progreso.done():
                            tarea_panel_progreso.cancel()
                        if msg_panel_meditacion_id:
                            try:
                                await editar_mensaje_bot(
                                    msg_panel_meditacion_id,
                                    "⏹️ **REPRODUCCIÓN DETENIDA POR ADMINISTRADOR**\n🔓 Micrófonos desbloqueados.",
                                    reply_markup={"inline_keyboard": []}
                                )
                            except Exception:
                                pass
                            msg_panel_meditacion_id = None
                    elif cq_data in ("panel_nextaudio", "panel_saltaraudio"):
                        cancelar_espera_post_meditacion()
                        await sincronizar_cola_con_render_y_grupo(client, entidad, cola_reproduccion)
                        if reproduciendo_meditacion:
                            pistas_completadas.add(indice_pista_actual)
                        target_next = indice_pista_actual + 1 if (reproduciendo_meditacion or indice_pista_actual in pistas_completadas) else indice_pista_actual
                        if target_next < len(cola_reproduccion):
                            await reproducir_meditacion(target_next)
                        else:
                            avisar_con_bot("ℹ️ No hay más audios en la cola.", es_efimero=True)
                    elif cq_data == "panel_limpiarcola":
                        if len(cola_reproduccion) > (indice_pista_actual + 1):
                            cola_reproduccion[:] = cola_reproduccion[:indice_pista_actual + 1]
                            guardar_cola_hoy(cola_reproduccion)
                            avisar_con_bot("🗑️ **Cola de reproducción vaciada por un administrador.**", es_efimero=True)
                            await actualizar_panel_progreso(forzar=True)
                        else:
                            avisar_con_bot("ℹ️ No hay audios en espera en la cola.", es_efimero=True)
                    elif cq_data == "panel_vercola":
                        await sincronizar_cola_con_render_y_grupo(client, entidad, cola_reproduccion)
                        if not cola_reproduccion and ruta_meditacion:
                            cola_reproduccion.append({
                                "ruta": ruta_meditacion,
                                "info": info_catalogo_hoy,
                                "titulo": (info_catalogo_hoy or {}).get("titulo", "Meditación")
                            })
                        txt_cola = formatear_cola_audios(cola_reproduccion, indice_pista_actual, reproduciendo_meditacion, pistas_completadas)
                        avisar_con_bot(txt_cola, es_efimero=True)
                    elif cq_data == "panel_nextturno":
                        if not cola_turnos:
                            avisar_con_bot("ℹ️ No hay participantes en espera en la lista de turnos.", es_efimero=True)
                        else:
                            siguiente_u = cola_turnos.pop(0)
                            s_uid = siguiente_u["id"]
                            s_nom = siguiente_u["nombre"]
                            oradores_activos.add(s_uid)
                            segundos_inactividad_mic[s_uid] = 0
                            avisados_auto_mute.discard(s_uid)
                            await actualizar_mensaje_turnos(forzar_al_fondo=True)
                            avisar_con_bot(f"🎙️ **Turno de palabra:** ¡Adelante **{s_nom}**! Tu micrófono está listo.", es_efimero=True)
                            if not reproduciendo_meditacion:
                                lanzar_tarea(anunciar_turno_por_voz(s_nom))
                    elif cq_data == "panel_limpiarturnos":
                        cola_turnos.clear()
                        await actualizar_mensaje_turnos(forzar_al_fondo=True)
                        avisar_con_bot("🧹 **Lista de turnos vaciada por un administrador.**", es_efimero=True)
                    elif cq_data in ("panel_desmutear", "panel_abrir", "panel_liberarmicros"):
                        reproduciendo_meditacion = False
                        oracion_activa_hoy = False
                        segundos_inactividad_mic.clear()
                        avisados_auto_mute.clear()
                        if tgcalls:
                            try:
                                await tgcalls.leave_call(destino)
                            except Exception:
                                pass
                        await reanudar_grabacion_automatica("panel_stop")
                        for aid in list(admin_ids):
                            if aid != me.id:
                                try:
                                    admin_peer = await client.get_input_entity(aid)
                                    await client(EditGroupCallParticipantRequest(call=input_call, participant=admin_peer, muted=False))
                                except Exception:
                                    pass
                        await desbloquear_todos_los_participantes()
                        await reanudar_grabacion_automatica("panel_abrir")
                        try:
                            await client(ToggleGroupCallSettingsRequest(call=input_call, join_muted=False))
                        except Exception:
                            pass
                        avisar_con_bot("🔓 **Micrófonos abiertos:** El candado de silencio ha sido retirado para toda la sala por un administrador.", es_efimero=False)
                except asyncio.CancelledError:
                    break
                except Exception as e_cb_loop:
                    await asyncio.sleep(1)

        tarea_callbacks_bot = asyncio.create_task(_bucle_callbacks_bot())

        ultimo_error_reproduccion = ""

        async def reproducir_meditacion(pista_idx: int = 0):
            with open("repro_debug.txt", "a", encoding="utf-8") as f: f.write(f"\\n--- Iniciando reproducir_meditacion {pista_idx} ---\\n")
            nonlocal reproduciendo_meditacion, meditacion_activa_hoy, indice_pista_actual, ruta_meditacion, info_catalogo_hoy, ultimo_error_reproduccion, token_reproduccion, tarea_panel_progreso, msg_panel_meditacion_id, ultimo_texto_panel, ruta_caratula_actual, ruta_caratula_base, ruta_activa_audio
            ultimo_error_reproduccion = ""
            cancelar_espera_post_meditacion()
            if not tgcalls:
                ultimo_error_reproduccion = "Servicio PyTgCalls no disponible"
                return False

            if not cola_reproduccion and ruta_meditacion and os.path.exists(ruta_meditacion):
                cola_reproduccion.append({
                    "ruta": ruta_meditacion,
                    "info": info_catalogo_hoy,
                    "titulo": (info_catalogo_hoy or {}).get("titulo", "Meditación")
                })

            if not cola_reproduccion:
                ultimo_error_reproduccion = "Cola de reproducción vacía"
                return False

            if pista_idx >= len(cola_reproduccion):
                ultimo_error_reproduccion = f"Índice de pista fuera de rango ({pista_idx} >= {len(cola_reproduccion)})"
                return False

            indice_pista_actual = pista_idx
            pista_actual = cola_reproduccion[indice_pista_actual]
            ruta_pista = pista_actual.get("ruta")
            if not ruta_pista or not os.path.exists(ruta_pista):
                ultimo_error_reproduccion = f"Archivo de audio no encontrado: {ruta_pista}"
                return False

            ruta_meditacion = ruta_pista
            info_catalogo_hoy = pista_actual.get("info")

            # Activar estado de reproducción y token desde el inicio para que /saltaraudio y /detener respondan al instante
            token_reproduccion += 1
            mi_token_repro = token_reproduccion
            reproduciendo_meditacion = True
            meditacion_activa_hoy = True
            eq_estado["cambiando"] = True
            ruta_caratula_actual = ""
            ruta_caratula_base = ""
            pausar_grabacion_por_reproduccion(f"inicio_pista_{pista_idx + 1}")

            if tarea_panel_progreso and not tarea_panel_progreso.done():
                tarea_panel_progreso.cancel()
            if msg_panel_meditacion_id:
                try:
                    await editar_mensaje_bot(msg_panel_meditacion_id, "⏭️ **Cambiando de pista...**", reply_markup={"inline_keyboard": []})
                except Exception:
                    pass
                msg_panel_meditacion_id = None

            try:
                # Iniciar preparación de carátula en paralelo para que esté lista al terminar el anuncio de Toby
                tarea_caratula_pista = None
                if pista_idx > 0 or not (recursos_meditacion_preparados.get("video") and os.path.exists(recursos_meditacion_preparados["video"])):
                    inf_pista_pre = pista_actual.get("info") or {}
                    num_med_pre = inf_pista_pre.get("numero", "")
                    tit_med_pre = inf_pista_pre.get("titulo") or pista_actual.get("titulo", "Meditación Diaria")
                    m_med_pre = inf_pista_pre.get("maestro") or ("JESUS MARIO CARRILLO DURAN" if inf_pista_pre.get("es_mario") else "Alaniso")
                    tipo_med_pre = inf_pista_pre.get("tipo") or ("MENSAJE" if "MENSAJE" in str(tit_med_pre).upper() else "MEDITACION")
                    dur_est_pre = obtener_duracion_segundos(ruta_pista)
                    if dur_est_pre <= 0:
                        dur_est_pre = 1800.0
                    else:
                        dur_est_pre += DURACION_GONG_SEG + 12.0
                    vid_med_pre = inf_pista_pre.get("video_id") or ""
                    tarea_caratula_pista = asyncio.create_task(
                        asyncio.to_thread(
                            generar_caratula_meditacion,
                            num_med_pre,
                            tit_med_pre,
                            m_med_pre,
                            dur_est_pre,
                            None,
                            tipo_med_pre,
                            vid_med_pre,
                            pista_idx,
                            ruta_pista,
                        )
                    )

                # 1. Anuncio de voz por Toby antes de la meditación/mensaje
                try:
                    num = (info_catalogo_hoy or {}).get("numero", "")
                    tit = (info_catalogo_hoy or {}).get("titulo", "Meditación diaria")
                    maestro = (info_catalogo_hoy or {}).get("maestro", "Alaniso")
                    tipo_item = str((info_catalogo_hoy or {}).get("tipo", "MEDITACION")).strip().upper()
                    if not tipo_item or tipo_item == "MEDITACION":
                        if "MENSAJE" in str(tit).upper():
                            tipo_item = "MENSAJE"
                    es_msg = "MENSAJE" in tipo_item
                    lbl_anuncio = "el mensaje" if es_msg else "la meditación diaria"
                    if num:
                        txt_med = f"A continuación daremos inicio a {lbl_anuncio}, Hoy número {num}: {tit}, del maestro {maestro}."
                    else:
                        txt_med = f"A continuación daremos inicio a {lbl_anuncio}: {tit}, del maestro {maestro}."
                    print(f"🎙️ Emitiendo anuncio de {lbl_anuncio} #{num or 'diario'} con voz de Toby...")
                    await emitir_anuncio_tts(txt_med)
                    await asyncio.sleep(0.5)
                except Exception as e_tts_med:
                    print("Nota emitiendo anuncio TTS:", e_tts_med)

                if token_reproduccion != mi_token_repro or not reproduciendo_meditacion:
                    return False

                # 2. Si hay preparación de recursos en segundo plano para esta pista, esperarla (máximo 60s)
                if pista_idx == 0 and tarea_preparacion_recursos and not tarea_preparacion_recursos.done():
                    print("⏳ Esperando que finalice la preparación de recursos (audio HD y video carátula MP4)...")
                    try:
                        await asyncio.wait_for(asyncio.shield(tarea_preparacion_recursos), timeout=60.0)
                    except Exception as e_esp:
                        print("Nota esperando tarea de recursos:", e_esp)

                if token_reproduccion != mi_token_repro or not reproduciendo_meditacion:
                    return False

                # 3. Obtener audio con gongs (del cache preparado o generándolo)
                if pista_idx == 0 and recursos_meditacion_preparados.get("audio") and os.path.exists(recursos_meditacion_preparados["audio"]):
                    ruta_a_reproducir = recursos_meditacion_preparados["audio"]
                else:
                    ruta_base_audio = await preparar_audio_eq(ruta_pista)
                    ruta_a_reproducir = await asyncio.to_thread(agregar_gongs_al_audio, ruta_base_audio)
                    ruta_a_reproducir = os.path.abspath(ruta_a_reproducir)
                ruta_activa_audio = ruta_a_reproducir

                if token_reproduccion != mi_token_repro or not reproduciendo_meditacion:
                    return False

                # 4. Obtener video carátula MP4 dinámico
                if pista_idx == 0 and recursos_meditacion_preparados.get("video") and os.path.exists(recursos_meditacion_preparados["video"]):
                    ruta_caratula_actual = recursos_meditacion_preparados["video"]
                elif tarea_caratula_pista:
                    try:
                        print(f"⏳ Obteniendo carátula generada en paralelo para Pista #{pista_idx + 1}...")
                        ruta_caratula_actual = await asyncio.wait_for(tarea_caratula_pista, timeout=30.0)
                        print(f"🎬 Carátula lista para Pista #{pista_idx + 1}: {ruta_caratula_actual}")
                    except Exception as e_car:
                        print(f"Nota obteniendo carátula en paralelo para Pista #{pista_idx + 1}:", e_car)
                        ruta_caratula_actual = ""
                        ruta_caratula_base = ""
                else:
                    try:
                        inf_pista = pista_actual.get("info") or info_catalogo_hoy or {}
                        num_med = inf_pista.get("numero", "")
                        tit_med = inf_pista.get("titulo") or pista_actual.get("titulo", "Meditación Diaria")
                        m_med = inf_pista.get("maestro") or ("JESUS MARIO CARRILLO DURAN" if inf_pista.get("es_mario") else "Alaniso")
                        tipo_med = inf_pista.get("tipo") or ("MENSAJE" if "MENSAJE" in str(tit_med).upper() else "MEDITACION")
                        dur_pista_orig = obtener_duracion_segundos(ruta_pista)
                        dur_exacta = obtener_duracion_segundos(ruta_a_reproducir)
                        if dur_exacta < (dur_pista_orig - 5.0):
                            dur_exacta = dur_pista_orig
                        if dur_exacta <= 0:
                            dur_exacta = 1800.0
                        vid_med = inf_pista.get("video_id") or ""
                        ruta_caratula_actual = await asyncio.to_thread(
                            generar_caratula_meditacion,
                            num_med,
                            tit_med,
                            m_med,
                            dur_exacta,
                            None,
                            tipo_med,
                            vid_med,
                            pista_idx,
                            ruta_a_reproducir,
                        )
                    except Exception as e_car:
                        print(f"Nota generando carátula para Pista #{pista_idx + 1}:", e_car)
                        ruta_caratula_actual = ""
                        ruta_caratula_base = ""

                if ruta_caratula_actual and os.path.exists(ruta_caratula_actual) and "caratula_seek_" not in os.path.basename(ruta_caratula_actual):
                    ruta_caratula_base = ruta_caratula_actual

                if token_reproduccion != mi_token_repro or not reproduciendo_meditacion:
                    return False

                # 4. Asegurar que la sala permita la transmisión sin silenciamiento global
                try:
                    await client(ToggleGroupCallSettingsRequest(call=input_call, join_muted=False))
                except Exception:
                    pass

                # 5. Inyectar input_call en la caché de PyTgCalls ANTES de cualquier operación
                try:
                    resolved_id = await tgcalls.resolve_chat_id(destino)
                    if hasattr(tgcalls, "_app") and hasattr(tgcalls._app, "_bind_client") and hasattr(tgcalls._app._bind_client, "_cache"):
                        tgcalls._app._bind_client._cache.set_cache(resolved_id, input_call)
                        tgcalls._app._bind_client._cache.set_cache(destino, input_call)
                except Exception as e_c:
                    print("Nota registrando input_call:", e_c)

                # 7. Iniciar emisión con pantalla de video HD y audio de alta fidelidad (sin -re incompatible)
                try:
                    from pytgcalls.types import MediaStream, AudioQuality
                    from pytgcalls.types.raw import VideoParameters
                    if ruta_caratula_actual and os.path.exists(ruta_caratula_actual):
                        print(f"🎬 Transmitiendo Pista #{pista_idx + 1} con VIDEO: {ruta_caratula_actual}")
                        ff_params_play = "-loop 1" if ruta_caratula_actual.lower().endswith((".jpg", ".png", ".jpeg")) else None
                        stream_play = MediaStream(
                            ruta_caratula_actual,
                            audio_path=ruta_a_reproducir,
                            video_parameters=VideoParameters(width=1280, height=720, frame_rate=15),
                            audio_parameters=AudioQuality.STUDIO,
                            ffmpeg_parameters=ff_params_play,
                        )
                    else:
                        print(f"🎵 Transmitiendo Pista #{pista_idx + 1} en modo SOLO AUDIO (sin carátula)")
                        stream_play = MediaStream(
                            ruta_a_reproducir,
                            audio_parameters=AudioQuality.STUDIO,
                        )
                    
                    with open("repro_debug.txt", "a", encoding="utf-8") as f: f.write(f"Iniciando tgcalls.play pista {pista_idx+1} (video={ruta_caratula_actual})...\n")
                    await tgcalls.play(destino, stream_play)
                    with open("repro_debug.txt", "a", encoding="utf-8") as f: f.write("tgcalls.play con video completado exitosamente.\n")
                    print(f"✅ Emisión de pantalla de video y audio iniciada: Pista #{pista_idx + 1} -> {ruta_a_reproducir}")
                except Exception as e_ms:
                    with open("repro_debug.txt", "a", encoding="utf-8") as f: f.write(f"Excepcion en play video: {e_ms}, usando audio directo\n")
                    print("Nota reproduciendo video en pantalla, usando fallback de audio:", e_ms)
                    try:
                        from pytgcalls.types import MediaStream, AudioQuality
                        stream_fb = MediaStream(ruta_a_reproducir, audio_parameters=AudioQuality.STUDIO)
                        await tgcalls.play(destino, stream_fb)
                    except Exception:
                        await tgcalls.play(destino, ruta_a_reproducir)
                    with open("repro_debug.txt", "a", encoding="utf-8") as f: f.write("Fallback tgcalls.play completado.\n")

                await asyncio.sleep(0.5)
                if token_reproduccion == mi_token_repro:
                    eq_estado["cambiando"] = False

                # 8. Desmutear PyTgCalls a nivel WebRTC y maximizar volumen de emisión
                try:
                    await asyncio.wait_for(tgcalls.unmute(destino), timeout=3.0)
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(tgcalls.change_volume_call(destino, 200), timeout=2.0)
                except Exception:
                    pass

                # 9. Desmutear el micrófono del robot en Telegram utilizando InputPeerSelf
                try:
                    from telethon.tl.types import InputPeerSelf
                    await asyncio.wait_for(
                        client(EditGroupCallParticipantRequest(call=input_call, participant=InputPeerSelf(), muted=False)),
                        timeout=5.0
                    )
                    print("Micrófono del robot confirmado activo en Telegram (InputPeerSelf).")
                except Exception as e_me:
                    print("Nota desmuteando robot en Telegram:", e_me)

                # 7. Garantizar explícitamente que TODOS los administradores tengan el micrófono desbloqueado (NUNCA silenciados)
                for aid in admin_ids:
                    if aid != me.id:
                        try:
                            admin_peer = await client.get_input_entity(aid)
                            await client(EditGroupCallParticipantRequest(call=input_call, participant=admin_peer, muted=False))
                        except Exception:
                            pass
                print("Todos los administradores confirmados con permiso de voz libre y desbloqueado.")

                # 8. Meditación: Bloquear micrófonos exclusivamente a usuarios normales (los 7 administradores protegidos con voz libre)
                await bloquear_usuarios_normales_en_sala("meditación")

                iniciar_seguimiento_posicion(-DURACION_GONG_SEG)
                segundos_mic_abierto_med.clear()
                reproduciendo_meditacion = True
                meditacion_activa_hoy = True

                total_pistas = len(cola_reproduccion)
                info_act = pista_actual.get("info")
                tipo_act_repro = str((info_act or {}).get("tipo", "MEDITACION")).strip().upper()
                if not tipo_act_repro or tipo_act_repro == "MEDITACION":
                    if "MENSAJE" in str(pista_actual.get("titulo", "")).upper():
                        tipo_act_repro = "MENSAJE"
                es_msg_repro = "MENSAJE" in tipo_act_repro
                lbl_repro = "mensaje" if es_msg_repro else "meditación oficial"
                icono_repro = "📜" if es_msg_repro else "🧘"

                if total_pistas == 1:
                    if info_act:
                        avisar_con_bot(f"▶️ **Reproduciendo {lbl_repro}:**\n{formatear_info_audio(info_act)}\n{icono_repro} Por favor disfruten de su sesión en silencio.", es_efimero=False)
                    else:
                        avisar_con_bot(f"▶️ **Iniciando reproducción de {lbl_repro} en la sala de voz.**\n{icono_repro} Por favor disfruten de su sesión en silencio.", es_efimero=False)
                else:
                    txt_act = formatear_info_audio(info_act) if info_act else f"{icono_repro} **Pista #{indice_pista_actual + 1}:** {pista_actual.get('titulo', 'Audio')}"
                    avisar_con_bot(f"▶️ **Iniciando reproducción (Pista {indice_pista_actual + 1} de {total_pistas}):**\n\n{txt_act}\n\n📋 Total de pistas programadas: {total_pistas}\n{icono_repro} Por favor disfruten de su sesión en silencio.", es_efimero=False)
                # Determinar duración total de la pista
                dur_pista_orig = obtener_duracion_segundos(ruta_pista)
                dur_audio = obtener_duracion_segundos(ruta_a_reproducir)
                if dur_audio < (dur_pista_orig - 5.0):
                    dur_audio = dur_pista_orig
                if dur_audio <= 0:
                    dur_audio = 1800.0
                dur_pista_actual = dur_audio

                # Publicar el panel de control interactivo con barra de progreso en vivo (Opción B)
                try:
                    vol_pct = int(round((volumen_actual / 200.0) * 100)) if volumen_actual > 100 else volumen_actual
                    txt_panel = construir_texto_panel(0.0, dur_pista_actual, info_act, en_pausa=False, vol=vol_pct)
                    teclado_panel = construir_teclado_reproduccion(en_pausa=False)
                    ids_pnl = avisar_con_bot(txt_panel, reply_markup=teclado_panel, parse_mode="Markdown")
                    if ids_pnl:
                        msg_panel_meditacion_id = ids_pnl[0]
                        ultimo_texto_panel = txt_panel
                except Exception as e_pnl_init:
                    print("Nota publicando panel interactivo de meditación:", e_pnl_init)

                # Iniciar bucle de actualización en vivo del progreso
                if tarea_panel_progreso and not tarea_panel_progreso.done():
                    tarea_panel_progreso.cancel()
                tarea_panel_progreso = client.loop.create_task(_bucle_panel_progreso())

                # Armar el watchdog automático para la pista actual
                asyncio.create_task(_watchdog_fin_pista(pista_idx, dur_pista_actual, mi_token_repro))

                with open("repro_debug.txt", "a", encoding="utf-8") as f: f.write(f"reproducir_meditacion termino todo y retorna True.\\n")
                return True
            except asyncio.CancelledError:
                if token_reproduccion == mi_token_repro:
                    reproduciendo_meditacion = False
                    eq_estado["cambiando"] = False
                raise
            except Exception as e:
                if token_reproduccion == mi_token_repro:
                    reproduciendo_meditacion = False
                    eq_estado["cambiando"] = False
                with open("repro_debug.txt", "a", encoding="utf-8") as f: f.write(f"Excepcion general reproduciendo: {e}\\n")
                print("Error reproduciendo meditación:", e)
                ultimo_error_reproduccion = str(e)
                await reanudar_grabacion_automatica("error_reproduccion")
                return False

        _bg_tasks = set()

        def lanzar_tarea(coro):
            task = asyncio.create_task(coro)
            _bg_tasks.add(task)
            task.add_done_callback(_bg_tasks.discard)
            return task

        async def auto_desbloquear_microfono(uid_target: int, segundos: int = DURACION_BLOQUEO_MUTE_SEGUNDOS):
            """Espera los segundos configurados (5s) y retira el bloqueo de administrador de Telegram."""
            await asyncio.sleep(segundos)
            if reproduciendo_meditacion and not es_participante_admin(uid_target):
                return
            if (oracion_activa_hoy or (aviso_oracion_enviado and not aviso_espera_enviado)) and not es_participante_admin(uid_target):
                return
            try:
                input_peer = await client.get_input_entity(uid_target)
                await client(EditGroupCallParticipantRequest(call=input_call, participant=input_peer, muted=False))
                print(f"🔓 Micrófono desbloqueado automáticamente para usuario {uid_target} tras {segundos}s.")
            except Exception as e:
                print(f"Nota auto-desbloqueando {uid_target}:", e)

        async def bloquear_usuarios_normales_en_sala(motivo: str = "meditación"):
            """Mantiene los micrófonos libres (sin bloquear usuarios en rojo ni activar join_muted=True).
            Solo garantiza join_muted=False y permisos libres para administradores."""
            try:
                try:
                    await client(ToggleGroupCallSettingsRequest(call=input_call, join_muted=False))
                except Exception as e_jm:
                    print("Nota manteniendo join_muted=False:", e_jm)

                for aid in admin_ids:
                    if aid != me.id:
                        try:
                            admin_peer = await client.get_input_entity(aid)
                            await client(EditGroupCallParticipantRequest(call=input_call, participant=admin_peer, muted=False))
                        except Exception:
                            pass
                print(f"🔓 {motivo.capitalize()}: micrófonos mantenidos libres sin bloqueo en rojo (join_muted=False).")
            except Exception as e_block:
                print(f"Nota verificando sala libre ({motivo}):", e_block)

        async def _resolver_peer_participante(p, users_dict: dict, chats_dict: dict):
            """Resuelve el InputPeer usando los diccionarios de GetGroupParticipantsRequest antes de consultar caché/API."""
            p_uid = getattr(p.peer, "user_id", None) or getattr(p.peer, "channel_id", None) or getattr(p.peer, "chat_id", None)
            if p_uid:
                ent = users_dict.get(p_uid) or users_cache.get(p_uid) or chats_dict.get(p_uid) or chats_cache.get(p_uid)
                if ent is not None:
                    try:
                        return get_input_peer(ent)
                    except Exception:
                        pass
            return await client.get_input_entity(p.peer)

        async def _desbloquear_si_en_rojo(
            p,
            p_uid: int,
            users_dict: dict = None,
            chats_dict: dict = None,
            cooldown_seg: float = 0.0,
        ) -> bool:
            """Desbloquea a un participante si tiene el micrófono bloqueado en rojo (muted=True y can_self_unmute=False)."""
            if not p_uid or p_uid == me.id or getattr(p, "left", False):
                return False
            if not (getattr(p, "muted", False) and not getattr(p, "can_self_unmute", False)):
                return False
            ahora_m = time.monotonic()
            if ahora_m < mutes_manuales_hasta.get(p_uid, 0.0):
                return False
            if cooldown_seg > 0.0 and (ahora_m - ultimo_intento_desbloqueo.get(p_uid, 0.0)) < cooldown_seg:
                return False
            ultimo_intento_desbloqueo[p_uid] = ahora_m
            try:
                input_peer = await _resolver_peer_participante(p, users_dict or {}, chats_dict or {})
                try:
                    await client(EditGroupCallParticipantRequest(call=input_call, participant=input_peer, muted=False))
                except FloodWaitError as e_fw:
                    espera = min(float(getattr(e_fw, "seconds", 2)) + 0.5, 10.0)
                    print(f"⏳ FloodWait desbloqueando participante {p_uid} ({espera:.1f}s)...")
                    await asyncio.sleep(espera)
                    await client(EditGroupCallParticipantRequest(call=input_call, participant=input_peer, muted=False))
                return True
            except Exception as e_unm:
                print(f"Nota desbloqueando participante {p_uid}:", e_unm)
                return False

        async def desbloquear_todos_los_participantes():
            """Retira el candado de silencio (rojo) a los participantes bloqueados en la sala."""
            try:
                ultimo_intento_desbloqueo.clear()
                try:
                    await client(ToggleGroupCallSettingsRequest(call=input_call, join_muted=False))
                except Exception as e_jm:
                    print("Nota configurando join_muted=False al desbloquear:", e_jm)

                parts_completos, users_dict, chats_dict = await obtener_todos_participantes_llamada(client, input_call)
                users_cache.update(users_dict)
                chats_cache.update(chats_dict)

                desbloqueados = 0
                for p in parts_completos:
                    p_uid = getattr(p.peer, "user_id", None) or getattr(p.peer, "channel_id", None) or getattr(p.peer, "chat_id", None)
                    if await _desbloquear_si_en_rojo(p, p_uid, users_dict, chats_dict):
                        desbloqueados += 1
                        await asyncio.sleep(0.05)
                print(f"🔓 Desbloqueo completado: {desbloqueados} participantes liberados en la sala de voz.")
            except Exception as e:
                print("Nota desbloqueando todos los participantes:", e)

        def dividir_texto_tts(texto_a_dividir: str, max_chars: int = 85) -> list[str]:
            """Divide un texto en fragmentos naturales por puntuación y palabras,
            respetando el límite estricto de Google Translate TTS (máx 100 caracteres)."""
            texto_limpio = " ".join(texto_a_dividir.split()).strip()
            if not texto_limpio:
                return []
            if len(texto_limpio) <= max_chars:
                return [texto_limpio]
            partes = re.split(r"([.,;:!?\n])", texto_limpio)
            frases = []
            acumulado = ""
            i = 0
            while i < len(partes):
                frag = partes[i]
                punc = partes[i + 1] if i + 1 < len(partes) else ""
                trozo = (frag + punc).strip()
                i += 2
                if not trozo:
                    continue
                if len(acumulado) + len(trozo) + 1 <= max_chars:
                    acumulado = f"{acumulado} {trozo}".strip()
                else:
                    if acumulado:
                        frases.append(acumulado)
                    if len(trozo) > max_chars:
                        sub = ""
                        for pal in trozo.split():
                            if len(sub) + len(pal) + 1 <= max_chars:
                                sub = f"{sub} {pal}".strip()
                            else:
                                if sub:
                                    frases.append(sub)
                                sub = pal
                        acumulado = sub
                    else:
                        acumulado = trozo
            if acumulado:
                frases.append(acumulado)
            return frases

        async def generar_audio_tts(texto: str, ruta_salida: str) -> bool:
            """Genera locución TTS de manera robusta e infalible (Google TTS por fragmentos + edge-tts)."""
            if not texto or not ruta_salida:
                return False

            dir_salida = os.path.dirname(os.path.abspath(ruta_salida))
            if dir_salida:
                os.makedirs(dir_salida, exist_ok=True)

            # 1. Intentar edge-tts con timeout corto (si Microsoft no bloquea con 403)
            try:
                import edge_tts
                voz_toby = os.getenv("VOZ_TOBY", "es-PE-CamilaNeural")
                pitch_toby = os.getenv("VOZ_TOBY_PITCH", "-3Hz")
                rate_toby = os.getenv("VOZ_TOBY_RATE", "-20%")
                com = edge_tts.Communicate(texto, voz_toby, pitch=pitch_toby, rate=rate_toby)
                await asyncio.wait_for(com.save(ruta_salida), timeout=4.0)
                if os.path.exists(ruta_salida) and os.path.getsize(ruta_salida) > 1000:
                    print(f"✅ Locución TTS ({voz_toby}) generada con edge-tts ({os.path.getsize(ruta_salida)} bytes).")
                    return True
            except Exception as e_edge:
                pass

            # 2. Motor infalible: Google Translate TTS con fragmentación inteligente (<85 chars)
            def _descargar_gtts_chunks() -> bool:
                try:
                    import urllib.request
                    import urllib.parse
                    frases = dividir_texto_tts(texto, max_chars=85)
                    if not frases:
                        return False
                    audio_total = bytearray()
                    for f in frases:
                        q = urllib.parse.quote(f)
                        url = f"https://translate.google.com/translate_tts?ie=UTF-8&q={q}&tl=es&client=tw-ob"
                        req = urllib.request.Request(
                            url,
                            headers={
                                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                            }
                        )
                        datos_chunk = None
                        for intento in range(2):
                            try:
                                with urllib.request.urlopen(req, timeout=8) as r:
                                    if r.status == 200:
                                        datos_chunk = r.read()
                                        break
                            except Exception:
                                time.sleep(0.3)
                        if not datos_chunk:
                            print(f"⚠️ No se pudo descargar fragmento TTS: «{f}»")
                            return False
                        audio_total.extend(datos_chunk)

                    if len(audio_total) > 1000:
                        with open(ruta_salida, "wb") as f_out:
                            f_out.write(audio_total)

                        # Modular suave y naturalmente sin distorsión de tono artificial
                        fbin = shutil.which("ffmpeg") or "ffmpeg"
                        ruta_temp = ruta_salida + ".raw_tts.mp3"
                        try:
                            os.replace(ruta_salida, ruta_temp)
                            cmd_robot = [
                                fbin, "-y",
                                "-i", ruta_temp,
                                "-af", "volume=1.1,atempo=0.95",
                                "-b:a", "128k",
                                ruta_salida
                            ]
                            res_r = subprocess.run(cmd_robot, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
                            if res_r.returncode == 0 and os.path.exists(ruta_salida) and os.path.getsize(ruta_salida) > 1000:
                                print(f"🎙️ Locución modulada suavemente ({os.path.getsize(ruta_salida)} bytes).")
                            else:
                                if os.path.exists(ruta_temp) and not os.path.exists(ruta_salida):
                                    os.replace(ruta_temp, ruta_salida)
                        except Exception as e_mod:
                            print("Nota modulando voz suave:", e_mod)
                            if os.path.exists(ruta_temp) and not os.path.exists(ruta_salida):
                                os.replace(ruta_temp, ruta_salida)
                        finally:
                            if os.path.exists(ruta_temp):
                                try:
                                    os.remove(ruta_temp)
                                except Exception:
                                    pass

                        print(f"✅ Locución TTS generada exitosamente con Google TTS ({len(frases)} fragmentos, {len(audio_total)} bytes).")
                        return True
                except Exception as e_gtts:
                    print(f"Error generando Google TTS: {e_gtts}")
                return False

            ok_gtts = await asyncio.to_thread(_descargar_gtts_chunks)
            if ok_gtts and os.path.exists(ruta_salida) and os.path.getsize(ruta_salida) > 1000:
                return True

            return False

        async def anunciar_turno_por_voz(nombre_destinatario: str):
            """Emite la voz de Toby en vivo en la sala anunciando el turno del siguiente orador."""
            if not tgcalls or reproduciendo_meditacion:
                return
            nom_limpio = str(nombre_destinatario or "").split()[0][:20] or "Compañero"
            texto_tts = f"¡Turno de palabra para {nom_limpio}, adelante te escuchamos!"
            ruta_tts = os.path.join(tempfile.gettempdir(), f"toby_turno_{int(time.time()*1000)}.mp3")
            ruta_pcm = ruta_tts.rsplit(".", 1)[0] + ".raw"
            try:
                from telethon.tl.types import InputPeerSelf

                # 1. Generar audio TTS
                ok_tts = await generar_audio_tts(texto_tts, ruta_tts)
                if not ok_tts or not os.path.exists(ruta_tts) or os.path.getsize(ruta_tts) < 1000:
                    print(f"⚠️ TTS turno: audio no generado para {nom_limpio}")
                    return

                # 2. Refrescar input_call en caché de PyTgCalls
                try:
                    resolved_id = await tgcalls.resolve_chat_id(destino)
                    if hasattr(tgcalls, "_app") and hasattr(tgcalls._app, "_bind_client") and hasattr(tgcalls._app._bind_client, "_cache"):
                        tgcalls._app._bind_client._cache.set_cache(resolved_id, input_call)
                        tgcalls._app._bind_client._cache.set_cache(destino, input_call)
                except Exception:
                    pass

                # 3. Convertir a PCM nativo para latencia mínima
                pcm_generado = await asyncio.to_thread(convertir_audio_a_pcm, ruta_tts)
                if pcm_generado and os.path.exists(pcm_generado):
                    from pytgcalls.types.raw import Stream, AudioStream, AudioParameters
                    from ntgcalls import MediaSource
                    stream_play = Stream(
                        microphone=AudioStream(
                            media_source=MediaSource.FILE,
                            path=os.path.abspath(pcm_generado),
                            parameters=AudioParameters(48000, 2)
                        )
                    )
                else:
                    from pytgcalls.types import MediaStream, AudioQuality
                    stream_play = MediaStream(ruta_tts, audio_parameters=AudioQuality.STUDIO)

                # 4. Desmutear robot en Telegram (servidor)
                try:
                    await client(EditGroupCallParticipantRequest(call=input_call, participant=InputPeerSelf(), muted=False))
                except Exception:
                    pass

                # 5. Emitir en la sala usando hot-swap de stream
                await tgcalls.play(destino, stream_play)
                try:
                    await tgcalls.unmute(destino)
                    await tgcalls.resume(destino)
                    await tgcalls.change_volume_call(destino, 200)
                except Exception:
                    pass

                print(f"🤖🎙️ Toby anunció por voz en la sala: Turno para {nom_limpio}")

                duracion_tts = obtener_duracion_segundos(ruta_tts)
                if duracion_tts > 0:
                    await asyncio.sleep(duracion_tts + 0.3)

            except Exception as e_voz:
                print(f"❌ Error emitiendo voz de Toby para turno: {e_voz}")
            finally:
                for r in (ruta_tts, ruta_pcm):
                    try:
                        if os.path.exists(r):
                            os.remove(r)
                    except Exception:
                        pass

        async def reproducir_audio_efimero(ruta_audio: str):
            """Reproduce un audio corto en la sala de voz sin desconectar la llamada."""
            if not tgcalls or not os.path.exists(ruta_audio):
                print(f"⚠️ Audio efímero no encontrado o tgcalls inactivo: {ruta_audio}")
                return
            try:
                from telethon.tl.types import InputPeerSelf

                try:
                    resolved_id = await tgcalls.resolve_chat_id(destino)
                    if hasattr(tgcalls, "_app") and hasattr(tgcalls._app, "_bind_client") and hasattr(tgcalls._app._bind_client, "_cache"):
                        tgcalls._app._bind_client._cache.set_cache(resolved_id, input_call)
                        tgcalls._app._bind_client._cache.set_cache(destino, input_call)
                except Exception:
                    pass

                ruta_pcm = await asyncio.to_thread(convertir_audio_a_pcm, ruta_audio)
                if ruta_pcm and os.path.exists(ruta_pcm):
                    from pytgcalls.types.raw import Stream, AudioStream, AudioParameters
                    from ntgcalls import MediaSource
                    stream_play = Stream(
                        microphone=AudioStream(
                            media_source=MediaSource.FILE,
                            path=os.path.abspath(ruta_pcm),
                            parameters=AudioParameters(48000, 2)
                        )
                    )
                else:
                    from pytgcalls.types import MediaStream, AudioQuality
                    stream_play = MediaStream(ruta_audio, audio_parameters=AudioQuality.STUDIO)

                try:
                    await client(EditGroupCallParticipantRequest(call=input_call, participant=InputPeerSelf(), muted=False))
                except Exception:
                    pass

                await tgcalls.play(destino, stream_play)
                try:
                    await tgcalls.unmute(destino)
                    await tgcalls.resume(destino)
                    await tgcalls.change_volume_call(destino, 200)
                except Exception:
                    pass

                dur = obtener_duracion_segundos(ruta_audio)
                if dur > 0:
                    await asyncio.sleep(dur + 0.3)
                print(f"🔔 Audio efímero reproducido con éxito: {os.path.basename(ruta_audio)}")
                if not grabacion_cancelada and not grabacion_pausada and not reproduciendo_meditacion and not oracion_activa_hoy:
                    await reanudar_grabacion_automatica("post_audio_efimero")
            except Exception as e_ef:
                print(f"Nota reproduciendo audio efímero ({os.path.basename(ruta_audio)}):", e_ef)

        async def emitir_anuncio_tts(texto: str):
            """Genera locución con la voz de Toby y la emite en vivo en la sala de voz."""
            if not tgcalls or not texto:
                return
            ruta_tts = os.path.join(tempfile.gettempdir(), f"toby_anuncio_{int(time.time()*1000)}.mp3")
            ruta_pcm = ruta_tts.rsplit(".", 1)[0] + ".raw"
            try:
                ok_gen = await generar_audio_tts(texto, ruta_tts)
                if ok_gen and os.path.exists(ruta_tts) and os.path.getsize(ruta_tts) > 1000:
                    print(f"🗣️🎙️ Toby emitiendo locución TTS en la sala: «{texto}»")
                    await reproducir_audio_efimero(ruta_tts)
                else:
                    print(f"⚠️ TTS anuncio: no se pudo generar el audio para «{texto}»")
            except Exception as e_tts:
                print(f"❌ Error emitiendo anuncio TTS de Toby: {e_tts}")
            finally:
                for r in (ruta_tts, ruta_pcm):
                    try:
                        if os.path.exists(r):
                            os.remove(r)
                    except Exception:
                        pass

        async def _emitir_anuncio_cierre_tts(idx_pista: int):
            """Emite el anuncio TTS de cierre indicando que ya pueden compartir lo entendido."""
            try:
                inf_fin = (
                    cola_reproduccion[idx_pista].get("info")
                    if (cola_reproduccion and 0 <= idx_pista < len(cola_reproduccion))
                    else (info_catalogo_hoy or {})
                ) or {}
                num_fin = inf_fin.get("numero", "")
                tit_fin = inf_fin.get("titulo", "")
                tipo_fin = str(inf_fin.get("tipo", "MEDITACION")).strip().upper()
                if (not tipo_fin or tipo_fin == "MEDITACION") and "MENSAJE" in str(tit_fin).upper():
                    tipo_fin = "MENSAJE"
                es_msg_fin = "MENSAJE" in tipo_fin
                maestro_fin = inf_fin.get("maestro") or "Alaniso"
                if es_msg_fin:
                    ref_voz = f"del mensaje {num_fin}" if num_fin else "del mensaje"
                else:
                    ref_voz = f"de la meditación {num_fin}" if num_fin else "de la meditación"
                await emitir_anuncio_tts(f"Ya pueden iniciar a compartir lo que entendieron {ref_voz} del maestro {maestro_fin}. GRACIAS.")
            except Exception as e_tts_fin:
                print("Nota emitiendo anuncio TTS de cierre:", e_tts_fin)

        # Configurar evento de fin de audio en PyTgCalls
        if tgcalls:
            try:
                from pytgcalls.types import StreamEnded
                @tgcalls.on_update()
                async def manejar_fin_stream(client_call, update):
                    if isinstance(update, StreamEnded):
                        if _es_stream_ended_video(update):
                            return
                        nonlocal reproduciendo_meditacion, indice_pista_actual, tarea_panel_progreso, msg_panel_meditacion_id, tarea_espera_post_meditacion
                        async with lock_fin_pista:
                            if not (reproduciendo_meditacion and not eq_estado["cambiando"]):
                                return
                            p_fin = indice_pista_actual
                            if p_fin in pistas_completadas:
                                return
                            pistas_completadas.add(p_fin)
                            eq_estado["cambiando"] = True
                            # Sincronizar con Render y el grupo antes de decidir si hay siguiente pista
                            try:
                                await sincronizar_cola_con_render_y_grupo(client, entidad, cola_reproduccion)
                            except Exception as e_sync_st:
                                print("Nota sincronizando cola en fin de stream:", e_sync_st)

                            # Verificar si aún quedan más audios en la cola
                            if p_fin + 1 < len(cola_reproduccion):
                                sig_idx = p_fin + 1
                                indice_pista_actual = sig_idx
                                siguiente_item = cola_reproduccion[sig_idx]
                                total_p = len(cola_reproduccion)
                                inf_sig = siguiente_item.get("info")
                                tit_sig_raw = siguiente_item.get('titulo', 'Audio')
                                ico_sig = "📜" if (inf_sig and "MENSAJE" in str(inf_sig.get("tipo", "")).upper()) or ("MENSAJE" in str(tit_sig_raw).upper()) else "🧘"
                                txt_sig = formatear_info_audio(inf_sig) if inf_sig else f"{ico_sig} **Audio #{sig_idx + 1}:** {tit_sig_raw}"
                                espera_min = int((inf_sig or {}).get("espera_post_meditacion_min", 30 if p_fin == 0 else 0))
                                if espera_min > 0:
                                    reproduciendo_meditacion = False
                                    eq_estado["cambiando"] = False
                                    try:
                                        await cerrar_pantalla_emision_video()
                                    except Exception as e_cpv:
                                        print("Nota cerrando video post-pista:", e_cpv)
                                    if tarea_panel_progreso and not tarea_panel_progreso.done():
                                        tarea_panel_progreso.cancel()
                                    if msg_panel_meditacion_id:
                                        try:
                                            await editar_mensaje_bot(
                                                msg_panel_meditacion_id,
                                                f"⏹️ **PISTA #{p_fin + 1} FINALIZADA**\n🔓 Micrófonos desbloqueados.\n⏭️ Siguiente en cola ({espera_min} min): «{tit_sig_raw}»",
                                                reply_markup={
                                                    "inline_keyboard": [
                                                        [{"text": f"▶️ REPRODUCIR AHORA PISTA #{sig_idx + 1}", "callback_data": "panel_play_pause"}]
                                                    ]
                                                }
                                            )
                                        except Exception:
                                            pass
                                        msg_panel_meditacion_id = None
                                    await desbloquear_todos_los_participantes()
                                    await _emitir_anuncio_cierre_tts(p_fin)
                                    await reanudar_grabacion_automatica("stream_ended_espera_entre_pistas")
                                    avisar_con_bot(
                                        f"🧘 **Primera reproducción finalizada.** Los micrófonos han sido restablecidos.\n\n"
                                        f"⏳ **En {espera_min} minutos se reproducirá automáticamente el siguiente audio encolado (o usa `/reproducir` / `/saltaraudio` para iniciarlo ya):**\n{txt_sig}",
                                        es_efimero=False
                                    )
                                    cancelar_espera_post_meditacion()
                                    async def _esperar_y_reproducir_sig(idx_target, mins):
                                        nonlocal tarea_espera_post_meditacion
                                        try:
                                            await asyncio.sleep(mins * 60)
                                            tarea_espera_post_meditacion = None
                                            if not reproduciendo_meditacion and idx_target not in pistas_completadas:
                                                print(f"⏰ Espera de {mins} min concluida: iniciando automáticamente Pista #{idx_target + 1}...")
                                                await reproducir_meditacion(idx_target)
                                        except asyncio.CancelledError:
                                            print(f"⏹️ Espera post-meditación de {mins} min cancelada por comando manual.")
                                    tarea_espera_post_meditacion = asyncio.create_task(_esperar_y_reproducir_sig(sig_idx, espera_min))
                                else:
                                    avisar_con_bot(
                                        f"🔔 **Pista {p_fin + 1} finalizada.**\n\n▶️ **Continuando con la pista {sig_idx + 1} de {total_p}:**\n{txt_sig}\n\n{ico_sig} Por favor continúen en silencio...",
                                        es_efimero=True
                                    )
                                    ok_sig = await reproducir_meditacion(sig_idx)
                                    if not ok_sig:
                                        print("Error reproduciendo siguiente pista, finalizando sesión de meditación.")
                                        reproduciendo_meditacion = False
                                        eq_estado["cambiando"] = False
                                        try:
                                            await cerrar_pantalla_emision_video()
                                        except Exception:
                                            pass
                                        if tarea_panel_progreso and not tarea_panel_progreso.done():
                                            tarea_panel_progreso.cancel()
                                        msg_panel_meditacion_id = None
                                        await desbloquear_todos_los_participantes()
                                        await reanudar_grabacion_automatica("stream_ended_error_siguiente")
                            else:
                                reproduciendo_meditacion = False
                                eq_estado["cambiando"] = False
                                try:
                                    await cerrar_pantalla_emision_video()
                                except Exception as e_cpv_fin:
                                    print("Nota cerrando video fin sesión:", e_cpv_fin)
                                if tarea_panel_progreso and not tarea_panel_progreso.done():
                                    tarea_panel_progreso.cancel()
                                if msg_panel_meditacion_id:
                                    try:
                                        await editar_mensaje_bot(
                                            msg_panel_meditacion_id,
                                            "⏹️ **REPRODUCCIÓN FINALIZADA**\n🔓 Micrófonos desbloqueados.",
                                            reply_markup={"inline_keyboard": []}
                                        )
                                    except Exception:
                                        pass
                                    msg_panel_meditacion_id = None
                                print("Reproducción de la sesión concluida automáticamente.")
                                await desbloquear_todos_los_participantes()
                                await _emitir_anuncio_cierre_tts(p_fin)
                                avisar_con_bot("🧘 **Sesión finalizada:** Los micrófonos han sido restablecidos. ¡Esperamos que hayan tenido una gran sesión!", es_efimero=False)
                                # Reanudar grabación para el segmento post-meditación si no fue cancelada
                                await reanudar_grabacion_automatica("stream_ended_fin_sesion")
            except Exception as e:
                print("Nota configurando StreamEnded handler:", e)

        # Escuchar comandos de usuarios (/puntos, /ranking, /reglas, /ayuda, /meditacion, /turno, /ceder, /turnos, /buscar, /resumen, /acta, /oracion)
        @client.on(events.NewMessage(pattern=r"(?i)^\s*/(puntos|miperfil|ranking|top|ayuda|reglas|start|meditacion|audio|turno|pedirturno|mano|ceder|turnos|buscar|resumen|acta|oracion|luna|faseluna)"))
        async def responder_comandos_en_vivo(event):
            sender = await event.get_sender()
            
            uid = sender.id if sender else event.sender_id
            
            partes = event.raw_text.strip().split()
            texto_cmd = partes[0].lower().split("@")[0]
            param = partes[1].lower() if len(partes) > 1 else ""
            db = cargar_puntos()
            nom = f"{getattr(sender, 'first_name', '') or ''} {getattr(sender, 'last_name', '') or ''}".strip() or "Participante"
            usr = getattr(sender, "username", "") or ""

            # Si el comando es de turnos / moderación interactiva en el grupo, marcar para limpieza temporal
            es_cmd_efimero = texto_cmd in ("/turno", "/pedirturno", "/mano", "/ceder", "/turnos", "/oracion")
            if event.is_group and es_cmd_efimero and getattr(event, "message", None) and hasattr(event.message, "id"):
                ids_mensajes_efimeros.add(event.message.id)

            async def responder(texto_resp, **kwargs):
                r = await event.reply(texto_resp, **kwargs)
                if event.is_group and es_cmd_efimero and r and hasattr(r, "id"):
                    ids_mensajes_efimeros.add(r.id)
                return r

            if texto_cmd in ("/puntos", "/miperfil"):
                resp = generar_texto_miperfil(uid, db, nom, usr, es_admin=(uid in admin_ids))
                await responder(resp)
            elif texto_cmd in ("/ranking", "/top") or (texto_cmd == "/start" and param == "ranking"):
                resp = generar_texto_ranking(db, admin_ids=admin_ids)
                await responder(resp)
            elif texto_cmd in ("/meditacion", "/audio"):
                ruta_med = os.path.join(CARPETA_MEDITACIONES, "meditacion_hoy.mp3")
                if os.path.exists(ruta_med) and os.path.getsize(ruta_med) > 0:
                    await responder("🧘 **Meditación del día:** Aquí tienes el audio para tu práctica diaria.", file=ruta_med)
                else:
                    await responder("🧘 Aún no hay un archivo de meditación disponible para hoy. Consulta más tarde.")
            elif texto_cmd in ("/turno", "/pedirturno", "/mano"):
                if not lista_turnos_activa:
                    await responder("ℹ️ El sistema de lista de turnos no está activo en este momento. Puedes abrir tu micrófono y participar libremente cuando haya espacio.")
                    return
                if uid in admin_ids:
                    await responder("👑 Como administrador puedes hablar libremente cuando gustes.")
                    return
                for idx, t in enumerate(cola_turnos, 1):
                    if t["id"] == uid:
                        await responder(f"✋ Ya estás en la fila de espera (Posición #{idx}). Te avisaremos cuando sea tu momento.")
                        await actualizar_mensaje_turnos(forzar_al_fondo=True)
                        return
                if uid in oradores_activos:
                    await responder("🎙️ ¡Ya tienes el micrófono habilitado para hablar!")
                    return
                cola_turnos.append({"id": uid, "nombre": nom, "username": usr})
                pos = len(cola_turnos)
                await responder(f"✋ Turno solicitado con éxito (Posición #{pos}). Te avisaremos cuando sea tu momento.")
                await actualizar_mensaje_turnos(forzar_al_fondo=True)
            elif texto_cmd in ("/ceder",):
                en_cola = any(t["id"] == uid for t in cola_turnos)
                era_orador = uid in oradores_activos
                cola_turnos[:] = [t for t in cola_turnos if t["id"] != uid]
                oradores_activos.discard(uid)
                if era_orador or en_cola:
                    await responder(f"🤝 **{nom}**, has cedido tu turno de palabra. ¡Muchas gracias por compartir!")
                    await actualizar_mensaje_turnos(forzar_al_fondo=True)
                else:
                    await responder("⏳ No tenías turno en espera ni micrófono activo.")
            elif texto_cmd in ("/turnos",):
                if not lista_turnos_activa:
                    await responder("ℹ️ El módulo de turnos está desactivado actualmente. Un administrador puede activarlo con `/activarturnos`.")
                    return
                await actualizar_mensaje_turnos(forzar_al_fondo=True)
            elif texto_cmd in ("/buscar",):
                query = " ".join(partes[1:]) if len(partes) > 1 else ""
                resp = buscar_en_minutas(query)
                await responder(resp)
            elif texto_cmd in ("/resumen",):
                fecha_req = partes[1].strip() if len(partes) > 1 else None
                minuta = obtener_minuta(fecha_req)
                if minuta:
                    resp = f"📝 **MINUTA DE LA REUNIÓN ({minuta['fecha']})**\n▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n{minuta['resumen']}"
                    await responder(resp)
                else:
                    await responder(f"⏳ ninguna minuta registrada para {fecha_req or 'la última fecha'}.")
            elif texto_cmd in ("/acta",):
                fecha_req = partes[1].strip() if len(partes) > 1 else None
                minuta = obtener_minuta(fecha_req)
                if minuta and minuta.get("ruta_pdf") and os.path.exists(minuta["ruta_pdf"]):
                    await responder(f"📄 **Acta Oficial de la Reunión ({minuta['fecha']}):**", file=minuta["ruta_pdf"])
                else:
                    await responder("ℹ️ No hay un documento PDF de acta disponible para esa fecha.")
            elif texto_cmd in ("/luna", "/faseluna"):
                try:
                    from astronomia_luna import calcular_astronomia_lunar
                    astro = calcular_astronomia_lunar()
                    resp = (
                        f"🌕 **FASE LUNAR DE HOY (Bucaramanga, Colombia)**\n"
                        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                        f"🌓 **Fase:** {astro['fase']}\n"
                        f"✨ **Iluminación:** {astro['iluminacion']}%\n"
                        f"📅 **Edad lunar:** {astro['edad']} días\n"
                        f"🌍 **Distancia:** {astro['distancia']:,} km\n\n"
                        f"🌙 ↗️ **Salida:** {astro['salida']}\n"
                        f"🌙 ↘️ **Puesta:** {astro['puesta']}\n"
                    ).replace(",", ".")
                    await responder(resp)
                except Exception as e_l_resp:
                    await responder(f"⚠️ Error calculando fase lunar: {e_l_resp}")
            elif texto_cmd in ("/oracion",) or (texto_cmd == "/start" and param == "oracion"):
                resp = (
                    "🕊️ **ORACIÓN Y RECOGIMIENTO COMUNITARIO**\n"
                    "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
                    "\"En este momento de quietud y gratitud, acallamos nuestra mente y abrimos el corazón.\n\n"
                    "Agradecemos por este día, por cada respiración, por los aprendizajes recibidos y por la presencia de cada persona en esta comunidad.\n\n"
                    "Pedimos paz profunda en nuestro interior, claridad en los pensamientos, serenidad en las acciones y bienestar para nuestras familias.\n\n"
                    "Guardamos silencio y respiramos en calma, presentes en el aquí y el ahora.\"\n\n"
                    "🙏*Mantengamos silencio en la sala para cultivar la paz interior de todos.*"
                )
                await responder(resp)
            else:
                resp = generar_texto_reglas()
                await responder(resp)

        # Escuchar controles de meditación, moderación de turnos y control de grabación exclusivos para administradores
        @client.on(events.NewMessage(pattern=r"(?i)^\s*/(reproducir|play|pausar|pause|continuar|resume|atrasar|retroceder|rewind|adelantar|avanzar|forward|volup|masvolumen|voldown|menosvolumen|detener|stop|volumen|vol|siguiente|next|saltaraudio|siguienteaudio|nextaudio|limpiarturnos|ocultarturnos|apagarturnos|desactivarturnos|turnosoff|mostrarturnos|encenderturnos|activarturnos|turnoson|toggleturnos|ventanaturnos|limpiarsala|limpiaravisos|hablar|desmutear|mutear|desmuteartodos|abrir|desbloquear|desbloquearadmins|liberaradmins|blindaradmins|pausargrabacion|pausar_rec|reanudargrabacion|reanudar_rec|detenergrabacion|cancelar_rec|estadograbacion|estado_rec)"))
        async def controlar_meditacion_admin(event):
            sender = await event.get_sender()
            
            uid = sender.id if sender else event.sender_id
            
            if event.is_group and getattr(event, "message", None) and hasattr(event.message, "id"):
                ids_mensajes_efimeros.add(event.message.id)

            async def responder_admin(texto_resp, **kwargs):
                try:
                    r = await event.reply(texto_resp, **kwargs)
                except Exception:
                    try:
                        r = await client.send_message(entidad, texto_resp)
                    except Exception:
                        r = None
                if event.is_group and r and hasattr(r, "id"):
                    ids_mensajes_efimeros.add(r.id)
                return r

            es_admin_emisor = await es_admin_seguro(event, sender)
            if not es_admin_emisor:
                await responder_admin("⛔ Solo los administradores pueden utilizar este comando.")
                return

            partes_cmd = event.raw_text.strip().split()
            cmd = partes_cmd[0].lower().split("@")[0]
            nonlocal ruta_meditacion, info_catalogo_hoy, cola_reproduccion, indice_pista_actual, reproduciendo_meditacion, volumen_actual, tarea_panel_progreso, msg_panel_meditacion_id, ultimo_texto_panel, token_reproduccion, oracion_activa_hoy
            if cmd in ("/reproducir", "/play"):
                if reproduciendo_meditacion and eq_estado.get("t_pausa") is not None and len(partes_cmd) == 1:
                    if tgcalls:
                        try:
                            await tgcalls.resume(destino)
                            marcar_reanudacion()
                            await actualizar_panel_progreso(forzar=True)
                            await responder_admin("▶️ Meditación reanudada en el segundo actual.")
                            return
                        except Exception as e_res:
                            print("Nota reanudando:", e_res)

                cancelar_espera_post_meditacion()
                await responder_admin("🧘 **Iniciando reproducción...** Sincronizando lista de hoy y preparando emisión en vivo.")
                if not cola_reproduccion and (not ruta_meditacion or not os.path.exists(ruta_meditacion)):
                    ruta_meditacion, info_catalogo_hoy, cola_reproduccion = await buscar_audio_meditacion(client, entidad, admin_ids)
                else:
                    try:
                        await sincronizar_cola_con_render_y_grupo(client, entidad, cola_reproduccion)
                    except Exception as e_sync_play:
                        print("Nota sincronizando cola en /reproducir:", e_sync_play)

                # Si el admin indicó número de pista explícito (ej. /reproducir 2)
                if len(partes_cmd) > 1 and partes_cmd[1].isdigit():
                    idx_solicitado = int(partes_cmd[1]) - 1
                    if 0 <= idx_solicitado < len(cola_reproduccion):
                        indice_pista_actual = idx_solicitado
                        pistas_completadas.discard(indice_pista_actual)
                else:
                    # Avanzar automáticamente cualquier pista que ya haya terminado hoy
                    while (indice_pista_actual in pistas_completadas or (cola_reproduccion and cola_reproduccion[indice_pista_actual].get("finalizado"))) and indice_pista_actual + 1 < len(cola_reproduccion):
                        indice_pista_actual += 1
                    if cola_reproduccion and indice_pista_actual >= len(cola_reproduccion):
                        indice_pista_actual = len(cola_reproduccion) - 1

                if tgcalls and (cola_reproduccion or (ruta_meditacion and os.path.exists(ruta_meditacion))):
                    tit_p = (cola_reproduccion[indice_pista_actual].get("titulo") if cola_reproduccion else "Meditación")
                    ok = await reproducir_meditacion(indice_pista_actual)
                    if ok:
                        await responder_admin(f"▶️ Reproduciendo **Pista #{indice_pista_actual + 1}** («{tit_p}») en la sala de voz...")
                    else:
                        detalle = f"\n*(Detalle: {ultimo_error_reproduccion})*" if ultimo_error_reproduccion else ""
                        await responder_admin(f"❌ Error al iniciar la reproducción de la pista.{detalle}")
                else:
                    await responder_admin("⚠️ No se encontró ningún archivo de meditación de tarea disponible.")
            elif cmd in ("/saltaraudio", "/siguienteaudio", "/nextaudio"):
                cancelar_espera_post_meditacion()
                try:
                    await sincronizar_cola_con_render_y_grupo(client, entidad, cola_reproduccion)
                except Exception as e_sync_skip:
                    print("Nota sincronizando cola en /saltaraudio:", e_sync_skip)

                if reproduciendo_meditacion:
                    pistas_completadas.add(indice_pista_actual)
                    target_idx = indice_pista_actual + 1
                else:
                    # Si no estaba reproduciendo (ej. en espera de 30 min o tras terminar pista 1), saltar a la primera pista pendiente
                    target_idx = indice_pista_actual + 1 if indice_pista_actual in pistas_completadas else indice_pista_actual
                    while target_idx in pistas_completadas and target_idx + 1 < len(cola_reproduccion):
                        target_idx += 1

                if target_idx < len(cola_reproduccion):
                    tit_sig = cola_reproduccion[target_idx].get("titulo") or f"Pista #{target_idx + 1}"
                    await responder_admin(f"⏭️ Saltando a la **Pista #{target_idx + 1} de {len(cola_reproduccion)}**: «{tit_sig}»...")
                    ok = await reproducir_meditacion(target_idx)
                    if not ok and ultimo_error_reproduccion:
                        await responder_admin(f"⚠️ No se pudo reproducir la pista #{target_idx + 1}: {ultimo_error_reproduccion}")
                elif reproduciendo_meditacion:
                    token_reproduccion += 1
                    reproduciendo_meditacion = False
                    eq_estado["cambiando"] = False
                    try:
                        await cerrar_pantalla_emision_video()
                    except Exception:
                        pass
                    if tgcalls:
                        try:
                            await tgcalls.leave_call(destino)
                        except Exception:
                            pass
                    await reanudar_grabacion_automatica("cmd_saltaraudio_fin")
                    if tarea_panel_progreso and not tarea_panel_progreso.done():
                        tarea_panel_progreso.cancel()
                    if msg_panel_meditacion_id:
                        try:
                            await editar_mensaje_bot(
                                msg_panel_meditacion_id,
                                "⏹️ **REPRODUCCIÓN FINALIZADA**\n🔓 Micrófonos desbloqueados.",
                                reply_markup={"inline_keyboard": []}
                            )
                        except Exception:
                            pass
                        msg_panel_meditacion_id = None
                    await desbloquear_todos_los_participantes()
                    await responder_admin("⏹️ No hay más audios en la cola. Reproducción finalizada y micrófonos desbloqueados.")
                else:
                    await responder_admin(f"ℹ️ No hay más pistas pendientes después de la pista #{indice_pista_actual + 1} (Total en cola: {len(cola_reproduccion)}). Usa `/cola` para verificar o `/reproducir 1` para repetir.")
            elif cmd in ("/pausar", "/pause"):
                if tgcalls and reproduciendo_meditacion:
                    try:
                        await tgcalls.pause(destino)
                        marcar_pausa()
                        await actualizar_panel_progreso(forzar=True)
                        await responder_admin("⏸️ Meditación pausada.")
                    except Exception as e:
                        await responder_admin(f"Error al pausar: {e}")
                else:
                    await responder_admin("⚠️ No hay reproducción activa para pausar.")
            elif cmd in ("/continuar", "/resume"):
                if tgcalls and reproduciendo_meditacion:
                    try:
                        await tgcalls.resume(destino)
                        marcar_reanudacion()
                        await actualizar_panel_progreso(forzar=True)
                        await responder_admin("▶️ Meditación reanudada.")
                    except Exception as e:
                        await responder_admin(f"Error al reanudar: {e}")
                else:
                    await responder_admin("⚠️ No hay reproducción en pausa para reanudar.")
            elif cmd in ("/atrasar", "/retroceder", "/rewind"):
                if not reproduciendo_meditacion:
                    await responder_admin("⚠️ No hay reproducción activa para retroceder.")
                else:
                    delta = 30.0
                    if len(partes_cmd) > 1 and partes_cmd[1].replace("-", "").isdigit():
                        delta = float(partes_cmd[1].replace("-", ""))
                    pos_act = posicion_actual()
                    nueva_pos = max(0.0, pos_act - delta)
                    ok = await saltar_a_posicion(nueva_pos)
                    if ok:
                        await responder_admin(f"⏪ Retrocedido a `{formatear_tiempo_mm_ss(nueva_pos)}` (-{int(delta)}s).")
                    else:
                        await responder_admin("⚠️ No se pudo retroceder la reproducción.")
            elif cmd in ("/adelantar", "/avanzar", "/forward"):
                if not reproduciendo_meditacion:
                    await responder_admin("⚠️ No hay reproducción activa para adelantar.")
                else:
                    delta = 30.0
                    if len(partes_cmd) > 1 and partes_cmd[1].replace("+", "").isdigit():
                        delta = float(partes_cmd[1].replace("+", ""))
                    pos_act = posicion_actual()
                    dur_tot = dur_pista_actual or 1800.0
                    nueva_pos = min(max(0.0, dur_tot - 5.0), pos_act + delta)
                    ok = await saltar_a_posicion(nueva_pos)
                    if ok:
                        await responder_admin(f"⏩ Adelantado a `{formatear_tiempo_mm_ss(nueva_pos)}` (+{int(delta)}s).")
                    else:
                        await responder_admin("⚠️ No se pudo adelantar la reproducción.")
            elif cmd in ("/voldown", "/menosvolumen"):
                volumen_actual = max(10, volumen_actual - 20)
                if tgcalls:
                    try:
                        await tgcalls.change_volume_call(destino, volumen_actual)
                        await actualizar_panel_progreso(forzar=True)
                        await responder_admin(f"🔉 Volumen: **{int(round(volumen_actual/2))}%**")
                    except Exception as e:
                        await responder_admin(f"Error al ajustar volumen: {e}")
            elif cmd in ("/volup", "/masvolumen"):
                volumen_actual = min(200, volumen_actual + 20)
                if tgcalls:
                    try:
                        await tgcalls.change_volume_call(destino, volumen_actual)
                        await actualizar_panel_progreso(forzar=True)
                        await responder_admin(f"🔊 Volumen: **{int(round(volumen_actual/2))}%**")
                    except Exception as e:
                        await responder_admin(f"Error al ajustar volumen: {e}")
            elif cmd in ("/volumen", "/vol"):
                if len(partes_cmd) > 1 and partes_cmd[1].isdigit():
                    nuevo_vol = max(1, min(200, int(partes_cmd[1])))
                    volumen_actual = nuevo_vol
                    if tgcalls:
                        try:
                            await tgcalls.change_volume_call(destino, nuevo_vol)
                            await actualizar_panel_progreso(forzar=True)
                            await responder_admin(f"🔊 Volumen ajustado a **{nuevo_vol}%**.")
                        except Exception as e:
                            await responder_admin(f"Error al ajustar volumen: {e}")
                    else:
                        await responder_admin("⚠️ El reproductor no está activo.")
                else:
                    await responder_admin("ℹ️ Uso: `/volumen 1-200` (Ejemplo: `/volumen 80`).")
            elif cmd in ("/detener", "/stop"):
                cancelar_espera_post_meditacion()
                token_reproduccion += 1
                reproduciendo_meditacion = False
                eq_estado["cambiando"] = False
                segundos_inactividad_mic.clear()
                avisados_auto_mute.clear()
                try:
                    await cerrar_pantalla_emision_video()
                except Exception:
                    pass
                if tarea_panel_progreso and not tarea_panel_progreso.done():
                    tarea_panel_progreso.cancel()
                if msg_panel_meditacion_id:
                    try:
                        await editar_mensaje_bot(
                            msg_panel_meditacion_id,
                            "⏹️ **REPRODUCCIÓN DETENIDA POR ADMINISTRACIÓN**\n🔓 Los micrófonos han sido desbloqueados.",
                            reply_markup={"inline_keyboard": []}
                        )
                    except Exception:
                        pass
                    msg_panel_meditacion_id = None
                if tgcalls:
                    try:
                        await tgcalls.leave_call(destino)
                    except Exception as e:
                        print("Nota saliendo de tgcalls al detener:", e)
                await desbloquear_todos_los_participantes()
                await reanudar_grabacion_automatica("cmd_detener")
                await responder_admin("⏹️ **Reproducción finalizada.** Modo meditación desactivado y micrófonos restablecidos para todos.")
                avisar_con_bot("⏹️ **Reproducción finalizada.** Los micrófonos han sido restablecidos.", es_efimero=False)
            elif cmd in ("/desbloquearadmins", "/liberaradmins", "/blindaradmins"):
                # Solo libera/blinda a los administradores. NO detiene la meditación ni toca a los usuarios normales.
                desbloqueados_count = 0
                for aid in list(admin_ids):
                    if aid != me.id:
                        try:
                            admin_peer = await client.get_input_entity(aid)
                            await client(EditGroupCallParticipantRequest(call=input_call, participant=admin_peer, muted=False))
                            desbloqueados_count += 1
                        except Exception:
                            pass
                try:
                    await client(ToggleGroupCallSettingsRequest(call=input_call, join_muted=False))
                except Exception:
                    pass
                await responder_admin(f"🔓 **Administradores liberados** ({desbloqueados_count}). La meditación/reproducción continúa sin interrupción y el candado global de la sala fue retirado.")
            elif cmd in ("/desmuteartodos", "/abrir", "/desbloquear"):
                reproduciendo_meditacion = False
                oracion_activa_hoy = False
                segundos_inactividad_mic.clear()
                avisados_auto_mute.clear()
                if tgcalls:
                    try:
                        await tgcalls.leave_call(destino)
                    except Exception as e_lv:
                        print("Nota saliendo de tgcalls al desbloquear:", e_lv)
                await reanudar_grabacion_automatica("cmd_abrir")
                desbloqueados_count = 0
                for aid in list(admin_ids):
                    if aid != me.id:
                        try:
                            admin_peer = await client.get_input_entity(aid)
                            await client(EditGroupCallParticipantRequest(call=input_call, participant=admin_peer, muted=False))
                            desbloqueados_count += 1
                        except Exception:
                            pass
                await desbloquear_todos_los_participantes()
                await reanudar_grabacion_automatica("nat_abrir")
                try:
                    await client(ToggleGroupCallSettingsRequest(call=input_call, join_muted=False))
                except Exception:
                    pass
                await responder_admin(f"🔓 **¡ÉXITO TOTAL!** Modo meditación desactivado. Micrófonos liberados para {desbloqueados_count} administradores y todos los participantes en sala. El candado global fue desactivado.")
                avisar_con_bot("🔓 **Micrófonos abiertos:** El candado de silencio ha sido retirado para toda la sala. ¡Pueden abrir su micrófono cuando deseen hablar!", es_efimero=False)
            elif cmd in ("/siguiente", "/next"):
                if not cola_turnos:
                    await responder_admin("ℹ️ No hay participantes esperando en la lista de turnos.")
                    return
                siguiente_u = cola_turnos.pop(0)
                s_uid = siguiente_u["id"]
                s_nom = siguiente_u["nombre"]
                oradores_activos.add(s_uid)
                segundos_inactividad_mic[s_uid] = 0
                avisados_auto_mute.discard(s_uid)
                await actualizar_mensaje_turnos(forzar_al_fondo=True)
                await responder_admin(f"🎙️ **Turno de palabra:** ¡Adelante **{s_nom}**! Tu micrófono está listo.")
                avisar_con_bot(f"🎙️ **Turno de palabra:** ¡Adelante **{s_nom}**! Por favor abre tu micrófono para compartir.", es_efimero=True)
                if not reproduciendo_meditacion:
                    lanzar_tarea(anunciar_turno_por_voz(s_nom))
            elif cmd in ("/limpiarturnos",):
                cola_turnos.clear()
                await actualizar_mensaje_turnos(forzar_al_fondo=True)
                await responder_admin("🧹 **Lista de turnos vaciada exitosamente.**")
            elif cmd in ("/ocultarturnos", "/apagarturnos", "/desactivarturnos", "/turnosoff"):
                _, msg_est = await cambiar_estado_lista_turnos(False)
                await responder_admin(msg_est)
            elif cmd in ("/mostrarturnos", "/encenderturnos", "/activarturnos", "/turnoson"):
                _, msg_est = await cambiar_estado_lista_turnos(True)
                await responder_admin(msg_est)
            elif cmd in ("/toggleturnos", "/ventanaturnos"):
                _, msg_est = await cambiar_estado_lista_turnos(None)
                await responder_admin(msg_est)
            elif cmd in ("/limpiarsala", "/limpiaravisos"):
                cant = len(ids_mensajes_efimeros)
                if cant > 0:
                    a_borrar = set(ids_mensajes_efimeros)
                    ids_mensajes_efimeros.clear()
                    r_aviso = await responder_admin(f"🧹 Limpiando {cant} notificaciones y ventanas temporales de la sala...")
                    await limpiar_mensajes_temporales(client, entidad, a_borrar)
                    if r_aviso and hasattr(r_aviso, "id"):
                        ids_mensajes_efimeros.discard(r_aviso.id)
                        await asyncio.sleep(4)
                        try:
                            await client.delete_messages(entidad, [r_aviso.id])
                        except Exception:
                            pass
                else:
                    await responder_admin("✨ La sala ya está limpia de notificaciones temporales.")
            elif cmd in ("/hablar", "/desmutear"):
                target_user = None
                if event.is_reply:
                    reply_msg = await event.get_reply_message()
                    if reply_msg:
                        target_user = await reply_msg.get_sender()
                elif len(partes_cmd) > 1:
                    try:
                        target_user = await client.get_entity(partes_cmd[1])
                    except Exception:
                        pass

                if target_user:
                    t_uid = target_user.id
                    t_nom = f"{getattr(target_user, 'first_name', '') or ''} {getattr(target_user, 'last_name', '') or ''}".strip() or "Usuario"
                    oradores_activos.add(t_uid)
                    segundos_inactividad_mic[t_uid] = 0
                    avisados_auto_mute.discard(t_uid)
                    cola_turnos[:] = [t for t in cola_turnos if t["id"] != t_uid]
                    try:
                        input_peer = await client.get_input_entity(t_uid)
                        await client(EditGroupCallParticipantRequest(call=input_call, participant=input_peer, muted=False))
                    except Exception as e:
                        print(f"Nota habilitando micrófono a {t_nom}:", e)
                    await actualizar_mensaje_turnos(forzar_al_fondo=True)
                    await responder_admin(f"🎙️ Micrófono habilitado para **{t_nom}**.")
                else:
                    await responder_admin("ℹ️ Uso: `/hablar @usuario` o responde al mensaje del usuario en el grupo.")
            elif cmd in ("/mutear",):
                target_user = None
                if event.is_reply:
                    reply_msg = await event.get_reply_message()
                    if reply_msg:
                        target_user = await reply_msg.get_sender()
                elif len(partes_cmd) > 1:
                    try:
                        target_user = await client.get_entity(partes_cmd[1])
                    except Exception:
                        pass

                if target_user:
                    t_uid = target_user.id
                    t_nom = f"{getattr(target_user, 'first_name', '') or ''} {getattr(target_user, 'last_name', '') or ''}".strip() or "Usuario"
                    oradores_activos.discard(t_uid)
                    try:
                        input_peer = await client.get_input_entity(t_uid)
                        mutes_manuales_hasta[t_uid] = time.monotonic() + DURACION_BLOQUEO_MUTE_SEGUNDOS + 1.0
                        await client(EditGroupCallParticipantRequest(call=input_call, participant=input_peer, muted=True))
                        lanzar_tarea(auto_desbloquear_microfono(t_uid, DURACION_BLOQUEO_MUTE_SEGUNDOS))
                    except Exception as e:
                        print(f"Nota silenciando a {t_nom}:", e)
                    await actualizar_mensaje_turnos(forzar_al_fondo=True)
                    await responder_admin(f"🔇 Micrófono silenciado para **{t_nom}** (se desbloqueará automáticamente en {DURACION_BLOQUEO_MUTE_SEGUNDOS}s).")
                else:
                    await responder_admin("ℹ️ Uso: `/mutear @usuario` o responde al mensaje del usuario en el grupo.")
            elif cmd in ("/pausargrabacion", "/pausar_rec"):
                ok, msg = await pausar_grabacion()
                await responder_admin(msg)
                avisar_con_bot(msg, es_efimero=True)
            elif cmd in ("/reanudargrabacion", "/reanudar_rec"):
                ok, msg = await reanudar_grabacion()
                await responder_admin(msg)
                avisar_con_bot(msg, es_efimero=True)
            elif cmd in ("/detenergrabacion", "/cancelar_rec"):
                ok, msg = await cancelar_grabacion()
                await responder_admin(msg)
                avisar_con_bot(msg, es_efimero=True)
            elif cmd in ("/estadograbacion", "/estado_rec"):
                msg = estado_grabacion_str()
                await event.reply(msg)

        # Ecualizador de voz en vivo (solo administradores): /eq
        @client.on(events.NewMessage(pattern=r"(?i)^/(eq|ecualizador)(@\w+)?(\s|$)"))
        async def controlar_ecualizador(event):
            sender = await event.get_sender()
            
            uid = sender.id if sender else event.sender_id
            
            if event.is_group and getattr(event, "message", None) and hasattr(event.message, "id"):
                ids_mensajes_efimeros.add(event.message.id)

            async def resp(texto_resp, **kwargs):
                r = await event.reply(texto_resp, **kwargs)
                if event.is_group and r and hasattr(r, "id"):
                    ids_mensajes_efimeros.add(r.id)
                return r

            if not await es_admin_seguro(event, sender):
                await resp("⛔ Solo los administradores pueden usar el ecualizador.")
                return
            if not MEJORA_AUDIO:
                await resp("⏳dulo mejorar_audio.py no está disponible en el servidor.")
                return

            nonlocal_ruta = ruta_meditacion
            if eq_estado["auto"] is None and nonlocal_ruta and os.path.exists(nonlocal_ruta):
                eq_estado["auto"] = await analizar_audio_async(nonlocal_ruta)
            actual = eq_efectivo() or AjusteEQ()

            partes_eq = event.raw_text.strip().split()[1:]
            sin_acentos = "".join(
                c for c in unicodedata.normalize("NFD", "".join(partes_eq).lower())
                if unicodedata.category(c) != "Mn"
            )

            nuevo = None
            if sin_acentos in ("auto", "automatico"):
                eq_estado["manual"] = None
                nuevo = "auto"
            elif sin_acentos == "reset":
                eq_estado["manual"] = AjusteEQ()
                nuevo = "reset"
            elif sin_acentos == "separar":
                if not demucs_disponible():
                    await resp("⚠️ La separación voz/música no está disponible (requiere AUDIO_DEMUCS=1 y `pip install demucs`).")
                    return
                eq_estado["manual"] = actual.con(separar=not actual.separar)
                nuevo = "separar"
            else:
                m_eq = re.match(r"^(voz|musica|limpieza)([+\-]|[0-3])?$", sin_acentos)
                if m_eq:
                    campo, signo = m_eq.group(1), m_eq.group(2)
                    valor = getattr(actual, campo)
                    if signo is None or signo == "+":
                        valor += 1
                    elif signo == "-":
                        valor -= 1
                    else:
                        valor = int(signo)
                    eq_estado["manual"] = actual.con(**{campo: valor})
                    nuevo = campo

            if nuevo is None:
                modo = "manual" if eq_estado["manual"] else "automático"
                await resp(
                    "🎚️ **ECUALIZADOR DE VOZ**\n"
                    f"{describir_ajuste(actual)}\n"
                    f"Modo: {modo}\n\n"
                    "`/eq voz+` / `/eq voz-` — más / menos voz\n"
                    "`/eq musica+` / `/eq musica-` — atenuar más / menos la música\n"
                    "`/eq limpieza+` / `/eq limpieza-` — quitar más / menos ruido\n"
                    "`/eq auto` — análisis automático · `/eq reset` — valores base"
                )
                return

            actual = eq_efectivo() or AjusteEQ()
            if not reproduciendo_meditacion:
                await resp(f"✅ Guardado: {describir_ajuste(actual)}\nSe aplicará al iniciar la meditación.")
                asyncio.create_task(preparar_audio_eq())  # deja el audio listo con los nuevos niveles
                return

            await resp(f"⏳ Aplicando: {describir_ajuste(actual)}\nPuede tardar 1-2 minutos; la meditación sigue sonando mientras tanto.")

            async def _aplicar():
                estado = await aplicar_eq_en_vivo()
                if estado == "ok":
                    await resp("✅ Ecualizador aplicado. Si ya estaba bien, no hace falta tocar nada más.")
                else:
                    await resp("⚠️ No se pudo aplicar el cambio; la meditación continúa con el audio anterior.")

            asyncio.create_task(_aplicar())

        # Gestionar lista de reproducción: /cola, /playlist, /encolar, /agregar, /quitar, /remover, /limpiarcola
        @client.on(events.NewMessage(pattern=r"(?i)^/(cola|playlist|encolar|agregar|quitar|remover|quitarcola|removercola|limpiarcola|vaciarcola)(@\w+)?(\s|$)"))
        async def gestionar_cola_reproduccion(event):
            sender = await event.get_sender()
            
            uid = sender.id if sender else event.sender_id
            
            if event.is_group and getattr(event, "message", None) and hasattr(event.message, "id"):
                ids_mensajes_efimeros.add(event.message.id)

            async def resp_q(texto_resp, **kwargs):
                try:
                    r = await event.reply(texto_resp, **kwargs)
                except Exception:
                    try:
                        r = await client.send_message(entidad, texto_resp)
                    except Exception:
                        r = None
                if event.is_group and r and hasattr(r, "id"):
                    ids_mensajes_efimeros.add(r.id)
                return r

            if not await es_admin_seguro(event, sender):
                await resp_q("⛔ Solo los administradores pueden gestionar la lista de reproducción.")
                return

            partes = event.raw_text.strip().split(maxsplit=1)
            cmd_q = partes[0].lower().split("@")[0]
            arg_q = partes[1].strip() if len(partes) > 1 else ""

            nonlocal ruta_meditacion, info_catalogo_hoy, cola_reproduccion, indice_pista_actual

            if cmd_q in ("/cola", "/playlist"):
                if not cola_reproduccion and ruta_meditacion:
                    cola_reproduccion.append({
                        "ruta": ruta_meditacion,
                        "info": info_catalogo_hoy,
                        "titulo": (info_catalogo_hoy or {}).get("titulo", "Meditación")
                    })
                try:
                    await sincronizar_cola_con_render_y_grupo(client, entidad, cola_reproduccion)
                except Exception as e_sync_c:
                    print("Nota sincronizando cola en /cola:", e_sync_c)
                txt_cola = formatear_cola_audios(cola_reproduccion, indice_pista_actual, reproduciendo_meditacion, pistas_completadas)
                txt_ayuda = "\n\n💡 *Comandos disponibles:*\n• `/quitar <número/posición>` — Quitar un audio de la cola (ej: `/quitar 2`)\n• `/encolar <número/nombre>` — Añadir audio a la cola\n• `/limpiarcola` — Vaciar la cola completa\n• `/saltaraudio` — Saltar a la siguiente pista"
                await resp_q(txt_cola + txt_ayuda)

            elif cmd_q in ("/limpiarcola", "/vaciarcola"):
                cancelar_espera_post_meditacion()
                pistas_completadas.clear()
                indice_pista_actual = 0
                pista_3am = await asyncio.to_thread(obtener_pista_oficial_3am)
                if pista_3am:
                    cola_reproduccion[:] = [pista_3am]
                    ruta_meditacion = pista_3am["ruta"]
                    info_catalogo_hoy = pista_3am.get("info")
                else:
                    cola_reproduccion.clear()
                    ruta_meditacion = None
                    info_catalogo_hoy = None
                guardar_cola_hoy(cola_reproduccion)
                await resp_q("🗑️ ** Audios adicionales eliminados.** Se mantiene como Pista #1 la Meditación Oficial programada a las 3:00 AM.")
                await actualizar_panel_progreso(forzar=True)

            elif cmd_q in ("/quitar", "/remover", "/quitarcola", "/removercola"):
                if not arg_q:
                    await resp_q("ℹ️ Uso: `/quitar <número o posición>` (Ejemplo: `/quitar 3` o `/quitar 2`).")
                    return
                if not cola_reproduccion and ruta_meditacion:
                    cola_reproduccion.append({
                        "ruta": ruta_meditacion,
                        "info": info_catalogo_hoy,
                        "titulo": (info_catalogo_hoy or {}).get("titulo", "Meditación")
                    })
                if not cola_reproduccion:
                    await resp_q("ℹ️ La lista de reproducción ya está vacía.")
                    return

                removido = None
                # 1. Intentar por posición exacta (1-based index) si el usuario puso posición (ej. 2)
                try:
                    pos = int(arg_q)
                    if 1 <= pos <= len(cola_reproduccion):
                        removido = cola_reproduccion.pop(pos - 1)
                except ValueError:
                    pass

                # 2. Si no fue por posición, buscar por número de audio (ej. #3 o #1094)
                if not removido:
                    idx_encontrado = None
                    for i_c, it_c in enumerate(cola_reproduccion):
                        num_it = str((it_c.get("info") or {}).get("numero") or "")
                        tit_it = str(it_c.get("titulo") or "").lower()
                        if num_it == str(arg_q).strip() or str(arg_q).lower() in tit_it:
                            idx_encontrado = i_c
                            break
                    if idx_encontrado is not None:
                        removido = cola_reproduccion.pop(idx_encontrado)

                if removido:
                    if len(cola_reproduccion) == 0:
                        ruta_meditacion = None
                        info_catalogo_hoy = None
                        indice_pista_actual = 0
                    else:
                        if indice_pista_actual >= len(cola_reproduccion):
                            indice_pista_actual = max(0, len(cola_reproduccion) - 1)
                        ruta_meditacion = cola_reproduccion[indice_pista_actual]["ruta"]
                        info_catalogo_hoy = cola_reproduccion[indice_pista_actual].get("info")

                    guardar_cola_hoy(cola_reproduccion)
                    asyncio.create_task(asyncio.to_thread(pre_generar_caratulas_cola, list(cola_reproduccion)))
                    tit_rem = removido.get("titulo") or (removido.get("info") or {}).get("titulo") or "Audio"
                    await resp_q(f"🗑️ **Audio removido:** «{tit_rem}».\n\n📋 Total restante en cola: **{len(cola_reproduccion)} pistas**.")
                    await actualizar_panel_progreso(forzar=True)
                else:
                    await resp_q(f"⚠️ No se encontró ningún audio con el número o posición «{arg_q}». Consulta `/cola` para ver la lista actual.")

            elif cmd_q in ("/encolar", "/agregar"):
                # Si no hay argumentos y es respuesta a un mensaje con audio
                if not arg_q and event.is_reply:
                    reply_msg = await event.get_reply_message()
                    if reply_msg and (
                        reply_msg.audio
                        or reply_msg.voice
                        or (
                            reply_msg.document
                            and (
                                (reply_msg.document.mime_type and "audio" in reply_msg.document.mime_type)
                                or any(getattr(a, "file_name", "").lower().endswith((".mp3", ".m4a", ".ogg", ".wav")) for a in getattr(reply_msg.document, "attributes", []))
                            )
                        )
                    ):
                        os.makedirs(CARPETA_MEDITACIONES, exist_ok=True)
                        n_arch = getattr(reply_msg.audio, "file_name", "") or getattr(reply_msg.voice, "file_name", "") or ""
                        if not n_arch and reply_msg.document:
                            for a in getattr(reply_msg.document, "attributes", []):
                                if getattr(a, "file_name", ""):
                                    n_arch = getattr(a, "file_name", "")
                        txt_raw_rep = reply_msg.raw_text or ""
                        info_cat = identificar_audio_catalogo(txt_raw_rep, n_arch)
                        if not info_cat and ("MARIO CARRILLO" in txt_raw_rep.upper() or "MARIO CARRILLO" in n_arch.upper()):
                            m_tit = re.search(r"«([^»]+)»", txt_raw_rep)
                            tit_m = m_tit.group(1).strip() if m_tit else n_arch.replace(".mp3", "")
                            info_cat = {
                                "numero": "",
                                "tipo": "MENSAJE",
                                "titulo": tit_m,
                                "maestro": "JESUS MARIO CARRILLO DURAN",
                                "es_mario": True,
                                "es_adicional": True,
                                "espera_post_meditacion_min": 30
                            }
                        tit_candidato = (info_cat or {}).get("titulo") or n_arch or f"Pista #{len(cola_reproduccion) + 1}"
                        # Evitar duplicados si ya está en la cola
                        ya_en_cola = any(
                            it.get("msg_id_origen") == reply_msg.id
                            or (tit_candidato and str(it.get("titulo", "")).strip().lower() == tit_candidato.strip().lower())
                            for it in cola_reproduccion
                        )
                        if ya_en_cola:
                            await resp_q(f"✅ **El audio ya está en la cola de reproducción:** «{tit_candidato}»\n📋 Total en cola: **{len(cola_reproduccion)} pistas**.")
                            return

                        idx_n = len(cola_reproduccion) + 1
                        r_dest = os.path.join(CARPETA_MEDITACIONES, f"meditacion_extra_{idx_n}_{reply_msg.id}.mp3")
                        await client.download_media(reply_msg, file=r_dest)
                        item_c = {
                            "ruta": r_dest,
                            "info": info_cat,
                            "titulo": tit_candidato,
                            "msg_id_origen": reply_msg.id
                        }
                        cola_reproduccion.append(item_c)
                        guardar_cola_hoy(cola_reproduccion)
                        asyncio.create_task(asyncio.to_thread(pre_generar_caratulas_cola, list(cola_reproduccion)))
                        if MEJORA_AUDIO:
                            asyncio.create_task(preparar_audio_eq(r_dest))
                        oficial_ya_fin = bool((0 in pistas_completadas) or (cola_reproduccion and cola_reproduccion[0].get("finalizado")))
                        nota_cola = " (La tarea oficial ya finalizó. Este audio queda listo como el siguiente a reproducirse)." if oficial_ya_fin else " (se reproducirá 30 min después de terminar la 1.ª reproducción)."
                        await resp_q(f"▶️ **Audio añadido a la cola de reproducción:** «{item_c['titulo']}»\n\n📋 Total en cola: **{len(cola_reproduccion)} pistas**{nota_cola}")
                        await actualizar_panel_progreso(forzar=True)
                        return

                if not arg_q:
                    await resp_q("ℹ️ Uso: `/encolar [audio] a las [hora]` (Ejemplo: `/encolar 15 a las 9:15pm` o `/encolar mensaje 606`). También puedes responder a cualquier audio con `/encolar`.")
                    return
                # Extraer posible hora programada (ej. "a las 9:15pm", "a las 21:15", "9:15 pm")
                hora_prog = None
                m_hora = re.search(r"(?:a\s+las\s+)?(\d{1,2}):(\d{2})\s*(am|pm)?", arg_q, re.IGNORECASE)
                texto_busqueda = arg_q
                if m_hora:
                    h = int(m_hora.group(1))
                    m = int(m_hora.group(2))
                    ampm = (m_hora.group(3) or "").lower()
                    if ampm == "pm" and h < 12:
                        h += 12
                    elif ampm == "am" and h == 12:
                        h = 0
                    hora_prog = f"{h:02d}:{m:02d}"
                    texto_busqueda = arg_q[:m_hora.start()].strip() + " " + arg_q[m_hora.end():].strip()
                    texto_busqueda = texto_busqueda.strip()

                m_yt_enc = re.search(r"(?:youtube\.com/(?:watch\?v=|shorts/|live/)|youtu\.be/)([a-zA-Z0-9_-]{11})", texto_busqueda or arg_q, re.IGNORECASE)
                if m_yt_enc:
                    vid_enc = m_yt_enc.group(1)
                    if not cola_reproduccion:
                        pista_3am_enc = await asyncio.to_thread(obtener_pista_oficial_3am)
                        if pista_3am_enc:
                            cola_reproduccion.append(pista_3am_enc)
                    if any(str((ex.get("info") or {}).get("video_id") or "").strip() == vid_enc for ex in cola_reproduccion):
                        await resp_q(f"ℹ️ El video de YouTube `{vid_enc}` ya está en la cola de reproducción.")
                        return
                    await resp_q(f"⏳ Descargando audio de YouTube (`{vid_enc}`) para encolar...")
                    try:
                        from bot_comandos import descargar_audio_youtube_robusto as _dl_yt_enc
                        from radar_youtube import obtener_info_oembed as _oe_enc, obtener_titulo_video as _ot_enc
                        info_oe_enc = await asyncio.to_thread(_oe_enc, vid_enc)
                        tit_enc = (info_oe_enc or {}).get("title", "").strip() or await asyncio.to_thread(_ot_enc, vid_enc) or f"Video {vid_enc}"
                        autor_enc = (info_oe_enc or {}).get("author_name", "").strip()
                        autor_url_enc = (info_oe_enc or {}).get("author_url", "").strip()
                        r_yt_enc, origen_yt_enc = await asyncio.to_thread(_dl_yt_enc, vid_enc, tit_enc, None, False)
                    except Exception as e_yt_enc:
                        r_yt_enc, origen_yt_enc, tit_enc, autor_enc, autor_url_enc = None, "", f"Video {vid_enc}", "", ""
                        print(f"Error descargando YouTube en /encolar ({vid_enc}):", e_yt_enc)
                    if not r_yt_enc or not os.path.exists(r_yt_enc) or os.path.getsize(r_yt_enc) <= 5000:
                        await resp_q(f"⚠️ No se pudo descargar el audio de YouTube para: https://www.youtube.com/watch?v={vid_enc}")
                        return
                    es_mario_enc = (
                        any(k in autor_enc.upper() for k in ("MARIO", "CARRILLO"))
                        or any(k in autor_url_enc.lower() for k in ("mariocarrillo", "@mariocarrillo"))
                        or any(k in tit_enc.upper() for k in ("MARIO CARRILLO", "JESUS MARIO", "JESÚS MARIO"))
                    )
                    inf_enc = {
                        "numero": "",
                        "tipo": "MENSAJE" if es_mario_enc else "MEDITACION",
                        "titulo": tit_enc,
                        "maestro": "JESUS MARIO CARRILLO DURAN" if es_mario_enc else (autor_enc or "Alaniso"),
                        "video_id": vid_enc,
                        "url_youtube": f"https://www.youtube.com/watch?v={vid_enc}",
                        "fuente": origen_yt_enc or "YOUTUBE",
                        "es_mario": es_mario_enc,
                        "es_adicional": True,
                        "espera_post_meditacion_min": 30,
                        "audio_path": os.path.abspath(r_yt_enc),
                    }
                    item_yt_enc = {
                        "ruta": r_yt_enc,
                        "info": inf_enc,
                        "titulo": tit_enc,
                        "hora_programada": hora_prog,
                    }
                    cola_reproduccion.append(item_yt_enc)
                    guardar_cola_hoy(cola_reproduccion)
                    asyncio.create_task(asyncio.to_thread(pre_generar_caratulas_cola, list(cola_reproduccion)))
                    if MEJORA_AUDIO:
                        asyncio.create_task(preparar_audio_eq(r_yt_enc))
                    str_h_yt = f" ⏰ **Programado para:** {m_hora.group(0)}" if m_hora else ""
                    await resp_q(f"▶️ **Audio de YouTube añadido a la cola (Pista #{len(cola_reproduccion)}):** «{tit_enc}»{str_h_yt}\n📋 Total en cola: **{len(cola_reproduccion)} pistas**.")
                    await actualizar_panel_progreso(forzar=True)
                    return

                items_encontrados = identificar_todos_los_audios(texto_busqueda if texto_busqueda else arg_q)
                if not items_encontrados:
                    await resp_q(f"⚠️ No se encontró ningún audio en el catálogo para: «{arg_q}».")
                    return
                if not cola_reproduccion:
                    pista_3am_enc = await asyncio.to_thread(obtener_pista_oficial_3am)
                    if pista_3am_enc:
                        cola_reproduccion.append(pista_3am_enc)
                anadidos = []
                for it in items_encontrados:
                    t = it.get("tipo", "MEDITACION")
                    try:
                        n = int(it.get("numero"))
                    except (ValueError, TypeError):
                        n = None
                    if n:
                        if any(str((ex.get("info") or {}).get("numero") or "").strip() == str(n) and str((ex.get("info") or {}).get("tipo") or "MEDITACION").upper() == t.upper() for ex in cola_reproduccion):
                            anadidos.append(it)
                            continue
                        r_drive = obtener_o_descargar_audio(t, n)
                        if r_drive and os.path.exists(r_drive) and os.path.getsize(r_drive) > 5000:
                            it_copia = dict(it)
                            it_copia["es_adicional"] = True
                            item_c = {
                                "ruta": r_drive,
                                "info": it_copia,
                                "titulo": it_copia.get("titulo", f"{t} #{n}"),
                                "hora_programada": hora_prog
                            }
                            cola_reproduccion.append(item_c)
                            anadidos.append(it_copia)
                            if MEJORA_AUDIO:
                                asyncio.create_task(preparar_audio_eq(r_drive))
                if anadidos:
                    if not reproduccion_iniciada and len(cola_reproduccion) > 0:
                        ruta_meditacion = cola_reproduccion[0]["ruta"]
                        info_catalogo_hoy = cola_reproduccion[0].get("info")
                    guardar_cola_hoy(cola_reproduccion)
                    asyncio.create_task(asyncio.to_thread(pre_generar_caratulas_cola, list(cola_reproduccion)))
                    txt_anadidos = "\n".join(f"• **{x.get('tipo', 'Audio').capitalize()} #{x.get('numero')}:** «{x.get('titulo', '')}»" for x in anadidos)
                    str_h = f" ⏰ **Programado para:** {m_hora.group(0)}" if m_hora else ""
                    oficial_ya_fin = bool((0 in pistas_completadas) or (cola_reproduccion and cola_reproduccion[0].get("finalizado")))
                    nota_cola = " (La tarea oficial de hoy ya finalizó. Este audio queda listo como el siguiente a reproducirse)." if oficial_ya_fin else " (la Meditación Oficial de las 3:00 AM se mantiene de #1)."
                    await resp_q(f"▶️ **Pistas añadidas a la cola de reproducción:**\n{txt_anadidos}{str_h}\n\n📋 Total en cola: **{len(cola_reproduccion)} pistas**{nota_cola}")
                    await actualizar_panel_progreso(forzar=True)
                else:
                    await resp_q("⚠️ No se pudieron descargar los audios correspondientes desde Google Drive.")

        # Mantener la lista de turnos siempre visible al fondo si hay conversación activa en el chat
        @client.on(events.NewMessage(chats=entidad))
        async def mantener_turnos_al_fondo_por_chat(event):
            nonlocal mensajes_chat_recientes
            if event.out:
                return
            sender = await event.get_sender()
            
            if msg_turnos and event.message.id == getattr(msg_turnos, "id", None):
                return
            mensajes_chat_recientes += 1
            if mensajes_chat_recientes >= 6 and (cola_turnos or oradores_activos):
                await actualizar_mensaje_turnos(forzar_al_fondo=True)

        # Escuchar únicamente audios adicionales oficiales publicados directamente por BOT_ID.
        # Prohibido auto-encolar publicaciones normales, reenvíos o respuestas a audios en el grupo:
        # los administradores deben usar /encolar, /agregar o /yttarea de forma explícita.
        @client.on(events.NewMessage(chats=entidad))
        async def detectar_nueva_meditacion(event):
            nonlocal ruta_meditacion, info_catalogo_hoy, cola_reproduccion, indice_pista_actual
            if event.out:
                return

            sender_id = event.sender_id
            texto_raw = (event.raw_text or "").strip()
            texto = texto_raw.upper()

            if not (BOT_ID and sender_id == BOT_ID):
                return
            if es_publicacion_o_clip_ignorado(texto_raw):
                return

            es_audio_adicional_bot = (
                "AUDIO ADICIONAL PREPARADO PARA SONAR" in texto
                or "ENCOLADO +30 MIN" in texto
            )
            if not es_audio_adicional_bot:
                return

            target_msg = event.message
            es_audio = False
            nombre_archivo = ""
            if target_msg.audio or target_msg.voice:
                es_audio = True
                nombre_archivo = getattr(target_msg.audio, "file_name", "") or getattr(target_msg.voice, "file_name", "") or ""
            elif target_msg.document and (
                (target_msg.document.mime_type and "audio" in target_msg.document.mime_type)
                or any(getattr(a, "file_name", "").lower().endswith((".mp3", ".m4a", ".ogg", ".wav")) for a in getattr(target_msg.document, "attributes", []))
            ):
                es_audio = True
                for a in getattr(target_msg.document, "attributes", []):
                    if getattr(a, "file_name", ""):
                        nombre_archivo = getattr(a, "file_name", "")

            if not es_audio or es_publicacion_o_clip_ignorado(texto_raw, nombre_archivo):
                return

            os.makedirs(CARPETA_MEDITACIONES, exist_ok=True)
            info_cat = identificar_audio_catalogo(texto_raw, nombre_archivo)
            if not info_cat and ("MARIO CARRILLO" in texto or "MARIO CARRILLO" in nombre_archivo.upper()):
                m_tit = re.search(r"«([^»]+)»", texto_raw)
                tit_m = m_tit.group(1).strip() if m_tit else nombre_archivo.replace(".mp3", "")
                info_cat = {
                    "numero": "",
                    "tipo": "MENSAJE",
                    "titulo": tit_m,
                    "maestro": "JESUS MARIO CARRILLO DURAN",
                    "es_mario": True,
                    "es_adicional": True,
                    "espera_post_meditacion_min": 30
                }

            if not cola_reproduccion:
                pista_3am_ini = await asyncio.to_thread(obtener_pista_oficial_3am)
                if pista_3am_ini:
                    cola_reproduccion.append(pista_3am_ini)
            tit_cand = (info_cat or {}).get("titulo") or nombre_archivo or f"Audio #{len(cola_reproduccion) + 1}"
            if any(
                it.get("msg_id_origen") == target_msg.id
                or (tit_cand and str(it.get("titulo", "")).strip().lower() == tit_cand.strip().lower())
                for it in cola_reproduccion
            ):
                return
            idx_nuevo = len(cola_reproduccion) + 1
            nombre_f = f"meditacion_hoy_{idx_nuevo}_{target_msg.id}.mp3"
            ruta = os.path.join(CARPETA_MEDITACIONES, nombre_f)
            await client.download_media(target_msg, file=ruta)

            if isinstance(info_cat, dict):
                info_cat["es_adicional"] = True
            item_cola = {
                "ruta": ruta,
                "info": info_cat,
                "titulo": tit_cand,
                "msg_id_origen": target_msg.id
            }
            cola_reproduccion.append(item_cola)

            if not reproduccion_iniciada and len(cola_reproduccion) > 0:
                ruta_meditacion = cola_reproduccion[0]["ruta"]
                info_catalogo_hoy = cola_reproduccion[0].get("info")

            if MEJORA_AUDIO:
                asyncio.create_task(preparar_audio_eq(ruta))

            guardar_cola_hoy(cola_reproduccion)
            asyncio.create_task(asyncio.to_thread(pre_generar_caratulas_cola, list(cola_reproduccion)))
            print("Audio adicional oficial del bot encolado para hoy:", ruta)
            await actualizar_panel_progreso(forzar=True)

        # Escuchar comando /soyadmin
        @client.on(events.NewMessage(chats=entidad, pattern=r'(?i)^/soyadmin'))
        async def cmd_soyadmin(event):
            uid = event.sender_id
            r = None
            try:
                es_admin = await es_admin_seguro(event)
                if es_admin:
                    if uid:
                        admin_ids.add(uid)
                        try:
                            input_peer = await client.get_input_entity(uid)
                            await client(EditGroupCallParticipantRequest(call=input_call, participant=input_peer, muted=False))
                        except Exception:
                            pass
                    r = await event.reply("✅ Listo. He verificado tu condición de administrador. Tu micrófono está libre.")
                else:
                    r = await event.reply("❌ Telegram indica que no eres administrador.")
            except Exception as e:
                r = await event.reply(f"⚠️ Error al verificar permisos: {e}")

            # Auto-eliminar comando y respuesta a los 5 segundos (Opción 2)
            async def auto_eliminar_soyadmin():
                await asyncio.sleep(5)
                a_borrar = [m for m in (event.id, getattr(r, 'id', None)) if m]
                try:
                    await client.delete_messages(entidad, a_borrar)
                except Exception:
                    pass
            lanzar_tarea(auto_eliminar_soyadmin())

        @client.on(events.NewMessage(chats=entidad))
        async def comandos_naturales_admin(event):
            sender = await event.get_sender()
            if not await es_admin_seguro(event, sender):
                return
            sender_id = getattr(sender, "id", None) or getattr(event, "sender_id", None)
            if hasattr(entidad, "id") and sender_id == entidad.id:
                return
            texto_raw = (event.raw_text or "").strip().lower()
            if not texto_raw or texto_raw.startswith("/"):
                return
            if any(texto_raw.startswith(p) for p in ("✅", "📢", "🕊️", "▶️", "🔍", "📋", "🧘", "🎙️", "ℹ️", "⚠️", "⛔", "[", "🔴", "⚪")):
                return

            if getattr(event, "message", None) and hasattr(event.message, "id"):
                ids_mensajes_efimeros.add(event.message.id)

            async def responder_nat(txt_resp, **kwargs):
                r = await event.reply(txt_resp, **kwargs)
                if r and hasattr(r, "id"):
                    ids_mensajes_efimeros.add(r.id)
                return r

            # Reproducir meditación por lenguaje natural de administración
            if any(p in texto_raw for p in ["reproducir meditacion", "reproducir meditación", "reproduce la meditacion", "reproduce la meditación", "poner meditacion", "poner meditación", "pon la meditacion", "pon la meditación", "iniciar meditacion", "iniciar meditación", "reproducir audio", "reproduce el audio"]):
                nonlocal ruta_meditacion, info_catalogo_hoy, cola_reproduccion, indice_pista_actual, ultimo_error_reproduccion, reproduciendo_meditacion, token_reproduccion
                cancelar_espera_post_meditacion()
                if not cola_reproduccion and (not ruta_meditacion or not os.path.exists(ruta_meditacion)):
                    ruta_meditacion, info_catalogo_hoy, cola_reproduccion = await buscar_audio_meditacion(client, entidad, admin_ids)
                else:
                    try:
                        await sincronizar_cola_con_render_y_grupo(client, entidad, cola_reproduccion)
                    except Exception:
                        pass
                while indice_pista_actual in pistas_completadas and indice_pista_actual + 1 < len(cola_reproduccion):
                    indice_pista_actual += 1
                if cola_reproduccion and indice_pista_actual >= len(cola_reproduccion):
                    indice_pista_actual = len(cola_reproduccion) - 1
                if tgcalls and (cola_reproduccion or (ruta_meditacion and os.path.exists(ruta_meditacion))):
                    ok = await reproducir_meditacion(indice_pista_actual)
                    if ok:
                        await responder_nat(f"▶️ Reproduciendo Pista #{indice_pista_actual + 1} en la sala de voz...")
                    else:
                        detalle = f"\n*(Detalle: {ultimo_error_reproduccion})*" if ultimo_error_reproduccion else ""
                        await responder_nat(f"❌ Error al iniciar la reproducción de la meditación.{detalle}")
                else:
                    await responder_nat("⚠️ No se encontró ningún archivo de meditación de tarea disponible.")
            # Pausar meditación
            elif any(p in texto_raw for p in ["pausar meditacion", "pausa la meditacion", "pausar meditación", "pausa la meditación", "pausar audio", "pausa el audio"]):
                if tgcalls:
                    try:
                        await tgcalls.pause(destino)
                        marcar_pausa()
                        await responder_nat("⏸️ Meditación pausada por instrucción de administración.")
                    except Exception as e:
                        await responder_nat(f"Nota al pausar: {e}")
            # Reanudar meditación
            elif any(p in texto_raw for p in ["reanudar meditacion", "continua la meditacion", "reanudar meditación", "continuar meditación", "seguir meditación", "reanudar audio", "seguir con el audio"]):
                if tgcalls:
                    try:
                        await tgcalls.resume(destino)
                        marcar_reanudacion()
                        await responder_nat("▶️ Meditación reanudada por instrucción de administración.")
                    except Exception as e:
                        await responder_nat(f"Nota al reanudar: {e}")
            # Detener meditación
            elif any(p in texto_raw for p in ["detener meditacion", "parar meditacion", "detener meditación", "parar meditación", "parar audio", "detener audio"]):
                cancelar_espera_post_meditacion()
                token_reproduccion += 1
                reproduciendo_meditacion = False
                eq_estado["cambiando"] = False
                if tgcalls:
                    try:
                        await tgcalls.leave_call(destino)
                    except Exception as e:
                        print("Nota al detener:", e)
                await desbloquear_todos_los_participantes()
                await reanudar_grabacion_automatica("nat_detener")
                await responder_nat("⏹️ Reproducción finalizada. Micrófonos restablecidos y desbloqueados.")
            # Siguiente audio en la cola de reproducción
            elif any(p in texto_raw for p in ["siguiente audio", "pasar al siguiente audio", "saltar audio", "siguiente meditacion", "siguiente meditación", "pasar audio"]):
                cancelar_espera_post_meditacion()
                try:
                    await sincronizar_cola_con_render_y_grupo(client, entidad, cola_reproduccion)
                except Exception:
                    pass
                if reproduciendo_meditacion:
                    pistas_completadas.add(indice_pista_actual)
                    target_idx = indice_pista_actual + 1
                else:
                    target_idx = indice_pista_actual + 1 if indice_pista_actual in pistas_completadas else indice_pista_actual
                    while target_idx in pistas_completadas and target_idx + 1 < len(cola_reproduccion):
                        target_idx += 1

                if target_idx < len(cola_reproduccion):
                    await responder_nat(f"⏭️ Saltando a la pista {target_idx + 1} de {len(cola_reproduccion)}...")
                    await reproducir_meditacion(target_idx)
                elif reproduciendo_meditacion:
                    token_reproduccion += 1
                    reproduciendo_meditacion = False
                    eq_estado["cambiando"] = False
                    if tgcalls:
                        await tgcalls.leave_call(destino)
                    await desbloquear_todos_los_participantes()
                    await reanudar_grabacion_automatica("nat_siguiente_fin")
                    await responder_nat("⏹️ Reproducción finalizada y micrófonos desbloqueados.")
                else:
                    await responder_nat("ℹ️ No hay más pistas pendientes en la cola de hoy.")
            # Desbloquear micrófonos / Abrir sala
            elif any(p in texto_raw for p in ["abrir microfonos", "abrir micrófonos", "desmutear a todos", "desbloquear microfonos", "desbloquear micrófonos", "abrir la sala", "liberar microfonos", "liberar micrófonos"]):
                reproduciendo_meditacion = False
                oracion_activa_hoy = False
                segundos_inactividad_mic.clear()
                avisados_auto_mute.clear()
                if tgcalls:
                    try:
                        await tgcalls.leave_call(destino)
                    except Exception:
                        pass
                await desbloquear_todos_los_participantes()
                await reanudar_grabacion_automatica("nat_abrir")
                try:
                    await client(ToggleGroupCallSettingsRequest(call=input_call, join_muted=False))
                except Exception:
                    pass
                await responder_nat("🔓 Micrófonos desbloqueados para todos los participantes. Modo meditación desactivado.")
                avisar_con_bot("🔓 **Micrófonos abiertos:** El candado de silencio ha sido retirado para todos los asistentes.", es_efimero=False)
            # Siguiente orador
            elif any(p in texto_raw for p in ["siguiente turno", "siguiente orador", "siguiente persona", "pasar al siguiente"]):
                if not cola_turnos:
                    await responder_nat("ℹ️ No hay participantes en espera en la lista de turnos.")
                else:
                    siguiente_u = cola_turnos.pop(0)
                    s_uid = siguiente_u["id"]
                    s_nom = siguiente_u["nombre"]
                    oradores_activos.add(s_uid)
                    segundos_inactividad_mic[s_uid] = 0
                    avisados_auto_mute.discard(s_uid)
                    await actualizar_mensaje_turnos(forzar_al_fondo=True)
                    await responder_nat(f"🎙️ **Turno de palabra:** ¡Adelante **{s_nom}**! Tu micrófono está listo.")
                    avisar_con_bot(f"🎙️ **Turno de palabra:** ¡Adelante **{s_nom}**! Por favor abre tu micrófono para compartir.", es_efimero=True)
                    if not reproduciendo_meditacion:
                        lanzar_tarea(anunciar_turno_por_voz(s_nom))
            # Apagar / ocultar el cartel de LISTA DE TURNOS EN VIVO
            elif any(p in texto_raw for p in [
                "apagar lista de turnos", "apaga la lista de turnos", "apagar turnos", "apaga los turnos",
                "ocultar lista de turnos", "oculta la lista de turnos", "ocultar turnos", "oculta los turnos",
                "desactivar lista de turnos", "desactiva la lista de turnos", "desactivar turnos", "quitar lista de turnos",
                "quita la lista de turnos", "borrar lista de turnos"
            ]):
                _, msg_est = await cambiar_estado_lista_turnos(False)
                await responder_nat(msg_est)
            # Activar / mostrar el cartel de LISTA DE TURNOS EN VIVO
            elif any(p in texto_raw for p in [
                "activar lista de turnos", "activa la lista de turnos", "activar turnos", "activa los turnos",
                "mostrar lista de turnos", "muestra la lista de turnos", "mostrar turnos", "muestra los turnos",
                "encender lista de turnos", "enciende la lista de turnos", "encender turnos", "poner lista de turnos"
            ]):
                _, msg_est = await cambiar_estado_lista_turnos(True)
                await responder_nat(msg_est)
            # Limpiar notificaciones y ventanas de la sala a petición del administrador
            elif any(p in texto_raw for p in [
                "notificaciones del robot",
                "notificaciones del bot",
                "ventanas del robot",
                "ventanas del bot",
                "limpia la sala de notificaciones",
                "limpiar la sala de notificaciones",
                "limpiar notificaciones",
                "limpia las notificaciones",
                "limpia la sala",
                "limpiar la sala",
                "limpiar sala",
                "borrar notificaciones",
                "borra las notificaciones",
                "borrar ventanas",
                "limpiar avisos",
            ]) or (
                any(v in texto_raw for v in ["limpia", "limpiar", "borra", "borrar"])
                and any(t in texto_raw for t in ["notificacion", "notificaciones", "ventana", "ventanas", "aviso", "avisos"])
                and "turno" not in texto_raw
            ):
                cant = len(ids_mensajes_efimeros)
                if cant > 0:
                    a_borrar = set(ids_mensajes_efimeros)
                    ids_mensajes_efimeros.clear()
                    r_aviso = await responder_nat(f"🧹 Limpiando {cant} notificaciones y ventanas temporales de la sala...")
                    await limpiar_mensajes_temporales(client, entidad, a_borrar)
                    if r_aviso and hasattr(r_aviso, "id"):
                        ids_mensajes_efimeros.discard(r_aviso.id)
                        await asyncio.sleep(4)
                        try:
                            await client.delete_messages(entidad, [r_aviso.id])
                        except Exception:
                            pass
                else:
                    await responder_nat("✨ La sala ya está limpia de notificaciones temporales.")

        segundos_totales = 0
        tiempo_limite_segundos = DURACION_MAXIMA_MINUTOS * 60
        consecutivos_vacio = 0
        consecutivos_menos_de_dos = 0
        cerrado_por_admin = False
        motivo_cierre = "tiempo_limite"
        hubo_caida_masiva_sala = False

        # 2. Bucle de Monitoreo en Vivo
        while segundos_totales < tiempo_limite_segundos:
            await asyncio.sleep(INTERVALO_SONDEO_SEGUNDOS)
            segundos_totales += INTERVALO_SONDEO_SEGUNDOS
            ahora = datetime.now(tz_col)

            # Control de hora para la Meditación Automática
            hora_col = ahora.hour
            min_col = ahora.minute

            # Alerta preventiva a las 8:15 PM si aún no se ha subido el audio
            if hora_col == 20 and min_col == 15 and not alerta_falta_audio_enviada:
                alerta_falta_audio_enviada = True
                if not cola_reproduccion and (not ruta_meditacion or not os.path.exists(ruta_meditacion)):
                    try:
                        ruta_meditacion, info_catalogo_hoy, cola_reproduccion = await buscar_audio_meditacion(client, entidad, admin_ids)
                    except Exception as e:
                        print("Nota re-buscando audio a las 8:15 PM:", e)
                if not cola_reproduccion and (not ruta_meditacion or not os.path.exists(ruta_meditacion)):
                    try:
                        await client.send_message(
                            "me",
                            "⚠️ **RECORDATORIO PREVENTIVO DE MEDITACIÓN (8:15 PM)**\n\n"
                            "Aún no se ha detectado el archivo de audio con `MEDITACION DE TAREA` en el grupo.\n"
                            "Por favor súbelo antes de las 8:30 PM para que inicie automáticamente a las 8:32 PM."
                        )
                    except Exception:
                        pass
                    avisar_con_bot("⚠️ **Aviso Administradores:** Aún no se ha publicado la `MEDITACION DE TAREA` de hoy. Recuerden subir el archivo .mp3 antes de las 8:30 PM.", es_efimero=True)

            # 8:28 PM: Inicio de los 3 Minutos de Oración en Silencio Comunitario
            if hora_col == 20 and min_col == 28 and not aviso_oracion_enviado:
                aviso_oracion_enviado = True
                oracion_activa_hoy = True

                # Pausar grabación para omitir los 3 min de oración
                if not grabacion_pausada and not grabacion_cancelada:
                    try:
                        cerrar_segmento_grabacion()
                        print("Grabación pausada para respetar el momento de oración y silencio sagrado.")
                    except Exception as e:
                        print("Nota pausando grabación en oración:", e)

                # Oración: Bloquear micrófonos exclusivamente a usuarios normales (los 7 administradores protegidos con voz libre)
                await bloquear_usuarios_normales_en_sala("oración")

                # Construir botones interactivos grandes para el anuncio
                bot_user = obtener_username_bot()
                link_sala = url_llamada or (f"https://t.me/{getattr(entidad, 'username', '')}" if getattr(entidad, "username", None) else "https://t.me")
                keyboard_oracion = {
                    "inline_keyboard": [
                        [{"text": "🕊️ ENTRAR A LA SALA DE VOZ (ORACIÓN) 🎧", "url": link_sala}],
                        [{"text": "📖 LEER GUÍA DE ORACIÓN DEL DÍA 🕊️", "url": f"https://t.me/{bot_user}?start=oracion" if bot_user else link_sala}],
                        [{"text": "🤫 SILENCIO SAGRADO EN CURSO (3 MIN)", "url": link_sala}],
                    ]
                }

                try:
                    await sincronizar_cola_con_render_y_grupo(client, entidad, cola_reproduccion)
                    if cola_reproduccion:
                        ruta_meditacion = cola_reproduccion[0]["ruta"]
                        info_catalogo_hoy = cola_reproduccion[0].get("info")
                except Exception as e_sync_28:
                    print("Nota sincronizando cola a las 8:28 PM:", e_sync_28)

                extra_med_txt = ""
                if info_catalogo_hoy:
                    extra_med_txt = f": {info_catalogo_hoy['tipo']} #{info_catalogo_hoy['numero']} - «{info_catalogo_hoy['titulo']}» ({info_catalogo_hoy['maestro']})"

                texto_oracion = (
                    "🕊️ **MOMENTO DE ORACIÓN EN SILENCIO (3 MINUTOS)** 🕊️\n"
                    "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
                    "Entramos en nuestro espacio de oración y recogimiento comunitario.\n\n"
                    "🤫 **POR FAVOR GUARDEN SILENCIO:**\n"
                    "Durante estos 3 minutos mantengan sus micrófonos apagados para honrar la concentración y paz de todos.\n\n"
                    "⏰ **Cronograma del momento:**\n"
                    "• **8:28 PM – 8:31 PM:** Oración y recogimiento en silencio (3 min).\n"
                    f"• **8:32 PM:** Inicio de la Meditación diaria{extra_med_txt}."
                )
                avisar_con_bot(texto_oracion, reply_markup=keyboard_oracion, es_efimero=True)

                # Emitir en vivo el anuncio de voz de Toby y el pitido inicial de oración en la sala de voz
                async def emitir_secuencia_oracion():
                    try:
                        print("🕊️ Emitiendo locución de Toby para la oración comunitaria (8:28 PM)...")
                        await emitir_anuncio_tts("¡ATENCIÓN! A continuación empieza el momento de oración y recogimiento en silencio por 3 minutos. GRACIAS.")
                        await asyncio.sleep(0.8)
                    except Exception as e_an:
                        print("Nota emitiendo anuncio de oración:", e_an)
                    pitido_ini = obtener_pitido_inicial_oracion()
                    if pitido_ini:
                        print("🔔 Emitiendo campana inicial de oración...")
                        await reproducir_audio_efimero(pitido_ini)

                lanzar_tarea(emitir_secuencia_oracion())

            # Salvaguarda: Fuera de la ventana 8:28 - 8:31 PM Colombia, la oración NUNCA debe estar activa
            if (hora_col > 20 or (hora_col == 20 and min_col >= 31) or (hora_col == 20 and min_col < 28) or hora_col < 20):
                if oracion_activa_hoy:
                    oracion_activa_hoy = False
                    print("🔓 Salvaguarda: oracion_activa_hoy desactivada automáticamente fuera de su horario (8:28-8:31 PM).")

            # 8:31 PM: Conclusión de los 3 minutos de oración y alerta 1 minuto antes de la meditación
            if hora_col == 20 and min_col >= 31 and not aviso_meditacion_enviado:
                aviso_meditacion_enviado = True
                oracion_activa_hoy = False
                if aviso_oracion_enviado and not aviso_espera_enviado:
                    aviso_espera_enviado = True

                    # Emitir en vivo el pitido final de oración concluyendo los 3 min
                    pitido_fin = obtener_pitido_final_oracion()
                    if pitido_fin:
                        await reproducir_audio_efimero(pitido_fin)

                    await desbloquear_todos_los_participantes()
                    prefijo = "✨ **Oración en silencio concluida.**\n\n"
                else:
                    prefijo = ""

                if not cola_reproduccion and (not ruta_meditacion or not os.path.exists(ruta_meditacion)):
                    try:
                        ruta_meditacion, info_catalogo_hoy, cola_reproduccion = await buscar_audio_meditacion(client, entidad, admin_ids)
                    except Exception as e:
                        print("Nota re-buscando audio a las 8:31 PM:", e)
                else:
                    try:
                        await sincronizar_cola_con_render_y_grupo(client, entidad, cola_reproduccion)
                        if cola_reproduccion:
                            ruta_meditacion = cola_reproduccion[0]["ruta"]
                            info_catalogo_hoy = cola_reproduccion[0].get("info")
                    except Exception as e_sync_31:
                        print("Nota sincronizando cola a las 8:31 PM:", e_sync_31)

                if cola_reproduccion or (ruta_meditacion and os.path.exists(ruta_meditacion)):
                    total_p = len(cola_reproduccion)
                    if total_p > 1:
                        lista_txt = "\n".join(
                            f"• {x.get('tipo', 'Audio').capitalize()} #{x.get('info', {}).get('numero', i+1)}: «{x.get('titulo', '')}»"
                            for i, x in enumerate(cola_reproduccion)
                        )
                        txt_alerta_med = (
                            f"{prefijo}🧘 **En 1 minuto (8:32 PM) dará inicio la sesión de meditación ({total_p} audios programados):**\n\n"
                            f"{lista_txt}\n\n"
                            "Los micrófonos han sido habilitados. Por favor tomen una postura cómoda y permanezcan en silencio."
                        )
                    elif info_catalogo_hoy:
                        txt_alerta_med = (
                            f"{prefijo}🧘 **En 1 minuto (8:32 PM) dará inicio la {info_catalogo_hoy['tipo'].lower()} diaria:**\n"
                            f"📌 **{info_catalogo_hoy['tipo']} #{info_catalogo_hoy['numero']}:** «{info_catalogo_hoy['titulo']}»\n"
                            f"👤 **Maestro:** {info_catalogo_hoy['maestro']}\n"
                            f"🗓️ **Grabación original:** {info_catalogo_hoy['fecha']}\n\n"
                            "Los micrófonos han sido habilitados. Por favor tomen una postura cómoda y permanezcan en silencio."
                        )
                    else:
                        txt_alerta_med = (
                            f"{prefijo}🧘 **En 1 minuto (8:32 PM) dará inicio la meditación diaria.**\n"
                            "Los micrófonos han sido habilitados. Por favor tomen una postura cómoda y permanezcan en silencio."
                        )
                    avisar_con_bot(txt_alerta_med, es_efimero=True)
                elif prefijo:
                    avisar_con_bot(f"{prefijo}Los micrófonos han sido habilitados para la comunidad.", es_efimero=True)
                    await reanudar_grabacion_automatica("fin_oracion_sin_meditacion")

            # 8:32 PM: Reproducción automática de la meditación
            if hora_col == 20 and min_col >= 32 and not reproduccion_iniciada:
                if not cola_reproduccion and (not ruta_meditacion or not os.path.exists(ruta_meditacion)):
                    try:
                        ruta_meditacion, info_catalogo_hoy, cola_reproduccion = await buscar_audio_meditacion(client, entidad, admin_ids)
                    except Exception as e:
                        print("Nota re-buscando audio a las 8:32 PM:", e)
                else:
                    try:
                        await sincronizar_cola_con_render_y_grupo(client, entidad, cola_reproduccion)
                        if cola_reproduccion:
                            ruta_meditacion = cola_reproduccion[0]["ruta"]
                            info_catalogo_hoy = cola_reproduccion[0].get("info")
                    except Exception as e_sync_32:
                        print("Nota sincronizando cola a las 8:32 PM:", e_sync_32)
                if cola_reproduccion or (ruta_meditacion and os.path.exists(ruta_meditacion)):
                    reproduccion_iniciada = True
                    await reproducir_meditacion(0)

            # Verificación constante de audios con hora específica programada (ej. /encolar 15 a las 9:15pm)
            if not reproduciendo_meditacion and cola_reproduccion:
                hora_actual_str = f"{hora_col:02d}:{min_col:02d}"
                for idx_p, item_p in enumerate(cola_reproduccion):
                    h_prog = item_p.get("hora_programada")
                    if h_prog and h_prog == hora_actual_str:
                        print(f"⏰ Disparando audio programado para las {h_prog} (pista #{idx_p + 1})")
                        reproduccion_iniciada = True
                        await reproducir_meditacion(idx_p)
                        break

            # Watchdog auto-reparador de grabación continua: garantiza grabar TODAS las intervenciones hasta cerrar la sala
            if (
                tgcalls
                and not grabacion_cancelada
                and not grabacion_pausada
                and not reproduciendo_meditacion
                and not oracion_activa_hoy
            ):
                ahora_wd_rec = time.time()
                if not grabador.get("fh"):
                    await reanudar_grabacion_automatica("watchdog_fh_cerrado")
                elif (
                    (ahora_wd_rec - grabador.get("ultimo_reassert", 0.0)) >= 45.0
                    and (ahora_wd_rec - grabador.get("ultimo_frame_ts", 0.0)) >= 45.0
                ):
                    try:
                        await reasegurar_record_stream("watchdog_sin_frames")
                    except Exception as e_wd_rec:
                        print("Nota reasegurando RecordStream en watchdog:", e_wd_rec)

            try:
                call_info = await client(GetGroupCallRequest(call=input_call, limit=100))
            except RPCError as e:
                print("Llamada finalizada por un administrador o cerrada externamente:", type(e).__name__, e)
                cerrado_por_admin = True
                motivo_cierre = "admin"
                break
            except Exception as e:
                print("Error de conexión al consultar llamada:", e)
                recuperado = False
                for intento in range(5):
                    await asyncio.sleep(3)
                    try:
                        if not client.is_connected():
                            await client.connect()
                        call_info = await client(GetGroupCallRequest(call=input_call, limit=100))
                        recuperado = True
                        break
                    except Exception as e_rec:
                        print(f"Reintentando reconexión con Telegram ({intento + 1}/5):", e_rec)
                if not recuperado:
                    print("No se pudo restablecer la conexión con Telegram.")
                    cerrado_por_admin = True
                    motivo_cierre = "admin"
                    break

            if not getattr(call_info, "call", None):
                print("La llamada ya no se encuentra activa en Telegram.")
                cerrado_por_admin = True
                motivo_cierre = "admin"
                break

            # Garantizar en tiempo real que join_muted nunca quede activo (evita que recién llegados entren en rojo)
            if getattr(call_info.call, "join_muted", False) and (time.monotonic() - ultimo_fix_join_muted) >= 10.0:
                ultimo_fix_join_muted = time.monotonic()
                try:
                    await client(ToggleGroupCallSettingsRequest(call=input_call, join_muted=False))
                    print("🔓 Salvaguarda en vivo: join_muted=True detectado en Telegram -> restablecido a join_muted=False.")
                except Exception as e_jm_live:
                    print("Nota restableciendo join_muted=False en vivo:", e_jm_live)

            # Cada 10 ciclos (~3 min), verificar el estado de la llamada en el chat
            if (segundos_totales // INTERVALO_SONDEO_SEGUNDOS) % 10 == 0:
                try:
                    fc = await obtener_full_chat(client, entidad)
                    if not fc or not fc.call or getattr(fc.call, "id", None) != getattr(input_call, "id", None):
                        print("El chat de voz fue finalizado por un administrador.")
                        cerrado_por_admin = True
                        motivo_cierre = "admin"
                        break
                except Exception as e:
                    print("Nota verificando chat:", e)

            # Actualizar diccionario de usuarios y chats devueltos en la llamada actual
            for u in getattr(call_info, "users", []):
                users_cache[u.id] = u
            for c in getattr(call_info, "chats", []):
                chats_cache[c.id] = c

            p_count_servidor = getattr(getattr(call_info, "call", None), "participants_count", 0)
            offset_disp = getattr(call_info, "participants_next_offset", "")

            # Sondeo periódico de la lista completa de participantes (cada ~6s o si faltan según Telegram)
            debe_refrescar_completo = (
                segundos_totales <= INTERVALO_SONDEO_SEGUNDOS
                or (segundos_totales // INTERVALO_SONDEO_SEGUNDOS) % 3 == 0
                or bool(offset_disp)
                or p_count_servidor > len(participantes_conectados)
            )

            if debe_refrescar_completo:
                parts_completos, users_nuevos, chats_nuevos = await obtener_todos_participantes_llamada(client, input_call)
                users_cache.update(users_nuevos)
                chats_cache.update(chats_nuevos)
                uids_en_servidor = set()
                for p in parts_completos:
                    if getattr(p, "left", False):
                        continue
                    p_uid = getattr(p.peer, "user_id", None) or getattr(p.peer, "channel_id", None) or getattr(p.peer, "chat_id", None)
                    if not p_uid:
                        continue
                    uids_en_servidor.add(p_uid)
                    if p_uid not in participantes:
                        u_obj = users_cache.get(p_uid)
                        c_obj = chats_cache.get(p_uid)
                        nombre_part = f"{u_obj.first_name or ''} {u_obj.last_name or ''}".strip() if u_obj else (getattr(c_obj, "title", "Usuario") if c_obj else "Usuario")
                        username_part = getattr(u_obj, "username", "") or getattr(c_obj, "username", "") or ""
                        f_ent = p.date.astimezone(tz_col) if getattr(p, "date", None) else ahora
                        participantes[p_uid] = {
                            "id": p_uid,
                            "nombre": nombre_part,
                            "username": username_part,
                            "primera_entrada": f_ent,
                            "ultima_salida": ahora,
                            "segundos_acumulados": 0.0,
                            "segundos_hablando": 0.0,
                            "activo_ahora": True,
                            "ultimo_check": ahora,
                            "reconexiones": 0,
                            "hablo": False,
                            "orden_llegada": len(participantes) + 1,
                            "meditacion_completada": reproduciendo_meditacion,
                        }
                        print(f"👥 Participante registrado en sala: {nombre_part} ({p_uid}) | Total registrados: {len(participantes)}")
                    else:
                        part = participantes[p_uid]
                        if not part["activo_ahora"]:
                            part["reconexiones"] += 1
                            part["activo_ahora"] = True
                            part["ultimo_check"] = ahora
                    if await _desbloquear_si_en_rojo(p, p_uid, users_nuevos, chats_nuevos, cooldown_seg=15.0):
                        print(f"🔓 Micrófono liberado automáticamente para participante bloqueado ({p_uid}).")

                # Marcar desconectados si ya no figuran en la llamada de Telegram
                total_activos_previos = len(participantes_conectados)
                desconectados_este_tick = 0
                for p_uid in list(participantes_conectados):
                    if p_uid not in uids_en_servidor:
                        desconectados_este_tick += 1
                        if p_uid in participantes and participantes[p_uid]["activo_ahora"]:
                            participantes[p_uid]["activo_ahora"] = False
                            participantes[p_uid]["ultima_salida"] = ahora

                if total_activos_previos >= 4 and desconectados_este_tick >= max(3, int(total_activos_previos * 0.6)):
                    hubo_caida_masiva_sala = True
                    print("⚠️ Detección de caída masiva o parpadeo general en la sala de Telegram.")

                participantes_conectados = uids_en_servidor

            # Mantener input_call permanentemente fresco en la caché de PyTgCalls
            if tgcalls and hasattr(tgcalls, "_app") and hasattr(tgcalls._app, "_bind_client") and hasattr(tgcalls._app._bind_client, "_cache"):
                try:
                    tgcalls._app._bind_client._cache.set_cache(destino, input_call)
                    if isinstance(destino, int):
                        tgcalls._app._bind_client._cache.set_cache(abs(destino), input_call)
                except Exception:
                    pass

            activos_en_tick = set()
            hubo_cambio_turnos = False

            # Monitoreo de oradores activos y moderación en el tick actual (2s)
            for p in getattr(call_info, "participants", []):
                if getattr(p, "left", False):
                    continue
                uid = getattr(p.peer, "user_id", None) or getattr(p.peer, "channel_id", None) or getattr(p.peer, "chat_id", None)
                if not uid:
                    continue

                activos_en_tick.add(uid)
                participantes_conectados.add(uid)
                u = users_cache.get(uid)
                c = chats_cache.get(uid)
                nombre = f"{u.first_name or ''} {u.last_name or ''}".strip() if u else (getattr(c, "title", "Usuario") if c else "Usuario")
                username = getattr(u, "username", "") or getattr(c, "username", "") or ""

                if uid not in participantes:
                    f_ent = p.date.astimezone(tz_col) if getattr(p, "date", None) else ahora
                    participantes[uid] = {
                        "id": uid,
                        "nombre": nombre,
                        "username": username,
                        "primera_entrada": f_ent,
                        "ultima_salida": ahora,
                        "segundos_acumulados": 0.0,
                        "segundos_hablando": 0.0,
                        "activo_ahora": True,
                        "ultimo_check": ahora,
                        "reconexiones": 0,
                        "hablo": False,
                        "orden_llegada": len(participantes) + 1,
                        "meditacion_completada": reproduciendo_meditacion,
                    }

                # Detección de micrófono y estado de silencio
                hablo_ahora = False
                if getattr(p, "active_date", None):
                    hablo_ahora = True
                elif getattr(p, "muted", True) is False and getattr(p, "volume", 0) and getattr(p, "volume", 0) > 0:
                    hablo_ahora = True

                if hablo_ahora:
                    participantes[uid]["hablo"] = True
                    participantes[uid]["segundos_hablando"] = participantes[uid].get("segundos_hablando", 0.0) + INTERVALO_SONDEO_SEGUNDOS

                p_muted = getattr(p, "muted", True)

                # Detección de mano levantada nativa en Telegram (✋ raise_hand_rating != 0)
                raise_hand = getattr(p, "raise_hand_rating", 0)
                if raise_hand and uid not in admin_ids and lista_turnos_activa:
                    if not any(t["id"] == uid for t in cola_turnos) and uid not in oradores_activos:
                        cola_turnos.append({"id": uid, "nombre": nombre, "username": username})
                        print(f"⏳ {nombre} levantó la mano en Telegram y fue añadido a la lista de turnos.")
                        hubo_cambio_turnos = True

                # Moderación de micrófonos en vivo: clasificación de administradores por MÚLTIPLES señales
                es_adm = es_participante_admin(uid, nombre, p.peer)
                if not es_adm and uid not in checked_admins_cache:
                    checked_admins_cache.add(uid)
                    try:
                        perm = await client.get_permissions(entidad, uid)
                        if getattr(perm, 'is_admin', False) or getattr(perm, 'is_creator', False) or getattr(perm, 'manage_call', False):
                            admin_ids.add(uid)
                            es_adm = True
                            print(f"👑 Administrador detectado por permisos de Telegram: {nombre} ({uid}).")
                    except Exception:
                        checked_admins_cache.discard(uid)

                if uid == me.id and reproduciendo_meditacion and p_muted:
                    # Si es la cuenta del bot reproduciendo meditación y Telegram lo silencia, restaurarlo
                    try:
                        from telethon.tl.types import InputPeerSelf
                        await client(EditGroupCallParticipantRequest(call=input_call, participant=InputPeerSelf(), muted=False))
                        if tgcalls:
                            await tgcalls.unmute(destino)
                    except Exception:
                        pass

                # Micrófonos libres durante oración y meditación: si alguien entra bloqueado en rojo, liberarlo automáticamente.
                if await _desbloquear_si_en_rojo(p, uid, cooldown_seg=15.0):
                    print(f"🔓 Micrófono liberado automáticamente para recién llegado/bloqueado {nombre} ({uid}).")

                # Registro de oradores activos para lista de turnos y métricas de participación
                if not p_muted:
                    if uid not in oradores_activos:
                        oradores_activos.add(uid)
                        hubo_cambio_turnos = True
                else:
                    if uid in oradores_activos:
                        oradores_activos.discard(uid)
                        hubo_cambio_turnos = True


            # Acumular segundos para TODOS los participantes conectados (oyentes y oradores)
            for uid in list(participantes_conectados):
                if uid in participantes:
                    part = participantes[uid]
                    if not part["activo_ahora"]:
                        part["reconexiones"] += 1
                        part["activo_ahora"] = True
                        part["ultimo_check"] = ahora
                    else:
                        delta = (ahora - part["ultimo_check"]).total_seconds()
                        part["segundos_acumulados"] += max(0.0, delta)
                        part["ultimo_check"] = ahora
                        part["ultima_salida"] = ahora
                    if reproduciendo_meditacion:
                        part["meditacion_completada"] = True

            if hubo_cambio_turnos:
                await actualizar_mensaje_turnos(forzar_al_fondo=True)

            # Reglas de Auto-Cierre inteligente:
            num_activos = len(participantes_conectados)
            minutos_transcurridos = segundos_totales // 60

            # Actualización del mensaje fijado dinámico cada ~5 min
            if msg_fijado and (segundos_totales // INTERVALO_SONDEO_SEGUNDOS) % 15 == 0:
                if reproduciendo_meditacion:
                    if info_catalogo_hoy:
                        fase = f"🧘 {info_catalogo_hoy['tipo']} #{info_catalogo_hoy['numero']}: «{info_catalogo_hoy['titulo']}» en curso..."
                    else:
                        fase = "🧘 Meditación diaria en curso..."
                elif reproduccion_iniciada:
                    fase = "🎙️ Ronda de preguntas y compartir"
                elif aviso_espera_enviado and not reproduccion_iniciada:
                    fase = "🧘 Preparación para la meditación (8:32 PM)"
                elif aviso_oracion_enviado and not aviso_espera_enviado:
                    fase = "🕊️ Momento de Oración en Silencio (3 min)"
                else:
                    fase = "💬 Charla inicial y bienvenida"

                txt_med_status = "Reproducida" if reproduccion_iniciada else "8:32 PM"
                if info_catalogo_hoy:
                    txt_med_status += f" ({info_catalogo_hoy['tipo']} #{info_catalogo_hoy['numero']})"

                nuevo_texto_fijado = (
                    "🎙️ **ESTADO DE LA SALA EN VIVO**\n"
                    "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
                    f"📅 Fecha: {fecha_hoy} | ⏰ En vivo desde: {inicio_llamada.strftime('%I:%M %p')}\n"
                    f"👥 **Conectados ahora:** {num_activos} personas\n"
                    f"⏳ **Fase actual:** {fase}\n"
                    f"🧘 **Meditación:** {txt_med_status}\n\n"
                    "🟢 Entra al chat de voz tocando el botón del anuncio principal."
                )
                try:
                    await client.edit_message(entidad, msg_fijado, nuevo_texto_fijado)
                except Exception:
                    pass

            # Regla 1: Sala completamente vacía durante 2 min continuos (tras primeros 5 min)
            if minutos_transcurridos >= 5:
                if num_activos == 0:
                    consecutivos_vacio += 1
                    if consecutivos_vacio >= (120 // INTERVALO_SONDEO_SEGUNDOS):
                        print(f"Auto-cierre: Sala vacía durante 2 min continuos tras {minutos_transcurridos} min.")
                        motivo_cierre = "sala_vacia"
                        break
                else:
                    consecutivos_vacio = 0

            # Regla 2: Menos de 2 personas conectadas durante 3 min continuos (tras 45 min)
            if minutos_transcurridos >= AUTO_CIERRE_ESPERA_MINUTOS:
                if num_activos < AUTO_CIERRE_MIN_USUARIOS:
                    consecutivos_menos_de_dos += 1
                    if consecutivos_menos_de_dos >= (180 // INTERVALO_SONDEO_SEGUNDOS):
                        print(f"Auto-cierre: Menos de {AUTO_CIERRE_MIN_USUARIOS} usuarios tras {minutos_transcurridos} min.")
                        motivo_cierre = "pocos_usuarios"
                        break
                else:
                    consecutivos_menos_de_dos = 0

        # Desfijar mensaje dinámico y actualizar ventanas informativas al terminar la llamada
        if msg_fijado:
            try:
                await client.unpin_message(entidad, msg_fijado)
            except Exception:
                pass
            try:
                texto_concluido = (
                    "🎙️ **SALA DE VOZ CONCLUIDA**\n"
                    "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
                    f"📅 Fecha: {fecha_hoy} | ⏰ Fin: {datetime.now(tz_col).strftime('%I:%M %p')}\n"
                    "✨ Gracias a todos por su participación en la sesión diaria."
                )
                await client.edit_message(entidad, msg_fijado, texto_concluido)
            except Exception:
                pass
            if hasattr(msg_fijado, "id"):
                ids_mensajes_efimeros.discard(msg_fijado.id)

        if msg_turnos:
            try:
                await client.delete_messages(entidad, msg_turnos)
            except Exception:
                pass
            if hasattr(msg_turnos, "id"):
                ids_mensajes_efimeros.discard(msg_turnos.id)

        # 3. Finalización y Consolidación de Asistencia
        fin_llamada = datetime.now(tz_col)
        duracion_reunion_minutos = max(1, int(round((fin_llamada - inicio_llamada).total_seconds() / 60)))

        for uid, part in participantes.items():
            if part["activo_ahora"]:
                delta = (fin_llamada - part["ultimo_check"]).total_seconds()
                part["segundos_acumulados"] += max(0.0, delta)
                part["ultima_salida"] = fin_llamada
                part["activo_ahora"] = False

        # Desconectar reproductor de PyTgCalls, cancelar esperas de cola y cerrar sala
        cancelar_espera_post_meditacion()
        token_reproduccion += 1
        reproduciendo_meditacion = False
        eq_estado["cambiando"] = False
        if tarea_panel_progreso and not tarea_panel_progreso.done():
            tarea_panel_progreso.cancel()
        try:
            await cerrar_pantalla_emision_video()
        except Exception:
            pass
        if tgcalls:
            try:
                await tgcalls.leave_call(destino)
                await asyncio.sleep(2)
            except Exception:
                pass

        if not cerrado_por_admin:
            try:
                await client(DiscardGroupCallRequest(call=input_call))
                print("Chat de voz cerrado automáticamente por el bot al terminar la sesión.")
            except Exception as e:
                print("Nota al cerrar llamada:", e)

        # 4. Procesamiento de Puntos, Medallas, Meditación y Temporada Mensual
        db_puntos = cargar_puntos()
        mes_actual = inicio_llamada.strftime("%Y-%m")

        if db_puntos.get("mes_actual") != mes_actual:
            db_puntos["mes_actual"] = mes_actual
            db_puntos["total_llamadas_mes"] = 0
            for u in db_puntos.get("usuarios", {}).values():
                u["puntos_mes"] = 0
                u["asistencias_mes"] = 0
                u["minutos_mes"] = 0
                u["meditaciones_mes"] = 0

        db_puntos["total_llamadas_mes"] = db_puntos.get("total_llamadas_mes", 0) + 1
        total_llamadas_mes = db_puntos["total_llamadas_mes"]

        usuarios_db = db_puntos.setdefault("usuarios", {})

        # Purgar administradores de la base de datos de puntos
        for aid in admin_ids:
            usuarios_db.pop(str(aid), None)

        # Filtrar solo participantes de la comunidad (excluir administradores para el podio de 9 puestos)
        participantes_comunidad = [p for p in participantes.values() if p["id"] not in admin_ids]
        podio_puntuales = sorted(participantes_comunidad, key=lambda x: x["primera_entrada"])[:9]
        ids_podio = {p["id"] for p in podio_puntuales}

        asistentes_validos = []
        visitas_fugaces = []

        for uid, part in participantes.items():
            mins = int(round(part["segundos_acumulados"] / 60))
            part["minutos"] = mins
            pct = int(round((part["segundos_acumulados"] / (duracion_reunion_minutos * 60)) * 100))
            part["porcentaje"] = min(100, pct)

            # Si es administrador, no gana puntos ni entra al ranking
            if uid in admin_ids:
                part["pts_hoy"] = 0
                part["pts_mes"] = 0
                part["pts_totales"] = 0
                part["racha"] = 0
                part["rango"] = "👑 Admin"
                part["nuevas_medallas"] = []
                part["desglose"] = "👑 Moderador / Admin (Exento de puntos)"
                if mins >= MIN_MINUTOS_ASISTENCIA:
                    asistentes_validos.append(part)
                else:
                    visitas_fugaces.append(part)
                continue

            if mins >= MIN_MINUTOS_ASISTENCIA:
                minutos_desde_inicio = (part["primera_entrada"] - inicio_llamada).total_seconds() / 60
                pts_puntualidad = 25 if minutos_desde_inicio <= 5 else (15 if minutos_desde_inicio <= 10 else 5)
                pts_permanencia = 50 if pct >= 80 else (35 if mins >= 45 else (20 if mins >= 20 else 10))
                pts_voz = 20 if part["hablo"] else 0
                pts_meditacion = 30 if part.get("meditacion_completada") else 0

                str_uid = str(uid)
                u_data = usuarios_db.get(str_uid, {
                    "id": uid,
                    "nombre": part["nombre"],
                    "username": part["username"],
                    "puntos_mes": 0,
                    "puntos_totales": 0,
                    "racha_actual": 0,
                    "mejor_racha": 0,
                    "racha_podio": 0,
                    "racha_voz": 0,
                    "asistencias_mes": 0,
                    "asistencias_totales": 0,
                    "minutos_mes": 0,
                    "minutos_totales": 0,
                    "meditaciones_mes": 0,
                    "meditaciones_totales": 0,
                    "medallas": [],
                    "ultima_fecha": "",
                })

                ultima_f = u_data.get("ultima_fecha", "")
                racha = u_data.get("racha_actual", 0)
                if ultima_f == fecha_ayer:
                    racha += 1
                    pts_racha = min(racha * 5, 25)
                elif ultima_f == fecha_hoy:
                    pts_racha = 0
                else:
                    racha = 1
                    pts_racha = 0

                if uid in ids_podio:
                    u_data["racha_podio"] = u_data.get("racha_podio", 0) + 1
                else:
                    u_data["racha_podio"] = 0

                if part["hablo"]:
                    u_data["racha_voz"] = u_data.get("racha_voz", 0) + 1
                else:
                    u_data["racha_voz"] = 0

                medallas_set = set(u_data.get("medallas", []))
                nuevas_medallas = []

                if u_data["racha_podio"] >= 5 and "🛡️ Puntualidad de Hierro" not in medallas_set:
                    medallas_set.add("🛡️ Puntualidad de Hierro")
                    nuevas_medallas.append("🛡️ Puntualidad de Hierro")

                if u_data["racha_voz"] >= 7 and "🎙️ Voz de la Comunidad" not in medallas_set:
                    medallas_set.add("🎙️ Voz de la Comunidad")
                    nuevas_medallas.append("🎙️ Voz de la Comunidad")

                asistencias_mes_actual = u_data.get("asistencias_mes", 0) + 1
                if total_llamadas_mes >= 10 and (asistencias_mes_actual / total_llamadas_mes) >= 0.90:
                    if "👑 Centinela" not in medallas_set:
                        medallas_set.add("👑 Centinela")
                        nuevas_medallas.append("👑 Centinela")

                # Medalla especial: Mente Serena (10 meditaciones en el mes)
                if part.get("meditacion_completada"):
                    u_data["meditaciones_mes"] = u_data.get("meditaciones_mes", 0) + 1
                    u_data["meditaciones_totales"] = u_data.get("meditaciones_totales", 0) + 1
                    if u_data["meditaciones_mes"] >= 10 and "🧘 Mente Serena" not in medallas_set:
                        medallas_set.add("🧘 Mente Serena")
                        nuevas_medallas.append("🧘 Mente Serena")

                u_data["medallas"] = list(medallas_set)

                total_hoy = pts_puntualidad + pts_permanencia + pts_voz + pts_racha + pts_meditacion

                u_data["nombre"] = part["nombre"]
                u_data["username"] = part["username"]
                u_data["puntos_mes"] = u_data.get("puntos_mes", 0) + total_hoy
                u_data["puntos_totales"] = u_data.get("puntos_totales", 0) + total_hoy
                u_data["racha_actual"] = racha
                u_data["mejor_racha"] = max(u_data.get("mejor_racha", 0), racha)
                u_data["ultima_fecha"] = fecha_hoy
                u_data["asistencias_mes"] = asistencias_mes_actual
                u_data["asistencias_totales"] = u_data.get("asistencias_totales", 0) + 1
                u_data["minutos_mes"] = u_data.get("minutos_mes", 0) + mins
                u_data["minutos_totales"] = u_data.get("minutos_totales", 0) + mins
                usuarios_db[str_uid] = u_data

                part["pts_hoy"] = total_hoy
                part["pts_mes"] = u_data["puntos_mes"]
                part["pts_totales"] = u_data["puntos_totales"]
                part["racha"] = racha
                part["rango"] = obtener_rango(u_data["puntos_totales"])
                part["nuevas_medallas"] = nuevas_medallas
                part["desglose"] = (
                    f"⏰ Puntual +{pts_puntualidad} | "
                    f"🌟 Perm +{pts_permanencia}"
                    + (f" | 🎙️ Voz +{pts_voz}" if pts_voz else "")
                    + (f" | 🧘 Medit +{pts_meditacion}" if pts_meditacion else "")
                    + (f" | 🔥 Racha +{pts_racha}" if pts_racha else "")
                )
                asistentes_validos.append(part)
            else:
                visitas_fugaces.append(part)

        db_puntos["actualizado"] = fecha_hoy
        guardar_puntos(db_puntos)

        # 5. Generar Archivo CSV
        os.makedirs(CARPETA_ASISTENCIAS, exist_ok=True)
        ruta_csv = os.path.join(CARPETA_ASISTENCIAS, f"asistencia_{fecha_hoy}.csv")
        with open(ruta_csv, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow([
                "ID", "Nombre", "Usuario", "Entrada", "Salida", "Minutos",
                "% Reunion", "Hablo", "Minutos Voz", "Meditacion", "Reconexiones", "Puntos Hoy",
                "Puntos Mes", "Puntos Totales", "Rango", "Medallas"
            ])
            for part in asistentes_validos:
                u_info = usuarios_db.get(str(part["id"]), {})
                mins_voz = round(part.get("segundos_hablando", 0.0) / 60.0, 1)
                writer.writerow([
                    part["id"], part["nombre"], f"@{part['username']}" if part["username"] else "",
                    part["primera_entrada"].strftime("%I:%M:%S %p"),
                    part["ultima_salida"].strftime("%I:%M:%S %p"),
                    part["minutos"], f"{part['porcentaje']}%",
                    "Si" if part["hablo"] else "No",
                    mins_voz,
                    "Si" if part.get("meditacion_completada") else "No",
                    part["reconexiones"],
                    part.get("pts_hoy", 0), part.get("pts_mes", 0),
                    part.get("pts_totales", 0), part.get("rango", ""),
                    " / ".join(u_info.get("medallas", []))
                ])
            for part in visitas_fugaces:
                mins_voz = round(part.get("segundos_hablando", 0.0) / 60.0, 1)
                writer.writerow([
                    part["id"], part["nombre"], f"@{part['username']}" if part["username"] else "",
                    part["primera_entrada"].strftime("%I:%M:%S %p"),
                    part["ultima_salida"].strftime("%I:%M:%S %p"),
                    part["minutos"], f"{part['porcentaje']}%",
                    "Si" if part["hablo"] else "No",
                    mins_voz,
                    "No", part["reconexiones"],
                    0, 0, usuarios_db.get(str(part["id"]), {}).get("puntos_totales", 0), "Visita Fugaz", ""
                ])

        # 6. Construir y Enviar Reportes
        asistentes_validos.sort(key=lambda x: x.get("pts_hoy", 0), reverse=True)
        ranking_mes = sorted([u for u in usuarios_db.values() if int(u.get("id", 0)) not in admin_ids], key=lambda x: x.get("puntos_mes", 0), reverse=True)[:5]
        es_fin_de_mes = (inicio_llamada + timedelta(days=1)).month != inicio_llamada.month

        total_asistentes_sala = len(participantes)
        total_validos = len(asistentes_validos)
        txt_asistentes_pub = plural_personas(total_asistentes_sala)
        if total_validos < total_asistentes_sala:
            txt_asistentes_pub += f" ({total_validos} con permanencia completa)"

        lineas_pub = [
            "📊 **REPORTE DE ASISTENCIA Y PUNTOS — LLAMADA DIARIA**",
            f"🗓️ Fecha: {inicio_llamada.strftime('%d/%m/%Y')}",
            f"⏱️ Duración: {duracion_reunion_minutos} min | 👥 Asistentes: {txt_asistentes_pub}\n",
            "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬",
            "🏆 **PODIO DE PUNTUALIDAD (TOP 9):**",
        ]
        simbolos_podio = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣"]
        if podio_puntuales:
            for idx, p in enumerate(podio_puntuales):
                tag = f"(@{p['username']})" if p["username"] else ""
                lineas_pub.append(f"{simbolos_podio[idx]} **{p['nombre']}** {tag} — {p['primera_entrada'].strftime('%I:%M:%S %p')}")
        else:
            lineas_pub.append("No se registraron participantes de la comunidad hoy.")

        lineas_pub.append("\n▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬")
        lineas_pub.append("🌟 **PUNTOS GANADOS HOY:**")
        puntos_comunidad = [p for p in asistentes_validos if p["id"] not in admin_ids and p.get("pts_hoy", 0) > 0]
        if puntos_comunidad:
            for p in puntos_comunidad:
                tag = f"(@{p['username']})" if p["username"] else ""
                icono_voz = "🎙️" if p["hablo"] else "🎧"
                estrella = "â­ " if p["porcentaje"] >= 80 else "• "
                aviso_medalla = f"\n   🎉 ¡Nueva medalla: {', '.join(p['nuevas_medallas'])}!" if p.get("nuevas_medallas") else ""
                lineas_pub.append(
                    f"{estrella}**{p['nombre']}** {tag} âž” **+{p['pts_hoy']} pts** {icono_voz}\n"
                    f"   [{p['desglose']}] — Racha: 🔥 {p['racha']} días ({p['rango']}){aviso_medalla}"
                )
        else:
            lineas_pub.append("No se registraron asistencias comunitarias que sumaran puntos hoy.")

        if es_fin_de_mes:
            lineas_pub.append("\n▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬")
            lineas_pub.append("👑 **🏆 CUADRO DE HONOR — CAMPEONES DEL MES 🏆** 👑")
            campeones_mes = sorted([u for u in usuarios_db.values() if int(u.get("id", 0)) not in admin_ids], key=lambda x: x.get("puntos_mes", 0), reverse=True)[:3]
            titulos = ["🥇 CAMPEÓN DEL MES", "🥈 SUBCAMPEÓN", "🥉 TERCER PUESTO"]
            for idx, c in enumerate(campeones_mes):
                lineas_pub.append(f"{titulos[idx]}: **{c['nombre']}** con {c.get('puntos_mes', 0)} pts")
            lineas_pub.append("✨ ¡Felicitaciones a los ganadores de la temporada!")

        lineas_pub.append("\n▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬")
        lineas_pub.append("🏆 **TOP 5 DEL MES (TABLA GENERAL):**")
        for i, u in enumerate(ranking_mes, start=1):
            meds = " ".join([m.split()[0] for m in u.get("medallas", [])])
            lineas_pub.append(f"{i}. {obtener_rango(u.get('puntos_totales', 0))} **{u['nombre']}** — {u.get('puntos_mes', 0)} pts {meds}".strip())

        lineas_pub.append("\n🎙️ = Participó hablando  |  🎧 = Oyente | 🧘 = Meditación")
        lineas_pub.append("💡 Comandos disponibles: `/puntos` | `/ranking` | `/reglas` | `/meditacion`")
        lineas_pub.append("¡Gracias a todos por participar! Nos vemos mañana a las 7:56 PM.")

        # Podio de puntualidad / gamificación desactivado por preferencia del dueño
        ruta_img_podio = None

        # Reporte de asistencia y puntos omitido del grupo público
        reporte_publico = "\n".join(lineas_pub)

        # ── ENVÍOS A USUARIOS Y ADMINISTRADORES DESACTIVADOS ──
        # Por directriz de administración, NO se envían resúmenes individuales,
        # auditorías de conexión ni audios a usuarios normales ni a administradores.
        # Todos los reportes, actas, podio y audios se entregan exclusivamente al Dueño.

        # Reporte Privado para el Dueño
        med_detalle = 'Sí' if meditacion_activa_hoy else 'No'
        if meditacion_activa_hoy and info_catalogo_hoy:
            med_detalle += f" ({info_catalogo_hoy['tipo']} #{info_catalogo_hoy['numero']}: «{info_catalogo_hoy['titulo']}» | Maestro: {info_catalogo_hoy['maestro']} | Grabado: {info_catalogo_hoy['fecha']})"

        import html as _html_escape

        encabezado_priv = "\n".join([
            "🔐 <b>REPORTE ADMINISTRATIVO DETALLADO (SOLO DUEÑO)</b>",
            f"📅 Fecha: {_html_escape.escape(str(fecha_hoy))} | ⏰ {inicio_llamada.strftime('%I:%M:%S %p')} – {fin_llamada.strftime('%I:%M:%S %p')}",
            f"⏱️ Duración total: {duracion_reunion_minutos} minutos (Motivo cierre: {_html_escape.escape(str(motivo_cierre))})",
            f"🧘 Meditación/Mensaje reproducido: {_html_escape.escape(str(med_detalle))}",
            f"👥 Total que entraron: {len(participantes)} | ✅ Válidos: {len(asistentes_validos)} | ⚠️ Fugaces: {len(visitas_fugaces)}",
        ])

        detalle_lineas = ["📋 DESGLOSE INDIVIDUAL DE ASISTENTES (toca para expandir):"]
        for i, p in enumerate(asistentes_validos, start=1):
            tag = f"@{p['username']}" if p['username'] else "Sin alias"
            seg_hablo = p.get("segundos_hablando", 0.0)
            if seg_hablo >= 60:
                mic = f"🎙️ Habló {round(seg_hablo / 60.0, 1)} min"
            elif seg_hablo > 0:
                mic = f"🎙️ Habló {max(1, round(seg_hablo))}s"
            else:
                mic = "🎧 Solo oyente"
            med_txt = " | 🧘 Asistió a meditación" if p.get("meditacion_completada") else ""
            u_info = usuarios_db.get(str(p["id"]), {})
            meds_txt = ", ".join(u_info.get("medallas", [])) or "Ninguna"
            if p.get("reconexiones", 0) >= 2:
                caidas_tag = " [⚠️ Celular/Red del usuario]" if not hubo_caida_masiva_sala else " [⚡ Telegram global]"
            elif p.get("reconexiones", 0) == 1:
                caidas_tag = " [Estable]"
            else:
                caidas_tag = " [100% fluido]"
            detalle_lineas.append(
                f"{i}. {p['nombre']} (ID: {p['id']} | {tag})\n"
                f"   • Conexión: {p['primera_entrada'].strftime('%I:%M:%S %p')} ➔ {p['ultima_salida'].strftime('%I:%M:%S %p')}\n"
                f"   • Permanencia: {p['minutos']} min ({p['porcentaje']}%) | Caídas: {p['reconexiones']}{caidas_tag}\n"
                f"   • Micrófono: {mic}{med_txt} | Hoy: +{p['pts_hoy']} pts (Mes: {p['pts_mes']} | Histórico: {p['pts_totales']})\n"
                f"   • Medallas: {meds_txt}"
            )

        if visitas_fugaces:
            detalle_lineas.append(f"\n⚠️ VISITAS FUGACES (<{MIN_MINUTOS_ASISTENCIA} min):")
            for p in visitas_fugaces:
                tag = f"@{p['username']}" if p['username'] else "Sin alias"
                caidas_f = f" | Caídas: {p['reconexiones']}" if p.get("reconexiones", 0) else ""
                seg_hablo = p.get("segundos_hablando", 0.0)
                voz_f = f" | 🎙️ {round(seg_hablo)}s" if seg_hablo > 0 else ""
                detalle_lineas.append(f"• {p.get('nombre', 'Usuario')} ({tag}) · {p['ultima_salida'].strftime('%I:%M:%S %p')}{caidas_f}{voz_f}")

        pie_csv = f"📎 Archivo de auditoría: <code>{_html_escape.escape(str(ruta_csv))}</code>"
        bloques_privados = []
        chunk_actual = []
        len_actual = 0
        max_chunk = 3100
        for linea in detalle_lineas:
            esc = _html_escape.escape(linea)
            if chunk_actual and len_actual + len(esc) + 1 > max_chunk:
                bloques_privados.append("\n".join(chunk_actual))
                chunk_actual = [esc]
                len_actual = len(esc)
            else:
                chunk_actual.append(esc)
                len_actual += len(esc) + 1
        if chunk_actual:
            bloques_privados.append("\n".join(chunk_actual))

        mensajes_reporte_privado = []
        for idx_b, cuerpo_b in enumerate(bloques_privados):
            if idx_b == 0:
                msg_html = f"{encabezado_priv}\n\n<blockquote expandable>{cuerpo_b}</blockquote>"
            else:
                msg_html = f"📋 <b>Desglose de asistentes (parte {idx_b + 1}):</b>\n<blockquote expandable>{cuerpo_b}</blockquote>"
            if idx_b == len(bloques_privados) - 1:
                msg_html += f"\n\n{pie_csv}"
            mensajes_reporte_privado.append(msg_html)

        # 7. Generar Resumen con IA (Gemini) y Diarización de Oradores
        oradores_sesion = [
            p["nombre"] for p in participantes.values() if p.get("hablo")
        ]

        # Asegurar que PyTgCalls haya cerrado la sesión y ffmpeg haya vaciado sus buffers a disco
        if tgcalls:
            try:
                print("Finalizando grabación y cerrando sesión en PyTgCalls...")
                await tgcalls.leave_call(destino)
                await asyncio.sleep(1.5)
            except Exception as e_tg_stop:
                print("Nota cerrando sesión de PyTgCalls:", e_tg_stop)

        # Unir grabaciones de voz si existen y no fueron canceladas (excluyendo meditación)
        audio_para_ia = None
        cerrar_segmento_grabacion()
        print(f"🎙️ Resumen grabación: {grabador['frames']} bloques entrantes, {grabador['bytes'] // 1024} KB PCM (handler suscrito: {grabador['suscrito']}).")
        if not grabacion_cancelada:
            for s in segmentos_grabados:
                asegurar_mp3_desde_raw(s)
                s_raw_diag = s.rsplit(".", 1)[0] + ".raw"
                print(f"   Segmento {os.path.basename(s)}: raw={os.path.getsize(s_raw_diag) if os.path.exists(s_raw_diag) else 0} B, mp3={os.path.getsize(s) if os.path.exists(s) else 0} B")
            valid_segments = [s for s in segmentos_grabados if os.path.exists(s) and os.path.getsize(s) > 1000]
            if len(valid_segments) == 1:
                try:
                    if valid_segments[0] != ruta_grabacion_completa:
                        shutil.copy2(valid_segments[0], ruta_grabacion_completa)
                        audio_para_ia = ruta_grabacion_completa
                    else:
                        audio_para_ia = valid_segments[0]
                except Exception:
                    audio_para_ia = valid_segments[0]
            elif len(valid_segments) > 1:
                try:
                    ruta_concat_list = os.path.join(CARPETA_ASISTENCIAS, "concat_list.txt")
                    with open(ruta_concat_list, "w", encoding="utf-8") as f:
                        for seg in valid_segments:
                            clean_path = os.path.abspath(seg).replace("\\", "/")
                            f.write(f"file '{clean_path}'\n")
                    fbin = shutil.which("ffmpeg") or "ffmpeg"
                    cmd_cat = [
                        fbin, "-y",
                        "-f", "concat",
                        "-safe", "0",
                        "-i", ruta_concat_list,
                        "-c:a", "libmp3lame",
                        "-b:a", "64k",
                        ruta_grabacion_completa
                    ]
                    r_cat = subprocess.run(cmd_cat, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=600)
                    if os.path.exists(ruta_grabacion_completa) and os.path.getsize(ruta_grabacion_completa) > 1000:
                        audio_para_ia = ruta_grabacion_completa
                        print(f"🎙️ Grabaciones unidas exitosamente con ffmpeg -> {ruta_grabacion_completa} ({os.path.getsize(ruta_grabacion_completa)} bytes)")
                    else:
                        print(f"Nota: ffmpeg concat finalizó sin archivo unificado (code {r_cat.returncode})")
                    try:
                        os.remove(ruta_concat_list)
                    except Exception:
                        pass
                except Exception as e:
                    print("Nota combinando grabaciones con ffmpeg:", e)

            # Fallback de seguridad: si concat falló o no se generó el unificado, usar el segmento más completo
            if not audio_para_ia and valid_segments:
                mejor_seg = max(valid_segments, key=lambda x: os.path.getsize(x) if os.path.exists(x) else 0)
                if os.path.exists(mejor_seg) and os.path.getsize(mejor_seg) > 1000:
                    audio_para_ia = mejor_seg
                    print(f"🎙️ Usando segmento principal de mayor tamaño como audio oficial ({os.path.basename(mejor_seg)}, {os.path.getsize(mejor_seg)} bytes)")
        else:
            print("Grabación cancelada durante la sesión; no se procesará audio.")

        # Transcripción IA, acta PDF y minuta desactivadas por preferencia del dueño
        ruta_transcripcion_txt = ""
        resumen_ia = ""
        ruta_acta_pdf = ""

        # Registrar reproducción oficial en log histórico y sincronizar estado (usando la Pista #1 oficial antes de vaciar la cola)
        try:
            from schedule_meditaciones import registrar_reproduccion_en_log_y_estado
            info_oficial_log = (cola_reproduccion[0].get("info") if cola_reproduccion and (cola_reproduccion[0].get("info") or {}).get("numero") else None) or info_catalogo_hoy
            if info_oficial_log and info_oficial_log.get("numero"):
                registrar_reproduccion_en_log_y_estado(info_oficial_log, fecha_hoy)
                info_catalogo_hoy = info_oficial_log
        except Exception as e_reg:
            print("Nota registrando reproduccion en log oficial:", e_reg)

        # ── LIMPIEZA TOTAL DE LA COLA AL CERRAR LA SALA ──
        # Borra cualquier audio que haya quedado encolado sin reproducirse para que a las 3:00 AM
        # del día siguiente se encole limpia y sin conflicto la Meditación Diaria oficial.
        try:
            cancelar_espera_post_meditacion()
            cola_reproduccion.clear()
            pistas_completadas.clear()
            for jf_clean in ("cola_hoy.json", "meta_hoy.json", "cola_manana.json"):
                r_jf = os.path.join(CARPETA_MEDITACIONES, jf_clean)
                if os.path.exists(r_jf):
                    try:
                        os.remove(r_jf)
                    except Exception:
                        pass
            if os.path.exists(CARPETA_MEDITACIONES):
                for fn_med in os.listdir(CARPETA_MEDITACIONES):
                    if fn_med.startswith(("meditacion_hoy", "meditacion_extra", "yt_extra_", "meditacion_manana")) or fn_med.endswith(("_gongs.mp3", "_video.mp4")):
                        try:
                            os.remove(os.path.join(CARPETA_MEDITACIONES, fn_med))
                        except Exception:
                            pass
            # Notificar también al servidor de Render para que vacíe su cola_hoy.json y temporales
            try:
                req_clean_r = urllib.request.Request(
                    "https://bot-meditaciones.onrender.com/limpiar_cola",
                    method="POST",
                    headers={"User-Agent": "LlamadaCierreSala"}
                )
                with urllib.request.urlopen(req_clean_r, timeout=8) as r_cl:
                    print(f"🧹 Cola de reproducción limpiada en Render al cerrar sala: HTTP {r_cl.status}")
            except Exception as e_cl_r:
                print(f"Nota limpiando cola en Render al cerrar sala: {e_cl_r}")
            print("🧹 Cola de reproducción local y audios no reproducidos eliminados exitosamente al cerrar la sala.")
        except Exception as e_clean_cola:
            print("Nota en limpieza final de cola:", e_clean_cola)

        try:
            if not client.is_connected():
                await client.connect()
            me = await client.get_me()
        except Exception as e_me_disc:
            print("Nota obteniendo me al finalizar:", e_me_disc)
            me = None
        destinatarios_dueno = []
        if me:
            destinatarios_dueno.append(me.id)
        admin_env = os.environ.get("ADMIN_ID") or os.environ.get("DUENO_ID")
        if admin_env:
            try:
                aid_int = int(admin_env.strip())
                if aid_int not in destinatarios_dueno:
                    destinatarios_dueno.append(aid_int)
            except Exception:
                pass

        for target_dueno in destinatarios_dueno:
            try:
                for bloque_html in mensajes_reporte_privado:
                    await client.send_message(target_dueno, bloque_html, parse_mode="html")
                print(f"Reporte privado enviado al dueño ({target_dueno}).")
            except Exception as e:
                print(f"Error enviando reporte privado al dueño ({target_dueno}):", e)
            try:
                if os.path.exists(ruta_csv):
                    await client.send_file(
                        target_dueno,
                        ruta_csv,
                        caption=f"📊 Lista de Asistencia - {fecha_hoy}",
                    )
                # Enviar grabación de audio de la sesión (excluyendo meditación) exclusivamente al dueño
                if audio_para_ia and os.path.exists(audio_para_ia) and os.path.getsize(audio_para_ia) > 1000 and not grabacion_cancelada:
                    await client.send_file(
                        target_dueno,
                        audio_para_ia,
                        caption=f"🎙️ **Grabación de Audio Oficial (MP3) - {fecha_hoy}**\nSesión comunitaria (sin meditación).",
                    )
                    print(f"Grabación de audio MP3 enviada al dueño ({target_dueno}).")
                elif not grabacion_cancelada:
                    msg_diag_audio = (
                        "🎙️ **Grabación de Audio:**\n"
                        "No se pudo generar el archivo MP3 de la sesión porque no se capturaron flujos de voz entrantes en el servidor.\n"
                        f"🔍 Diagnóstico: {grabador['frames']} bloques recibidos ({grabador['bytes'] // 1024} KB)."
                    )
                    await client.send_message(target_dueno, msg_diag_audio)
                print(f"Lista de asistencia y grabación de audio enviadas al dueño ({target_dueno}).")
            except Exception as e:
                print(f"Error enviando archivos al dueño ({target_dueno}):", e)

        # Limpiar temporales de grabación cruda (preservando el audio oficial final en ruta_grabacion_completa)
        for s in segmentos_grabados:
            try:
                if s != ruta_grabacion_completa and os.path.exists(s):
                    os.remove(s)
                s_raw = s.rsplit(".", 1)[0] + ".raw"
                if os.path.exists(s_raw):
                    os.remove(s_raw)
            except Exception:
                pass
        for f_tmp in (ruta_grabacion_pre, ruta_grabacion_post):
            try:
                if os.path.exists(f_tmp):
                    os.remove(f_tmp)
                f_raw = f_tmp.rsplit(".", 1)[0] + ".raw"
                if os.path.exists(f_raw):
                    os.remove(f_raw)
            except Exception:
                pass

        if tarea_callbacks_bot and not tarea_callbacks_bot.done():
            tarea_callbacks_bot.cancel()

        # Limpieza de mensajes temporales al finalizar la llamada
        # Por defecto, NO borrar automáticamente avisos informativos ni ventanas de conclusión en 5 segundos.
        # Si se desea limpieza automática al cerrar, configurar AUTO_LIMPIAR_AL_CERRAR=1 con MINUTOS_ESPERA_LIMPIEZA (ej: 15).
        auto_limpiar = os.environ.get("AUTO_LIMPIAR_AL_CERRAR", "0") == "1"
        if auto_limpiar and ids_mensajes_efimeros:
            minutos_espera_limpieza = int(os.environ.get("MINUTOS_ESPERA_LIMPIEZA", "15"))
            segundos_espera_limpieza = max(60, minutos_espera_limpieza * 60)
            print(f"⏳ Sala concluida. Esperando {minutos_espera_limpieza} min para limpiar comandos temporales de la sala...")
            await asyncio.sleep(segundos_espera_limpieza)
            print(f"🧹 Limpiando comandos temporales ({len(ids_mensajes_efimeros)} mensajes)...")
            await limpiar_mensajes_temporales(client, entidad, ids_mensajes_efimeros)
        else:
            print("ℹ️ Limpieza automática al cerrar desactivada: Los avisos, resúmenes y reportes se conservan intactos en el grupo.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Ejecución interrumpida manualmente.")
    except Exception as _e_fatal:
        _tb_str = traceback.format_exc()
        print("🚨 ERROR FATAL EN LLAMADA.PY:\n", _tb_str)
        _err_line = str(_e_fatal).replace("\r", " ").replace("\n", " | ")[:300]
        print(f"::error title=ErrorFatalLlamada::{type(_e_fatal).__name__}: {_err_line}")
        if "ALERTA CRÍTICA" not in str(_e_fatal):
            notificar_alerta_dueno(
                f"🚨 Error inesperado en llamada.py ({type(_e_fatal).__name__}): {_e_fatal}\n\n"
                f"Últimas líneas del traceback:\n{_tb_str[-1200:]}"
            )
        sys.exit(1)
