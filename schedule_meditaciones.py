import json
import os
import re
import sys
import threading
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

# Asegurar codificación UTF-8 en stdout/stderr para Windows
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ----------------------------------------------------------------------
#  Configuración de rutas
# ----------------------------------------------------------------------
BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
MEDIT_DIR = DATA_DIR / "meditaciones"

META_HOY = MEDIT_DIR / "meta_hoy.json"
LOG_FILE = DATA_DIR / "reproducciones_log.json"
STATE_FILE = DATA_DIR / "state_meditaciones.json"
HISTORIAL_PUB_FILE = DATA_DIR / "registro_publicaciones_3am.json"
MAX_PUBLICACIONES_POR_DIA = 1
_PUBLICACION_LOCK = threading.Lock()
_SCHEDULER_INSTANCE = None
_GH_HISTORIAL_CACHE = {"ts": 0.0, "data": {}}
GITHUB_REPO = "arguellosolanogerardo-cloud/llamada-telegram"
# ----------------------------------------------------------------------

# Zona horaria de Colombia (UTC-5)
TZ_OFFSET = timezone(timedelta(hours=-5))

def _ahora_colombia() -> datetime:
    return datetime.now(TZ_OFFSET)

def _en_ventana_publicacion(ahora: datetime | None = None) -> bool:
    """Ventana permitida para publicación automática o catch-up (03:00 AM a 11:59 AM Colombia)."""
    dt = ahora or _ahora_colombia()
    return 3 <= dt.hour < 12

def _cargar_historial_remoto_github() -> dict:
    """Obtiene registro_publicaciones_3am.json desde GitHub (API con token o raw público, cache 60s)."""
    import time as _time
    ahora_ts = _time.time()
    if (ahora_ts - _GH_HISTORIAL_CACHE["ts"]) < 60 and isinstance(_GH_HISTORIAL_CACHE["data"], dict) and _GH_HISTORIAL_CACHE["data"]:
        return _GH_HISTORIAL_CACHE["data"]

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        try:
            import base64
            url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/data/registro_publicaciones_3am.json"
            req = urllib.request.Request(url, headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github.v3+json",
                "User-Agent": "ScheduleMeditaciones",
            })
            with urllib.request.urlopen(req, timeout=5) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                raw_b64 = payload.get("content", "")
                if raw_b64:
                    decoded = json.loads(base64.b64decode(raw_b64).decode("utf-8"))
                    if isinstance(decoded, dict):
                        _GH_HISTORIAL_CACHE["ts"] = ahora_ts
                        _GH_HISTORIAL_CACHE["data"] = decoded
                        return decoded
        except Exception:
            pass

    # Respaldo sin token: leer raw.githubusercontent.com para sobrevivir reinicios de Render
    try:
        raw_url = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/data/registro_publicaciones_3am.json?t={int(ahora_ts)}"
        req_raw = urllib.request.Request(raw_url, headers={"User-Agent": "ScheduleMeditaciones"})
        with urllib.request.urlopen(req_raw, timeout=5) as resp_raw:
            decoded_raw = json.loads(resp_raw.read().decode("utf-8"))
            if isinstance(decoded_raw, dict):
                _GH_HISTORIAL_CACHE["ts"] = ahora_ts
                _GH_HISTORIAL_CACHE["data"] = decoded_raw
                return decoded_raw
    except Exception:
        pass
    return {}

def _sincronizar_github_historial_pub(historial: dict) -> None:
    """Sincroniza data/registro_publicaciones_3am.json con GitHub para sobrevivir reinicios de Render."""
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token or not isinstance(historial, dict):
        return
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/data/registro_publicaciones_3am.json"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "ScheduleMeditaciones",
    }
    try:
        sha = None
        try:
            req_get = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req_get, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                sha = data.get("sha")
        except Exception:
            pass

        import base64
        contenido_b64 = base64.b64encode(
            json.dumps(historial, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("utf-8")
        body = {
            "message": "chore(3am): sincronizar registro_publicaciones_3am.json [skip ci] [skip render]",
            "content": contenido_b64,
        }
        if sha:
            body["sha"] = sha
        req_put = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", **headers},
            method="PUT",
        )
        with urllib.request.urlopen(req_put, timeout=8) as resp:
            if resp.status in (200, 201):
                _GH_HISTORIAL_CACHE["data"] = dict(historial)
                print("📡 [3AM] registro_publicaciones_3am.json sincronizado con GitHub.")
    except Exception as e:
        print(f"Nota sincronizando registro_publicaciones_3am con GitHub: {e}")

def _cargar_json(ruta: Path) -> dict | list:
    if not ruta.exists():
        return {}
    with ruta.open("r", encoding="utf-8") as f:
        return json.load(f)

def _guardar_json(ruta: Path, data: dict | list) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tmp = ruta.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    # Reemplazo atómico para evitar corrupción
    tmp.replace(ruta)

def obtener_conteo_publicaciones_hoy(fecha_iso: str = None) -> int:
    """Devuelve la cantidad de veces que se ha publicado la tarea en Telegram en el día indicado (máximo 1)."""
    if not fecha_iso:
        fecha_iso = _ahora_colombia().strftime("%Y-%m-%d")
    conteo = 0
    historial = _cargar_json(HISTORIAL_PUB_FILE)
    if isinstance(historial, dict):
        entry = historial.get(fecha_iso)
        if isinstance(entry, dict):
            conteo = int(entry.get("veces_publicado", 0))
        elif isinstance(entry, int):
            conteo = entry

    # Respaldo contra reinicios en Render: Si el historial marca 0 pero meta_hoy.json ya marca publicado_telegram hoy
    if conteo == 0 and META_HOY.exists():
        try:
            meta = _cargar_json(META_HOY)
            if isinstance(meta, dict) and meta.get("publicado_telegram") is True:
                f_meta = meta.get("fecha_iso") or meta.get("fecha_tarea_admin")
                f_disp = _ahora_colombia().strftime("%d/%m/%Y")
                if f_meta in (fecha_iso, f_disp):
                    conteo = 1
        except Exception:
            pass

    # Respaldo contra reinicios en Render: consultar GitHub si localmente marca 0
    if conteo == 0:
        try:
            remoto = _cargar_historial_remoto_github()
            if isinstance(remoto, dict):
                entry_rem = remoto.get(fecha_iso)
                c_rem = int(entry_rem.get("veces_publicado", 0)) if isinstance(entry_rem, dict) else (int(entry_rem) if isinstance(entry_rem, int) else 0)
                if c_rem > 0:
                    conteo = c_rem
                    # Restaurar entrada local para evitar futuras consultas remotas
                    if not isinstance(historial, dict):
                        historial = {}
                    historial[fecha_iso] = entry_rem
                    _guardar_json(HISTORIAL_PUB_FILE, historial)
        except Exception:
            pass

    # Respaldo remoto: Si localmente el conteo es 0, consultar al bot en Render si está configurada la URL
    if conteo == 0:
        try:
            url_render = os.environ.get("RENDER_BOT_URL", "").strip()
            if not url_render:
                url_render = "https://bot-meditaciones.onrender.com"
            url_api = url_render.rstrip("/") + "/estado_cola"
            req_c = urllib.request.Request(url_api, headers={"User-Agent": "ScheduleMeditaciones"})
            with urllib.request.urlopen(req_c, timeout=3) as resp:
                data_render = json.loads(resp.read().decode())
                if isinstance(data_render, dict) and (data_render.get("publicado_telegram") or data_render.get("veces_publicado", 0) > 0):
                    f_rend = data_render.get("fecha_iso")
                    if not f_rend or f_rend == fecha_iso:
                        conteo = max(1, int(data_render.get("veces_publicado", 1)))
        except Exception:
            pass

    return conteo

def registrar_publicacion_exitosa(fecha_iso: str = None, msg_id: int | str = None, num: int = None) -> int:
    """Registra una publicación exitosa en Telegram para hoy e incrementa el contador (tope de 1)."""
    ahora = _ahora_colombia()
    if not fecha_iso:
        fecha_iso = ahora.strftime("%Y-%m-%d")
    historial = _cargar_json(HISTORIAL_PUB_FILE)
    if not isinstance(historial, dict):
        historial = {}

    entry = historial.get(fecha_iso, {})
    if not isinstance(entry, dict):
        entry = {"veces_publicado": int(entry) if isinstance(entry, int) else 0}

    conteo = int(entry.get("veces_publicado", 0))
    msg_ids = entry.get("msg_ids", [])
    if not isinstance(msg_ids, list):
        msg_ids = []
    timestamps = entry.get("timestamps", [])
    if not isinstance(timestamps, list):
        timestamps = []

    # DEDUPLICACION 1: Si este msg_id ya fue registrado hoy, ignorar incremento duplicado
    if msg_id and str(msg_id) in [str(m) for m in msg_ids]:
        return conteo

    # DEDUPLICACION 2: Si se registro el mismo numero hace menos de 60 segundos, ignorar incremento
    if timestamps and num is not None and entry.get("numero") == num:
        try:
            ultimo_ts = datetime.fromisoformat(timestamps[-1])
            if (ahora - ultimo_ts).total_seconds() < 60:
                if msg_id and str(msg_id) not in [str(m) for m in msg_ids]:
                    msg_ids.append(msg_id)
                    entry["msg_ids"] = msg_ids
                    _guardar_json(HISTORIAL_PUB_FILE, historial)
                return conteo
        except Exception:
            pass

    conteo += 1
    timestamps.append(ahora.isoformat())
    if msg_id and str(msg_id) not in [str(m) for m in msg_ids]:
        msg_ids.append(msg_id)

    entry["veces_publicado"] = conteo
    if num is not None:
        entry["numero"] = num
    entry["timestamps"] = timestamps
    entry["msg_ids"] = msg_ids
    entry["ultima_publicacion"] = ahora.strftime("%Y-%m-%d %H:%M:%S")

    historial[fecha_iso] = entry
    # Purgar registros antiguos (> 60 días)
    if len(historial) > 60:
        for k in sorted(historial.keys())[:-60]:
            historial.pop(k, None)

    _guardar_json(HISTORIAL_PUB_FILE, historial)
    print(f"📊 [3AM] Publicación registrada para {fecha_iso}: {conteo}/{MAX_PUBLICACIONES_POR_DIA} realizadas.")
    try:
        if os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("CI") == "true":
            _sincronizar_github_historial_pub(dict(historial))
        else:
            import threading
            threading.Thread(target=_sincronizar_github_historial_pub, args=(dict(historial),), daemon=True).start()
    except Exception:
        pass
    return conteo

# ----------------------------------------------------------------------
#  1. Generar la sucesión completa según el cronograma oficial:
#     - Fase 1 (Mensajes): Mensaje #1080 hacia arriba hasta #1113 (34 días)
#     - Fase 2 (Meditaciones): Meditación #1081 hacia abajo (1081..1)
# ----------------------------------------------------------------------
def _generar_secuencia() -> list[dict]:
    secuencia = []

    # 1. Fase Mensajes (ascendente 1080..1113)
    for m in range(1080, 1114):
        secuencia.append({"tipo": "MENSAJE", "numero": m})

    # 2. Fase Meditaciones (descendente 1081..1)
    for med in range(1081, 0, -1):
        secuencia.append({"tipo": "MEDITACION", "numero": med})

    return secuencia

SECUENCIA = _generar_secuencia()

# ----------------------------------------------------------------------
#  Ancla Matemática Oficial del Calendario (Indestructible e Inquebrantable)
#  Base: Domingo 8 de Noviembre de 2026 -> Mensaje #1080 (Índice 0 de SECUENCIA)
#  Del Mensaje #1101 (Dom 29 nov 2026) al #1113 (Vie 11 dic 2026):
#  cada día suena MENSAJE #N y 30 min después de finalizar suena MEDITACION #N.
# ----------------------------------------------------------------------
FECHA_ANCLA_BASE = datetime(2026, 11, 8, tzinfo=TZ_OFFSET).date()
INDICE_ANCLA_BASE = 0  # SECUENCIA[0] == {"tipo": "MENSAJE", "numero": 1080}
RANGO_PAREJA_MEDITACION_INICIO = 1101
RANGO_PAREJA_MEDITACION_FIN = 1113
ESPERA_MEDITACION_PAREJA_MIN = 30

def es_dia_con_meditacion_pareja(tipo: str, numero: int | str | None) -> bool:
    """Retorna True si el par (tipo, numero) corresponde a MENSAJE #1101..#1113,
    donde 30 minutos después de terminar el Mensaje #N se reproduce automáticamente la Meditación #N."""
    if not tipo or numero is None or str(numero).strip() == "":
        return False
    try:
        n = int(str(numero).strip())
    except (TypeError, ValueError):
        return False
    return "MENSAJE" in str(tipo).upper() and RANGO_PAREJA_MEDITACION_INICIO <= n <= RANGO_PAREJA_MEDITACION_FIN

def obtener_indice_para_fecha(fecha=None) -> int:
    """Calcula deterministamente el índice en SECUENCIA para una fecha dada (Colombia UTC-5)."""
    if fecha is None:
        fecha = _ahora_colombia().date()
    elif isinstance(fecha, datetime):
        fecha = fecha.date()
    delta = (fecha - FECHA_ANCLA_BASE).days
    if delta < 0:
        return 0
    return (INDICE_ANCLA_BASE + delta) % len(SECUENCIA)

def obtener_item_fecha(fecha=None) -> dict:
    """Retorna el diccionario {'tipo': ..., 'numero': ...} oficial para una fecha dada."""
    idx = obtener_indice_para_fecha(fecha)
    return SECUENCIA[idx]

def obtener_items_oficiales_fecha(fecha=None) -> list[dict]:
    """Retorna la lista oficial de prácticas programadas para una fecha dada.
    Para MENSAJE #1101..#1113 retorna [MENSAJE #N, MEDITACION #N (+30 min)].
    Para el resto de días retorna únicamente [item_principal]."""
    principal = dict(obtener_item_fecha(fecha))
    principal["es_oficial_3am"] = True
    principal["es_adicional"] = False
    items = [principal]
    if es_dia_con_meditacion_pareja(principal["tipo"], principal["numero"]):
        items.append({
            "tipo": "MEDITACION",
            "numero": int(principal["numero"]),
            "es_oficial_3am": False,
            "es_oficial_pareja_30m": True,
            "es_adicional": True,
            "espera_post_meditacion_min": ESPERA_MEDITACION_PAREJA_MIN,
        })
    return items

def obtener_tipo_y_numero_fecha(fecha=None) -> tuple[str, int]:
    """Retorna la tupla (tipo, numero) oficial para una fecha dada."""
    it = obtener_item_fecha(fecha)
    return it["tipo"], it["numero"]

def obtener_numero_meditacion_fecha(fecha=None) -> int:
    """Retorna el número oficial para una fecha dada (mantiene compatibilidad retroactiva)."""
    it = obtener_item_fecha(fecha)
    return it["numero"]

# ----------------------------------------------------------------------
#  2. Estado de ejecución robusto con múltiples fuentes de verdad
# ----------------------------------------------------------------------

def _obtener_ultimo_numero_desde_log() -> int | None:
    """Lee el log de reproducciones para obtener el último número programado."""
    log = _cargar_json(LOG_FILE)
    if isinstance(log, list) and log:
        ultimo = log[-1]
        num = ultimo.get("numero")
        if isinstance(num, int) and any(it["numero"] == num for it in SECUENCIA):
            return num
    return None


def _obtener_ultimo_numero_desde_telegram() -> int | None:
    """Intenta leer el último anuncio de tarea del bot en Telegram para
    reconstruir el estado si los archivos locales están desactualizados."""
    bot_token = os.environ.get("BOT_TOKEN")
    chat_id = os.environ.get("CHAT_ID") or os.environ.get("TG_GROUP")
    if not bot_token or not chat_id:
        return None
    try:
        url_render = os.environ.get("RENDER_BOT_URL", "").replace("/tarea", "")
        if not url_render:
            return None
        req = urllib.request.Request(
            f"{url_render}/estado_meditacion",
            headers={"User-Agent": "ScheduleMeditaciones"}
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            data = json.loads(r.read().decode())
            return data.get("ultimo_numero")
    except Exception:
        return None


def _indice_de_item(tipo: str, numero: int) -> int | None:
    """Encuentra el índice en SECUENCIA para un par (tipo, numero) dado."""
    t_upper = tipo.upper()
    for idx, it in enumerate(SECUENCIA):
        if it["tipo"] == t_upper and it["numero"] == numero:
            return idx
    return None


def _indice_de_numero(numero: int) -> int | None:
    """Encuentra el índice en SECUENCIA para un número dado."""
    for idx, it in enumerate(SECUENCIA):
        if it["numero"] == numero:
            return idx
    return None


def _cargar_estado() -> dict:
    """Carga el estado del cronograma de tareas de forma matemáticamente robusta.
    
    Jerarquía de resolución:
    1. Override explícito de administrador activo SOLO si coincide exactamente con la fecha de hoy.
       Si el override tiene fecha de un día anterior, se considera expirado y se elimina.
    2. Cálculo determinista desde la fecha ancla fija (2026-11-08 -> Mensaje #1080).
       Garantiza que ningún reinicio de servidor en Render, despliegue o borrado de disco efímero
       desincronice el cronograma ni repita tareas pasadas.
    """
    estado = _cargar_json(STATE_FILE)
    ahora = _ahora_colombia()
    fecha_hoy_iso = ahora.strftime("%Y-%m-%d")
    
    # 1. Verificar override activo
    if isinstance(estado, dict) and estado.get("override"):
        fecha_override = estado.get("fecha_override") or estado.get("fecha_actualizacion")
        if fecha_override == fecha_hoy_iso and "indice" in estado:
            return estado
        else:
            print(f"ℹ️ Limpiando override expirado de fecha {fecha_override} (hoy es {fecha_hoy_iso})")
            estado["override"] = False
            estado.pop("siguiente_indice", None)
    
    # 2. Cálculo determinista por calendario (a prueba de fallos de disco o reinicios en Render)
    idx_hoy = obtener_indice_para_fecha(ahora.date())
    item_hoy = SECUENCIA[idx_hoy]
    idx_manana = (idx_hoy + 1) % len(SECUENCIA)
    item_manana = SECUENCIA[idx_manana]
    
    estado_calculado = {
        "fecha_actualizacion": fecha_hoy_iso,
        "indice": idx_hoy,
        "tipo_programado": item_hoy["tipo"],
        "numero_programado": item_hoy["numero"],
        "siguiente_indice": idx_manana,
        "siguiente_tipo": item_manana["tipo"],
        "siguiente_numero": item_manana["numero"],
        "override": False,
        "descripcion": f"Calendario matemático: hoy {item_hoy['tipo']} #{item_hoy['numero']} (índice {idx_hoy}), mañana {item_manana['tipo']} #{item_manana['numero']} (índice {idx_manana})"
    }
    _guardar_json(STATE_FILE, estado_calculado)
    return estado_calculado


def _actualizar_estado(nuevo_indice: int, override: bool = False, descripcion: str = "") -> None:
    fecha_hoy = _ahora_colombia().strftime("%Y-%m-%d")
    item = SECUENCIA[nuevo_indice % len(SECUENCIA)]
    data = {
        "indice": nuevo_indice,
        "fecha_actualizacion": fecha_hoy,
        "tipo_programado": item["tipo"],
        "numero_programado": item["numero"],
        "timestamp": _ahora_colombia().isoformat()
    }
    if override:
        data["override"] = True
        data["fecha_override"] = fecha_hoy
        data["descripcion"] = descripcion or f"Override explícito para siguiente ejecución: {item['tipo']} #{item['numero']} (índice {nuevo_indice})"
    _guardar_json(STATE_FILE, data)


def registrar_reproduccion_en_log_y_estado(info_cat: dict, fecha_str: str = "") -> None:
    """Registra en reproducciones_log.json y sincroniza state_meditaciones.json
    al finalizar la llamada oficial diaria. Llamado desde llamada.py."""
    ahora = _ahora_colombia()
    fecha_iso = ahora.strftime("%Y-%m-%d")
    numero = info_cat.get("numero") if isinstance(info_cat, dict) else None
    if not numero:
        return
    tipo = str(info_cat.get("tipo", "MEDITACION")).upper()
    
    # 1. Actualizar log
    log = _cargar_json(LOG_FILE)
    if not isinstance(log, list):
        log = []
    # Deduplicar si ya existe entrada para hoy
    log = [it for it in log if not str(it.get("fecha", "")).startswith(fecha_iso)]
    idx_actual = _indice_de_item(tipo, int(numero))
    log.append({
        "fecha": ahora.strftime("%Y-%m-%d %H:%M:%S"),
        "tipo": tipo,
        "numero": int(numero),
        "titulo": info_cat.get("titulo", f"{tipo.title()} #{numero}"),
        "indice": idx_actual,
        "fecha_iso": fecha_iso,
    })
    if len(log) > 365:
        log = log[-365:]
    _guardar_json(LOG_FILE, log)
    
    # 2. Actualizar state para el día siguiente
    idx_sig = (idx_actual + 1) % len(SECUENCIA) if idx_actual is not None else obtener_indice_para_fecha(ahora.date() + timedelta(days=1))
    item_sig = SECUENCIA[idx_sig]
    
    st = {
        "fecha_actualizacion": fecha_iso,
        "indice": idx_sig,
        "tipo_programado": item_sig["tipo"],
        "numero_programado": item_sig["numero"],
        "ultimo_reproducido": int(numero),
        "ultimo_tipo": tipo,
        "override": False,
        "descripcion": f"Completado {tipo} #{numero} el {fecha_iso}. Siguiente programado: {item_sig['tipo']} #{item_sig['numero']} (índice {idx_sig})"
    }
    _guardar_json(STATE_FILE, st)
    print(f"✅ Registro oficial guardado: {tipo} #{numero} completada, siguiente {item_sig['tipo']} #{item_sig['numero']}")


# ----------------------------------------------------------------------
#  3. Función que será llamada cada día a las 03:00 AM
# ----------------------------------------------------------------------
def programar_meditacion_diaria(forzar: bool = False) -> None:
    """Selecciona la siguiente meditación según el patrón alternante,
    actualiza meta_hoy.json, añade al log histórico y notifica al grupo.
    
    GARANTÍAS DE ROBUSTEZ:
    - Verificación matemática por fecha ancla calendario
    - Idempotente: evita duplicar si ya se programó la correcta
    - Detección y autocorrección si meta_hoy.json tenía un número desfasado
    - Escritura atómica de archivos JSON
    """
    ahora = _ahora_colombia()
    fecha_hoy_iso = ahora.strftime("%Y-%m-%d")
    fecha_hoy_display = ahora.strftime("%d/%m/%Y")
    
    numero_esperado = obtener_numero_meditacion_fecha(ahora.date())
    
    # ── CONTROL ESTRICTO DE HORARIO (03:00 - 11:59 AM SALVO FORZADO) ──
    if not forzar and not _en_ventana_publicacion(ahora):
        print(f"ℹ️ [3AM] Intento de publicación automática fuera de horario ({ahora.strftime('%H:%M')}). "
              f"Las publicaciones automáticas solo se permiten entre 03:00 AM y 11:59 AM. Omitiendo.")
        return

    # ── CONTROL ESTRICTO DE PUBLICACIÓN (MÁXIMO 1 VEZ AL DÍA) ──
    with _PUBLICACION_LOCK:
        conteo_hoy = obtener_conteo_publicaciones_hoy(fecha_hoy_iso)
        if not forzar and conteo_hoy >= MAX_PUBLICACIONES_POR_DIA:
            print(f"ℹ️ [3AM] La tarea de hoy ({fecha_hoy_iso}) ya ha sido publicada {conteo_hoy} veces "
                  f"(límite máximo permitido: {MAX_PUBLICACIONES_POR_DIA}). Omitiendo duplicado.")
            return

        # Lock atómico por archivo para evitar ejecuciones simultáneas entre procesos
        lock_file = Path("data") / "meditaciones" / f"pub_lock_{fecha_hoy_iso}.lock"
        if not forzar:
            try:
                lock_file.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(str(lock_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, ahora.isoformat().encode("utf-8"))
                os.close(fd)
            except FileExistsError:
                print(f"ℹ️ [3AM] Lock de publicación activo para {fecha_hoy_iso}. Omitiendo duplicado.")
                return
            except Exception as e_lk:
                print(f"⚠️ Nota creando lock de archivo: {e_lk}")
    
    # ── DETERMINAR SIGUIENTE ITEM ──
    estado = _cargar_estado()
    indice = estado.get("indice", 0)
    if indice >= len(SECUENCIA):
        indice = 0
    item = SECUENCIA[indice]
    tipo = item["tipo"]
    numero = item["numero"]
    siguiente_indice = (indice + 1) % len(SECUENCIA)
    item_sig = SECUENCIA[siguiente_indice]

    print(f"📋 Programando tarea: índice={indice}, "
          f"{tipo} #{numero}, siguiente={item_sig['tipo']} #{item_sig['numero']} "
          f"(Publicación {conteo_hoy + 1}/{MAX_PUBLICACIONES_POR_DIA} del día)")

    # ── OBTENER DATOS DEL CATÁLOGO ──
    info_cat = None
    try:
        from catalogo_audios import identificar_audio_catalogo
        info_cat = identificar_audio_catalogo(texto=f"{tipo.lower()} {numero}")
    except Exception as e:
        print(f"Nota: No se pudo consultar catálogo: {e}")

    if not info_cat:
        info_cat = {
            "numero": numero,
            "tipo": tipo,
            "titulo": f"{tipo.title()} #{numero}",
            "fecha": ahora.strftime("%d/%m/%y"),
            "maestro": "Alaniso",
            "detectado_como": tipo,
        }

    # ── CAMPOS OBLIGATORIOS PARA VALIDACIÓN ESTRICTA ──
    info_cat["fecha_tarea_admin"] = fecha_hoy_display
    info_cat["fecha_iso"] = fecha_hoy_iso
    info_cat["indice_secuencia"] = indice
    info_cat["timestamp_programacion"] = ahora.isoformat()
    info_cat["es_oficial_3am"] = True
    info_cat["es_adicional"] = False

    # ── PISTA #2 OFICIAL (+30 MIN): MEDITACIÓN DEL MISMO NÚMERO PARA MENSAJES 1101..1113 ──
    info_med_pareja = None
    if es_dia_con_meditacion_pareja(tipo, numero):
        try:
            from catalogo_audios import identificar_audio_catalogo
            info_med_pareja = identificar_audio_catalogo(texto=f"meditacion {numero}")
        except Exception as e_mp:
            print(f"Nota consultando Meditación pareja #{numero}: {e_mp}")
        if not info_med_pareja:
            info_med_pareja = {
                "numero": numero,
                "tipo": "MEDITACION",
                "titulo": f"Meditación #{numero}",
                "fecha": ahora.strftime("%d/%m/%y"),
                "maestro": "Alaniso",
                "detectado_como": "MEDITACION",
            }
        info_med_pareja = dict(info_med_pareja)
        info_med_pareja["tipo"] = "MEDITACION"
        info_med_pareja["numero"] = int(numero)
        info_med_pareja["fecha_tarea_admin"] = fecha_hoy_display
        info_med_pareja["fecha_iso"] = fecha_hoy_iso
        info_med_pareja["es_oficial_3am"] = False
        info_med_pareja["es_oficial_pareja_30m"] = True
        info_med_pareja["es_adicional"] = True
        info_med_pareja["es_mario"] = False
        info_med_pareja["espera_post_meditacion_min"] = ESPERA_MEDITACION_PAREJA_MIN
        info_cat["cola_audios"] = [
            {k: v for k, v in info_cat.items() if k != "cola_audios"},
            info_med_pareja,
        ]

    # ── LIMPIAR CUALQUIER COLA O AUDIO NO REPRODUCIDO DEL DÍA ANTERIOR ──
    try:
        MEDIT_DIR.mkdir(parents=True, exist_ok=True)
        for jf in ("cola_hoy.json", "cola_manana.json"):
            p_jf = MEDIT_DIR / jf
            if p_jf.exists():
                p_jf.unlink(missing_ok=True)
        for f_old in MEDIT_DIR.iterdir():
            if f_old.is_file() and f_old.name.startswith(("meditacion_hoy", "meditacion_extra", "yt_extra_", "meditacion_manana")) and f_old.suffix.lower() in (".mp3", ".m4a", ".wav", ".ogg", ".mp4"):
                try:
                    f_old.unlink(missing_ok=True)
                except Exception:
                    pass
    except Exception as e_clean_3am:
        print(f"Nota limpiando cola previa a las 3 AM: {e_clean_3am}")

    # ── GUARDAR meta_hoy.json y cola_hoy.json limpia (atómico) ──
    _guardar_json(META_HOY, info_cat)
    try:
        from centinela_youtube import pre_renderizar_video_meditacion_hoy
        pre_renderizar_video_meditacion_hoy()
    except Exception as e_pr:
        print(f"Nota pre-renderizado 3 AM: {e_pr}")
    cola_inicial = [{
        "ruta": str((MEDIT_DIR / "meditacion_hoy.mp3").resolve()),
        "info": {k: v for k, v in info_cat.items() if k != "cola_audios"},
        "titulo": f"{tipo.title()} #{numero} - {info_cat.get('titulo', '')}".strip(" -")
    }]
    if info_med_pareja:
        cola_inicial.append({
            "ruta": str((MEDIT_DIR / f"meditacion_{numero}.mp3").resolve()),
            "info": info_med_pareja,
            "titulo": f"Meditación #{numero} - {info_med_pareja.get('titulo', '')}".strip(" -")
        })
    _guardar_json(MEDIT_DIR / "cola_hoy.json", {
        "fecha": fecha_hoy_display,
        "cola": cola_inicial
    })
    print(f"✅ meta_hoy.json y cola_hoy.json inicializados limpios: {tipo} #{numero}"
          f"{f' + Meditación #{numero} (+{ESPERA_MEDITACION_PAREJA_MIN} min)' if info_med_pareja else ''} para {fecha_hoy_display}")

    # ── AÑADIR AL LOG HISTÓRICO ──
    log = _cargar_json(LOG_FILE)
    if not isinstance(log, list):
        log = []
    log = [entry for entry in log if not str(entry.get("fecha", "")).startswith(fecha_hoy_iso)]
    log.append({
        "fecha": ahora.strftime("%Y-%m-%d %H:%M:%S"),
        "tipo": tipo,
        "numero": numero,
        "titulo": info_cat.get("titulo", f"{tipo.title()} #{numero}"),
        "indice": indice,
        "fecha_iso": fecha_hoy_iso,
    })
    # Mantener solo los últimos 365 registros
    if len(log) > 365:
        log = log[-365:]
    _guardar_json(LOG_FILE, log)

    # ── PERSISTIR NUEVO ÍNDICE ──
    _actualizar_estado(siguiente_indice, override=False, descripcion=f"Programado {tipo} #{numero} para hoy. Siguiente: {item_sig['tipo']} #{item_sig['numero']}")

    # ── SINCRONIZAR CON BOT EN RENDER ──
    try:
        url_render = os.environ.get("RENDER_BOT_URL", "").strip()
        if url_render:
            if not url_render.endswith("/tarea"):
                url_render = url_render.rstrip("/") + "/tarea"
            req_sync = urllib.request.Request(
                url_render,
                data=json.dumps({"info": info_cat}).encode("utf-8"),
                headers={"Content-Type": "application/json", "User-Agent": "ScheduleMeditaciones"}
            )
            with urllib.request.urlopen(req_sync, timeout=5) as r:
                print(f"Metadatos sincronizados con Render: HTTP {r.status}")
    except Exception as e_sync:
        print(f"Nota sincronizando con Render: {e_sync}")

    # ── PUBLICAR EN TELEGRAM (HASTA 1 VEZ MÁXIMO) ──
    try:
        from publicar_tarea import publicar_tarea_dia
        print(f"Publicando tarea diaria {tipo} #{numero} en Telegram con audio oficial y anuncio...")
        res_pub = publicar_tarea_dia(f"{tipo.lower()} {numero}")
        if res_pub:
            nuevo_conteo = obtener_conteo_publicaciones_hoy(fecha_hoy_iso)
            print(f"[OK] Tarea diaria {tipo} #{numero} publicada exitosamente (Publicación {nuevo_conteo}/{MAX_PUBLICACIONES_POR_DIA} de hoy).")
    except Exception as e_notif:
        print(f"⚠️ Error al notificar tarea en el grupo: {e_notif}")


# ----------------------------------------------------------------------
#  4. Catch-up automático con límite estricto de 1 publicación
# ----------------------------------------------------------------------
_CATCHUP_LOCK = False

def verificar_y_ejecutar_catchup(forzar: bool = False) -> bool:
    """Verifica y ejecuta la publicacion respetando el limite maximo estricto de 1 vez al dia.
    Ventana permitida:
    - Madrugada (03:00 a 03:59 AM hora Colombia)
    - O cuando se recibe trigger externo de respaldo y aun hay 0 publicaciones realizadas hoy (hasta las 05:00 AM)
    - Si ya se publico hoy (conteo >= 1) y estamos fuera de la hora 3 AM, se omite de forma segura.
    - Si conteo >= MAX_PUBLICACIONES_POR_DIA, NUNCA se publica automaticamente.
    """
    global _CATCHUP_LOCK
    if _CATCHUP_LOCK:
        return False

    try:
        ahora = _ahora_colombia()
        fecha_hoy_iso = ahora.strftime("%Y-%m-%d")
        fecha_hoy_display = ahora.strftime("%d/%m/%Y")
        item_esperado = obtener_item_fecha(ahora.date())
        tipo_esperado = item_esperado["tipo"]
        numero_esperado = item_esperado["numero"]

        conteo = obtener_conteo_publicaciones_hoy(fecha_hoy_iso)
        if conteo >= MAX_PUBLICACIONES_POR_DIA:
            print(f"ℹ️ [3AM] Tarea de hoy ({fecha_hoy_display}) ya alcanzo el limite de {conteo}/{MAX_PUBLICACIONES_POR_DIA} publicaciones. Omitiendo.")
            return False

        if not forzar and not _en_ventana_publicacion(ahora):
            print(f"ℹ️ Fuera de ventana de publicación ({ahora.strftime('%H:%M')}). No se dispara catchup automático a deshoras.")
            return False

        _CATCHUP_LOCK = True
        try:
            print(f"⏰ [3AM] Disparando publicación de hoy: {tipo_esperado} #{numero_esperado} (intento {conteo + 1}/{MAX_PUBLICACIONES_POR_DIA})...")
            programar_meditacion_diaria(forzar=forzar)
            nuevo_conteo = obtener_conteo_publicaciones_hoy(fecha_hoy_iso)
            return nuevo_conteo > conteo
        finally:
            _CATCHUP_LOCK = False
    except Exception as e_catchup:
        print(f"⚠️ Error en verificar_y_ejecutar_catchup: {e_catchup}")
        _CATCHUP_LOCK = False
        return False


# ----------------------------------------------------------------------
#  5. Iniciar el scheduler (se llama una sola vez al iniciar el bot)
# ----------------------------------------------------------------------
def iniciar_scheduler() -> None:
    """Configura la publicación diaria a las 03:00 AM (UTC-5) y respaldos a las 03:15, 04:00 y 06:00 AM
    (con tope máximo absoluto de 1 publicación al día)."""
    global _SCHEDULER_INSTANCE
    ahora = _ahora_colombia()
    # Si el bot arranca dentro de la ventana (03:00 - 11:59 AM), verificar catch-up
    if _en_ventana_publicacion(ahora):
        import threading
        threading.Thread(target=verificar_y_ejecutar_catchup, kwargs={"forzar": False}, daemon=True).start()

    try:
        from apscheduler.schedulers.background import BackgroundScheduler
    except ImportError:
        print("⚠️ APScheduler no disponible, scheduler no iniciado.")
        return

    scheduler = BackgroundScheduler(timezone=TZ_OFFSET)
    for idx_h, (h, m, job_id) in enumerate([
        (3, 0, "meditacion_diaria_0300"),
        (3, 15, "meditacion_diaria_0315"),
        (4, 0, "meditacion_diaria_0400"),
        (6, 0, "meditacion_diaria_0600"),
    ]):
        scheduler.add_job(
            programar_meditacion_diaria,
            "cron",
            hour=h,
            minute=m,
            id=job_id,
            replace_existing=True,
            misfire_grace_time=1800,
            coalesce=True,
        )
    scheduler.start()
    _SCHEDULER_INSTANCE = scheduler
    print("⏰ Scheduler configurado: Publicación diaria 03:00 AM + respaldos 03:15/04:00/06:00 AM (máx 1 vez/día)")

# ----------------------------------------------------------------------
#  6. Ejecutar directamente para pruebas
# ----------------------------------------------------------------------
if __name__ == "__main__":
    programar_meditacion_diaria()
