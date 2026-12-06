import asyncio
import datetime
import io
import json
import os
import random
import re
import hmac
import secrets
import socket
import sys
import time
from collections import OrderedDict, deque
from aiohttp import web
from telethon import TelegramClient, errors, events, functions, types
from telethon.tl.types import PeerChannel, User

APK = os.environ.get('TELETOK_APK') == '1'
DATOS = os.environ.get('TELETOK_DATOS') or os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(DATOS, 'config_teletok.json')


def _leer_config():
    try:
        with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _guardar_config(**cambios):
    d = _leer_config()
    for k, v in cambios.items():
        if v in (None, '', 0):
            d.pop(k, None)
        else:
            d[k] = v
    try:
        with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
            json.dump(d, f)
        try:
            os.chmod(CONFIG_PATH, 0o600)
        except OSError:
            pass
    except OSError:
        pass


def _cargar_credenciales():
    """Orden: variables TG_API_ID / TG_API_HASH, luego config_teletok.json; en PC se piden por consola."""
    api_id = os.environ.get('TG_API_ID', '').strip()
    api_hash = os.environ.get('TG_API_HASH', '').strip()
    if not (api_id and api_hash):
        try:
            import credenciales   # lo genera preparar.py al compilar el APK
            api_id, api_hash = str(credenciales.API_ID).strip(), str(credenciales.API_HASH).strip()
        except Exception:
            pass
    if not (api_id and api_hash):
        d = _leer_config()
        api_id = str(d.get('api_id', '')).strip()
        api_hash = str(d.get('api_hash', '')).strip()
    if not (api_id and api_hash):
        if APK:
            return 0, ''          # la app los pide en su primera pantalla
        print("Primera ejecucion: escribe las credenciales de https://my.telegram.org (se guardan en config_teletok.json).")
        try:
            api_id = input("API_ID: ").strip()
            api_hash = input("API_HASH: ").strip()
        except EOFError:
            raise SystemExit("Faltan las credenciales. Define TG_API_ID y TG_API_HASH o crea config_teletok.json con api_id y api_hash.")
        _guardar_config(api_id=api_id, api_hash=api_hash)
    try:
        return int(api_id), api_hash
    except ValueError:
        raise SystemExit("API_ID debe ser un numero. Revisa config_teletok.json o la variable TG_API_ID.")


API_ID, API_HASH = _cargar_credenciales()
def _grupo_inicial():
    v = os.environ.get('TG_GRUPO_ORIGEN', '').strip()
    if v:
        return int(v)
    g = _leer_config().get('grupo')
    if g:
        return int(g)
    return 0 if APK else -1004470442848


GRUPO_ORIGEN = _grupo_inicial()
PUERTO = int(os.environ.get('PORT', '8765'))

CACHE_DIR = os.path.join(DATOS, 'cache_teletok')
THUMBS_DIR = os.path.join(CACHE_DIR, 'thumbs')
AVATARS_DIR = os.path.join(CACHE_DIR, 'avatars')
MEDIA_DIR = os.path.join(CACHE_DIR, 'media')
for d in (THUMBS_DIR, AVATARS_DIR, MEDIA_DIR):
    os.makedirs(d, exist_ok=True)

def _kwargs_cliente():
    kw = {'connection_retries': 10, 'retry_delay': 2, 'auto_reconnect': True, 'request_retries': 5, 'timeout': 20}
    if APK and _leer_config().get('transporte') == 'ofuscado':
        try:
            from telethon.network import ConnectionTcpObfuscated
            kw['connection'] = ConnectionTcpObfuscated      # ayuda en redes que bloquean Telegram
        except Exception:
            pass
    return kw


client = TelegramClient(os.path.join(DATOS, 'sesion_telegram'), API_ID, API_HASH, **_kwargs_cliente()) if API_ID else None
_handler_nuevo = None

entidad_grupo = None
mi_usuario_id = 0
todos_los_items = []
items_por_id = {}
items_por_usuario = {}
usuarios_info = {}
fotos_perfil_cache = {}
thumbs_cache = {}
amigos_ids = set()
guardados_ids = set()
afinidad_autores = {}  # uid -> puntaje de afinidad
ESTADO_USUARIO_PATH = os.path.join(CACHE_DIR, 'estado_usuario.json')
estado_usuario = {'siguiendo': [], 'me_gusta': [], 'historial': [], 'bloqueados': [], 'silenciados': [], 'favoritos': []}
def cargar_estado_usuario():
    global estado_usuario
    try:
        with open(ESTADO_USUARIO_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
        for k in estado_usuario:
            estado_usuario[k] = list(dict.fromkeys(int(x) for x in data.get(k, []) if str(x).lstrip('-').isdigit()))
    except (OSError, ValueError, TypeError):
        pass
def guardar_estado_usuario():
    tmp = ESTADO_USUARIO_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(estado_usuario, f, ensure_ascii=False, indent=2)
    os.replace(tmp, ESTADO_USUARIO_PATH)
cargar_estado_usuario()

COLECCIONES_PATH = os.path.join(CACHE_DIR, 'colecciones.json')
NOTIF_PATH = os.path.join(CACHE_DIR, 'notificaciones.json')
colecciones = {}
notificaciones = []


def _leer_json(path, defecto):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return defecto


def _escribir_json(path, data):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def cargar_colecciones():
    d = _leer_json(COLECCIONES_PATH, {})
    colecciones.clear()
    if isinstance(d, dict):
        for k, v in d.items():
            colecciones[str(k)] = [int(x) for x in v if str(x).lstrip('-').isdigit()]


def guardar_colecciones():
    _escribir_json(COLECCIONES_PATH, colecciones)


def cargar_notificaciones():
    d = _leer_json(NOTIF_PATH, [])
    notificaciones[:] = d if isinstance(d, list) else []


def guardar_notificaciones():
    del notificaciones[:-200]
    _escribir_json(NOTIF_PATH, notificaciones)


def _texto_notif(tipo, nombre, n):
    if tipo == 'publicacion':
        return f"{nombre} publicó algo nuevo" if n <= 1 else f"{nombre} publicó {n} cosas nuevas"
    return nombre


def crear_notificacion(tipo, uid, nombre, msg_id):
    ahora = datetime.datetime.now().isoformat(timespec='seconds')
    for n in notificaciones:
        # Agrupa repetidas: misma persona y tipo aun sin leer
        if n['tipo'] == tipo and n['uid'] == uid and not n['leida']:
            n['n'] += 1
            n['msg_id'] = msg_id
            n['ts'] = ahora
            n['texto'] = _texto_notif(tipo, nombre, n['n'])
            guardar_notificaciones()
            return
    nuevo_id = max([n['id'] for n in notificaciones] + [0]) + 1
    notificaciones.append({
        'id': nuevo_id, 'tipo': tipo, 'uid': uid, 'msg_id': msg_id, 'n': 1,
        'texto': _texto_notif(tipo, nombre, 1), 'ts': ahora, 'leida': False
    })
    guardar_notificaciones()


cargar_colecciones()
cargar_notificaciones()

# --- Feed adaptable: afinidad persistente por creador y por hashtag ---
AFINIDAD_PATH = os.path.join(CACHE_DIR, 'afinidad.json')
afinidad_tags = {}
_ultimo_guardado_afinidad = 0.0


def extraer_tags(texto):
    return set(t.lower() for t in re.findall(r'#\w+', texto or ''))


def cargar_afinidad():
    d = _leer_json(AFINIDAD_PATH, {})
    if not isinstance(d, dict):
        return
    for k, v in (d.get('autores') or {}).items():
        try:
            afinidad_autores[int(k)] = float(v)
        except (ValueError, TypeError):
            pass
    for k, v in (d.get('tags') or {}).items():
        try:
            afinidad_tags[str(k)] = float(v)
        except (ValueError, TypeError):
            pass


def guardar_afinidad(forzar=False):
    global _ultimo_guardado_afinidad
    ahora = time.time()
    if not forzar and ahora - _ultimo_guardado_afinidad < 10:
        return
    _ultimo_guardado_afinidad = ahora
    top_tags = dict(sorted(afinidad_tags.items(), key=lambda kv: -abs(kv[1]))[:300])
    try:
        _escribir_json(AFINIDAD_PATH, {
            'autores': {str(k): round(v, 2) for k, v in afinidad_autores.items()},
            'tags': {k: round(v, 2) for k, v in top_tags.items()}
        })
    except OSError:
        pass


def registrar_tags(it, puntos):
    for t in extraer_tags(it.get('caption')):
        afinidad_tags[t] = max(-5.0, min(20.0, afinidad_tags.get(t, 0.0) + puntos))
    guardar_afinidad()


cargar_afinidad()


# --- Ajustes del usuario ---
AJUSTES_PATH = os.path.join(CACHE_DIR, 'ajustes.json')
AJUSTES_DEFECTO = {'pestana_inicial': 'parati', 'autoplay': True, 'notif_publicaciones': True, 'cache_max_mb': 1500, 'historias_horas': 24}
PESTANAS_VALIDAS = {'parati', 'siguiendo', 'amigos', 'recientes'}
ajustes = dict(AJUSTES_DEFECTO)


def validar_ajustes(d):
    out = {}
    if not isinstance(d, dict):
        return out
    if d.get('pestana_inicial') in PESTANAS_VALIDAS:
        out['pestana_inicial'] = d['pestana_inicial']
    for k in ('autoplay', 'notif_publicaciones'):
        if isinstance(d.get(k), bool):
            out[k] = d[k]
    if d.get('historias_horas') in (24, 72, 168):
        out['historias_horas'] = d['historias_horas']
    v = d.get('cache_max_mb')
    if isinstance(v, int) and not isinstance(v, bool) and 200 <= v <= 20000:
        out['cache_max_mb'] = v
    return out


def guardar_ajustes():
    try:
        _escribir_json(AJUSTES_PATH, ajustes)
    except OSError:
        pass


ajustes.update(validar_ajustes(_leer_json(AJUSTES_PATH, {})))

# --- Comentarios (fijados y respuestas) y reportes ---
COMENT_EXTRA_PATH = os.path.join(CACHE_DIR, 'comentarios_extra.json')
REPORTES_PATH = os.path.join(CACHE_DIR, 'reportes.json')
comentarios_extra = {'fijados': {}, 'respuestas': {}}
reportes = []


def cargar_comentarios_extra():
    d = _leer_json(COMENT_EXTRA_PATH, {})
    if isinstance(d, dict):
        for clave in ('fijados', 'respuestas'):
            v = d.get(clave)
            if isinstance(v, dict):
                comentarios_extra[clave] = {str(k): int(x) for k, x in v.items() if str(x).lstrip('-').isdigit()}


def guardar_comentarios_extra():
    try:
        _escribir_json(COMENT_EXTRA_PATH, comentarios_extra)
    except OSError:
        pass


def cargar_reportes():
    d = _leer_json(REPORTES_PATH, [])
    reportes[:] = d if isinstance(d, list) else []


def guardar_reportes():
    del reportes[:-500]
    try:
        _escribir_json(REPORTES_PATH, reportes)
    except OSError:
        pass


cargar_comentarios_extra()
cargar_reportes()

# --- Registro de errores y metricas ---
ERRORES_LOG = os.path.join(CACHE_DIR, 'errores.log')
errores_recientes = deque(maxlen=100)
latencias = {'media': deque(maxlen=100), 'api': deque(maxlen=100)}
sesiones = {}
INICIO = time.time()


def registrar_error(origen, exc):
    linea = f"{datetime.datetime.now().isoformat(timespec='seconds')} [{origen}] {type(exc).__name__}: {exc}"
    errores_recientes.append(linea)
    try:
        if os.path.exists(ERRORES_LOG) and os.path.getsize(ERRORES_LOG) > 512 * 1024:
            os.replace(ERRORES_LOG, ERRORES_LOG + '.1')
        with open(ERRORES_LOG, 'a', encoding='utf-8') as f:
            f.write(linea + '\n')
    except OSError:
        pass


# --- Seguridad: token de acceso para quien no es este mismo equipo + limite de solicitudes ---
TOKEN_PATH = os.path.join(CACHE_DIR, 'token.txt')
TOKEN_REQUERIDO = os.environ.get('TELETOK_SIN_TOKEN', '') != '1'


def _obtener_token():
    t = os.environ.get('TELETOK_TOKEN', '').strip()
    if t:
        return t
    try:
        with open(TOKEN_PATH, 'r', encoding='utf-8') as f:
            t = f.read().strip()
        if len(t) >= 16:
            return t
    except OSError:
        pass
    t = secrets.token_urlsafe(24)
    try:
        with open(TOKEN_PATH, 'w', encoding='utf-8') as f:
            f.write(t)
    except OSError:
        pass
    return t


TOKEN = _obtener_token()
_ventanas = {}


def _permitir(clave, limite, ventana):
    ahora = time.time()
    if len(_ventanas) > 2000:
        _ventanas.clear()
    dq = _ventanas.setdefault(clave, deque())
    while dq and ahora - dq[0] > ventana:
        dq.popleft()
    if len(dq) >= limite:
        return False
    dq.append(ahora)
    return True


# --- Control de cache en disco y memoria ---
def _archivos_cache():
    res = []
    for d, nombre_dir in ((THUMBS_DIR, 'thumbs'), (AVATARS_DIR, 'avatars'), (MEDIA_DIR, 'media')):
        try:
            for nombre in os.listdir(d):
                ruta = os.path.join(d, nombre)
                try:
                    st = os.stat(ruta)
                except OSError:
                    continue
                if os.path.isfile(ruta):
                    res.append((st.st_mtime, st.st_size, ruta, nombre_dir))
        except OSError:
            pass
    return res


def limpiar_cache_disco(max_mb):
    """Borra lo mas antiguo hasta quedar bajo el limite. Devuelve bytes liberados."""
    archivos = sorted(_archivos_cache())
    total = sum(a[1] for a in archivos)
    limite = max_mb * 1024 * 1024
    liberado = 0
    for _, tam, ruta, _ in archivos:
        if total <= limite:
            break
        try:
            os.remove(ruta)
            total -= tam
            liberado += tam
        except OSError:
            pass
    return liberado


def limpiar_temporales():
    ahora = time.time()
    try:
        for nombre in os.listdir(CACHE_DIR):
            if nombre.endswith('.tmp'):
                ruta = os.path.join(CACHE_DIR, nombre)
                try:
                    if ahora - os.stat(ruta).st_mtime > 3600:
                        os.remove(ruta)
                except OSError:
                    pass
    except OSError:
        pass


def recortar_caches_ram(maximo=800):
    for d in (thumbs_cache, fotos_perfil_cache):
        while len(d) > maximo:
            d.pop(next(iter(d)))


def memoria_proceso_mb():
    try:
        import psutil
        return round(psutil.Process().memory_info().rss / 1048576, 1)
    except Exception:
        pass
    try:
        import resource
        r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(r / (1048576 if sys.platform == 'darwin' else 1024), 1)
    except Exception:
        return None

MAX_RAM_BYTES = 120 * 1024 * 1024  # Limite estricto de 120 MB en RAM
videos_ram_cache = OrderedDict()
ram_cache_actual = 0

estado_conexion = "Iniciando cliente de Telegram..."
indexacion_completa = False


def put_ram_cache(key, data: bytes):
    global ram_cache_actual
    if not data or len(data) > MAX_RAM_BYTES // 2:
        return
    if key in videos_ram_cache:
        old = videos_ram_cache.pop(key)
        ram_cache_actual -= len(old)
    while ram_cache_actual + len(data) > MAX_RAM_BYTES and videos_ram_cache:
        _, evicted = videos_ram_cache.popitem(last=False)
        ram_cache_actual -= len(evicted)
    videos_ram_cache[key] = data
    ram_cache_actual += len(data)


def get_ram_cache(key):
    if key in videos_ram_cache:
        videos_ram_cache.move_to_end(key)
        return videos_ram_cache[key]
    return None


def registrar_afinidad(uid: int, puntos: float):
    if uid and uid > 0:
        afinidad_autores[uid] = max(-5.0, min(25.0, afinidad_autores.get(uid, 0.0) + puntos))
        guardar_afinidad()


def obtener_ips_locales():
    ips = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith('127.') and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip_p = s.getsockname()[0]
        s.close()
        if ip_p not in ips:
            ips.insert(0, ip_p)
    except Exception:
        pass
    return ips or ["127.0.0.1"]


def extraer_info_media(m):
    if not m or not m.media:
        return None
    if m.photo:
        return {
            'tipo': 'photo',
            'tam': round((m.file.size or 0) / (1024 * 1024), 2),
            'duracion': 0,
            'w': getattr(m.file, 'width', 0) or 0,
            'h': getattr(m.file, 'height', 0) or 0,
            'tiene_audio': False,
            'titulo_audio': ''
        }
    if m.video and not getattr(m, 'gif', False) and not getattr(m, 'sticker', False):
        titulo_audio = ''
        if getattr(m, 'document', None) and getattr(m.document, 'attributes', None):
            for attr in m.document.attributes:
                if hasattr(attr, 'title') and attr.title:
                    titulo_audio = attr.title
                    break
        return {
            'tipo': 'video',
            'tam': round((m.file.size or 0) / (1024 * 1024), 1),
            'duracion': int(getattr(m.file, 'duration', 0) or 0),
            'w': getattr(m.file, 'width', 0) or 0,
            'h': getattr(m.file, 'height', 0) or 0,
            'tiene_audio': True,
            'titulo_audio': titulo_audio
        }
    if m.document:
        mime = (m.file.mime_type or '').lower()
        if mime.startswith('video/') and not getattr(m, 'gif', False) and not getattr(m, 'sticker', False):
            return {
                'tipo': 'video',
                'tam': round((m.file.size or 0) / (1024 * 1024), 1),
                'duracion': int(getattr(m.file, 'duration', 0) or 0),
                'w': getattr(m.file, 'width', 0) or 0,
                'h': getattr(m.file, 'height', 0) or 0,
                'tiene_audio': True,
                'titulo_audio': ''
            }
        if mime.startswith('image/'):
            return {
                'tipo': 'photo',
                'tam': round((m.file.size or 0) / (1024 * 1024), 2),
                'duracion': 0,
                'w': getattr(m.file, 'width', 0) or 0,
                'h': getattr(m.file, 'height', 0) or 0,
                'tiene_audio': False,
                'titulo_audio': ''
            }
    return None


def contar_reacciones(m):
    total = 0
    liked = False
    if getattr(m, 'reactions', None) and getattr(m.reactions, 'results', None):
        for r in m.reactions.results:
            total += getattr(r, 'count', 0)
            if getattr(r, 'chosen_order', None) is not None:
                liked = True
    return total, liked


def contar_comentarios(m):
    if getattr(m, 'replies', None):
        return getattr(m.replies, 'replies', 0) or 0
    return 0


def registrar_mensaje(m, al_inicio=False):
    if m.id in items_por_id:
        return None
    media_info = extraer_info_media(m)
    if not media_info:
        return None

    remitente = m.sender
    if isinstance(remitente, User):
        uid = remitente.id
        if getattr(remitente, 'deleted', False):
            nombre = "Cuenta eliminada"
            username = f"deleted_{uid}"
            inicial = "C"
            tiene_foto = False
        else:
            fn = getattr(remitente, 'first_name', '') or ''
            ln = getattr(remitente, 'last_name', '') or ''
            nombre = f"{fn} {ln}".strip() or f"Usuario {uid}"
            username = getattr(remitente, 'username', '') or f"id{uid}"
            inicial = (nombre[0] if nombre else "U").upper()
            tiene_foto = bool(getattr(remitente, 'photo', None))
    elif remitente is not None:
        uid = getattr(remitente, 'id', 0) or -1
        nombre = getattr(remitente, 'title', '') or "Grupo / Anonimo"
        username = getattr(remitente, 'username', '') or "grupo"
        inicial = (nombre[0] if nombre else "G").upper()
        tiene_foto = bool(getattr(remitente, 'photo', None))
    else:
        uid = -1
        nombre = "Grupo / Anonimo"
        username = "anonimo"
        inicial = "G"
        tiene_foto = False

    reacciones, liked = contar_reacciones(m)
    comentarios = contar_comentarios(m)
    vistas = getattr(m, 'views', 0) or 0
    fecha_iso = m.date.strftime('%Y-%m-%d') if m.date else ''
    fecha_txt = m.date.strftime('%d/%m/%Y') if m.date else ''
    caption = (m.message or '').strip()

    if liked:
        registrar_afinidad(uid, 2.0)

    item = {
        'id': m.id,
        'uid': uid,
        'nombre': nombre,
        'username': username,
        'inicial': inicial,
        'tiene_foto': tiene_foto,
        'tipo': media_info['tipo'],
        'tam': media_info['tam'],
        'duracion': media_info['duracion'],
        'w': media_info['w'],
        'h': media_info['h'],
        'tiene_audio': media_info['tiene_audio'],
        'titulo_audio': media_info['titulo_audio'],
        'reacciones': reacciones,
        'liked': liked,
        'comentarios': comentarios,
        'vistas': vistas,
        'fecha_iso': fecha_iso,
        'hora': (m.date.astimezone().hour if m.date else 0),
        'ts': int(m.date.timestamp()) if m.date else 0,
        'fecha': fecha_txt,
        'caption': caption,
        'guardado': m.id in guardados_ids,
        'msg': m
    }

    items_por_id[m.id] = item
    if al_inicio:
        todos_los_items.insert(0, item)
    else:
        todos_los_items.append(item)

    if uid not in usuarios_info:
        usuarios_info[uid] = {
            'uid': uid,
            'nombre': nombre,
            'username': username,
            'inicial': inicial,
            'tiene_foto': tiene_foto,
            'bio': None,
            'entity': remitente
        }
    if al_inicio:
        items_por_usuario.setdefault(uid, []).insert(0, item)
    else:
        items_por_usuario.setdefault(uid, []).append(item)
    return item


async def tarea_conectar_e_indexar():
    global entidad_grupo, mi_usuario_id, estado_conexion, indexacion_completa, _handler_nuevo
    try:
        estado_conexion = "Autenticando sesion con Telegram..."
        if APK:
            await asyncio.wait_for(client.connect(), timeout=30)
            if not await client.is_user_authorized():
                raise RuntimeError("La sesion no esta iniciada")
        else:
            await asyncio.wait_for(client.start(), timeout=20)
        me = await client.get_me()
        mi_usuario_id = me.id if me else 0

        estado_conexion = "Localizando grupo..."
        channel_id = int(str(GRUPO_ORIGEN).replace('-100', ''))
        try:
            entidad_grupo = await asyncio.wait_for(client.get_entity(PeerChannel(channel_id)), timeout=15)
        except Exception:
            async for d in client.iter_dialogs(limit=300):
                if d.id == GRUPO_ORIGEN:
                    entidad_grupo = d.entity
                    break

        if not entidad_grupo:
            estado_conexion = f"No se encontro el grupo {GRUPO_ORIGEN}. Verifica que tu cuenta este dentro."
            print(estado_conexion)
            return

        # Escuchar mensajes nuevos en vivo dentro del grupo origen
        if _handler_nuevo is not None:
            client.remove_event_handler(_handler_nuevo)

        @client.on(events.NewMessage(chats=entidad_grupo))
        async def on_nuevo_mensaje(event):
            nuevo = registrar_mensaje(event.message, al_inicio=True)
            if nuevo:
                print(f"[EN VIVO] Nuevo archivo multimedia recibido: #{nuevo['id']} de {nuevo['nombre']}")
                if ((nuevo['uid'] in estado_usuario['siguiendo'] or nuevo['uid'] in estado_usuario['favoritos'])
                        and nuevo['uid'] != mi_usuario_id
                        and ajustes.get('notif_publicaciones', True)
                        and nuevo['uid'] not in estado_usuario['silenciados']
                        and nuevo['uid'] not in estado_usuario['bloqueados']):
                    crear_notificacion('publicacion', nuevo['uid'], nuevo['nombre'], nuevo['id'])

        _handler_nuevo = on_nuevo_mensaje
        estado_conexion = "Cargando publicaciones..."
        contador = 0
        async for m in client.iter_messages(entidad_grupo, limit=None):
            registrar_mensaje(m)
            contador += 1
            if contador == 25:
                asyncio.create_task(cargar_amigos_privados())
            if contador % 250 == 0:
                await asyncio.sleep(0.05)

        if contador < 25:
            await cargar_amigos_privados()

        indexacion_completa = True
        estado_conexion = "Listo"
        print(f"Indexacion completa: {len(todos_los_items)} archivos multimedia cargados.")
    except asyncio.TimeoutError:
        estado_conexion = "Tiempo agotado conectando con Telegram. Revisa tu internet o cierra otras ventanas de Python."
        print(estado_conexion)
    except Exception as e:
        estado_conexion = f"Error de conexion: {e}"
        print(estado_conexion)


async def cargar_amigos_privados():
    try:
        async for d in client.iter_dialogs(limit=150):
            if d.is_user and isinstance(d.entity, User) and not d.entity.bot and d.entity.id != mi_usuario_id:
                amigos_ids.add(d.entity.id)
    except Exception:
        pass


def serializar_item(it):
    clean_channel = str(GRUPO_ORIGEN).replace('-100', '')
    return {
        'id': it['id'],
        'uid': it['uid'],
        'nombre': it['nombre'],
        'username': it['username'],
        'inicial': it['inicial'],
        'tiene_foto': it['tiene_foto'],
        'tipo': it['tipo'],
        'tam': it['tam'],
        'duracion': it['duracion'],
        'w': it['w'],
        'h': it['h'],
        'tiene_audio': it['tiene_audio'],
        'titulo_audio': it['titulo_audio'],
        'reacciones': it['reacciones'],
        'liked': it['liked'],
        'guardado': it['id'] in guardados_ids,
        'comentarios': it['comentarios'],
        'vistas': it['vistas'],
        'fecha': it['fecha'],
        'ts': it.get('ts', 0),
        'caption': it['caption'],
        'channel_id': clean_channel
    }


feed_cache = OrderedDict()


def diversificar(items, max_seguidos=2):
    """Evita que haya mas de `max_seguidos` publicaciones seguidas del mismo usuario.
    Conserva el orden original y solo adelanta una publicacion de otro usuario cuando hace falta;
    comprueba que lo que queda siga pudiendo intercalarse (si un usuario domina, lo reparte antes)."""
    k = max_seguidos
    pend = list(items)
    cnt = {}
    for x in pend:
        cnt[x['uid']] = cnt.get(x['uid'], 0) + 1
    res = []
    run_uid, run_len = None, 0

    def factible(x):
        u = x['uid']
        total = len(pend) - 1
        nueva_racha = run_len + 1 if u == run_uid else 1
        for v, c in cnt.items():
            cv = c - 1 if v == u else c
            if cv <= 0:
                continue
            cupo = k * (total - cv + 1) - (nueva_racha if v == u else 0)
            if cv > cupo:
                return False
        return True

    while pend:
        elegido = None
        for i, x in enumerate(pend[:300]):
            if x['uid'] == run_uid and run_len >= k:
                continue
            if factible(x):
                elegido = i
                break
        if elegido is None:
            elegido = next((i for i, x in enumerate(pend) if not (x['uid'] == run_uid and run_len >= k)), 0)
        x = pend.pop(elegido)
        cnt[x['uid']] -= 1
        if cnt[x['uid']] == 0:
            del cnt[x['uid']]
        if x['uid'] == run_uid:
            run_len += 1
        else:
            run_uid, run_len = x['uid'], 1
        res.append(x)
    return res


def intercalar_usuarios(items):
    """Reparte las publicaciones de cada usuario a lo largo de todo el feed (Juan, Lucas, Pedro, Elias...).
    Cada usuario aparece espaciado de forma uniforme segun cuantas publicaciones tiene, y despues se
    garantiza que no salgan seguidas de la misma persona mientras haya otras con las que intercalar."""
    if len(items) < 3:
        return list(items)
    grupos = {}
    for it in items:
        grupos.setdefault(it['uid'], []).append(it)
    if len(grupos) == 1:
        return list(items)
    marcas = []
    for uid, lst in grupos.items():
        n = len(lst)
        bono = max(0.0, afinidad_autores.get(uid, 0.0))
        desfase = random.random() / (1.0 + bono / 6.0)   # mas afinidad => entra antes
        for j, it in enumerate(lst):
            marcas.append(((j + desfase) / n, random.random(), it))
    marcas.sort(key=lambda x: (x[0], x[1]))
    ordenados = [x[2] for x in marcas]
    total = len(ordenados)
    mayor = max(len(l) for l in grupos.values())
    k = max(1, -(-mayor // (total - mayor + 1)))
    return diversificar(ordenados, k)


def ordenar_por_afinidad(items):
    vistos = set(estado_usuario['historial'][-200:])
    favs = set(estado_usuario['favoritos'])
    sigs = set(estado_usuario['siguiendo'])

    def puntaje(it):
        score = random.random() * 3.0
        score += afinidad_autores.get(it['uid'], 0.0) * 1.6
        if it['uid'] in favs:
            score += 4.0
        if it['uid'] in sigs:
            score += 3.0  # lo que sigues tambien aparece en Para ti
        tags = extraer_tags(it.get('caption'))
        if tags:
            score += min(sum(afinidad_tags.get(t, 0.0) for t in tags), 12.0) * 0.9
        if it['liked']:
            score += 1.5
        if it['h'] > 0 and it['w'] > 0 and it['h'] > it['w']:
            score += 1.8  # Prioriza formato vertical
        if it['tipo'] == 'video' and 5 <= it['duracion'] <= 90:
            score += 1.2
        score += min(it['reacciones'] * 0.25, 3.0)
        if it['id'] in vistos:
            score -= 3.0  # evita repetir lo visto hace poco
        return score

    return sorted(items, key=puntaje, reverse=True)


HTML_APP = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<title>TeleTok</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; user-select: none; -webkit-tap-highlight-color: transparent; }
  ::-webkit-scrollbar { display: none; width: 0; height: 0; }
  html, body {
    background: #000;
    color: #fff;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    width: 100vw;
    height: 100vh;
    overflow: hidden;
    display: flex;
    justify-content: center;
    align-items: center;
  }
  .app-shell {
    position: relative;
    height: 100vh;
    aspect-ratio: 9 / 16;
    max-width: 100vw;
    background: #050505;
    overflow: hidden;
    box-shadow: 0 0 60px rgba(0,0,0,0.95);
  }
  .glass {
    background: linear-gradient(135deg, rgba(255,255,255,0.14), rgba(255,255,255,0.04));
    backdrop-filter: blur(22px) saturate(180%);
    -webkit-backdrop-filter: blur(22px) saturate(180%);
    border: 1px solid rgba(255,255,255,0.18);
    box-shadow: 0 8px 32px rgba(0,0,0,0.35), inset 0 1px 0 rgba(255,255,255,0.22);
  }
  .top-bar {
    position: absolute;
    top: 14px; left: 12px; right: 12px;
    z-index: 30;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 6px 10px;
    border-radius: 999px;
    transition: opacity 0.25s ease, transform 0.25s ease;
  }
  .top-tabs {
    display: flex;
    align-items: center;
    gap: 12px;
    margin: 0 auto;
  }
  .top-tab {
    font-size: 13px;
    font-weight: 600;
    color: rgba(255,255,255,0.62);
    cursor: pointer;
    padding: 4px 5px;
    position: relative;
    transition: color 0.2s;
  }
  .top-tab.active {
    color: #fff;
    font-weight: 700;
  }
  .top-tab.active::after {
    content: "";
    position: absolute;
    bottom: -1px; left: 20%; right: 20%;
    height: 2px;
    background: #fff;
    border-radius: 2px;
  }
  .icon-btn-mini {
    width: 32px; height: 32px;
    border-radius: 50%;
    display: flex; align-items: center; justify-content: center;
    cursor: pointer;
    background: rgba(255,255,255,0.08);
    border: 1px solid rgba(255,255,255,0.14);
    color: #fff;
    flex-shrink: 0;
  }
  .floating-mute {
    position: absolute;
    top: 108px; right: 14px;
    z-index: 60;
    width: 34px; height: 34px;
    border-radius: 50%;
    display: flex; align-items: center; justify-content: center;
    cursor: pointer;
    color: #fff;
    opacity: 0.78;
  }
  body.ui-hidden .top-bar,
  body.ui-hidden .bottom-nav,
  body.ui-hidden .info-left,
  body.ui-hidden .actions-right,
  body.ui-hidden .profile-back-bar,
  body.ui-hidden .floating-mute,

  /* Barra de busqueda desplegable */
  .search-overlay {
    position: absolute;
    top: 14px; left: 12px; right: 12px;
    z-index: 45;
    border-radius: 22px;
    padding: 10px 12px;
    display: none;
    flex-direction: column;
    gap: 8px;
  }
  .search-overlay.open { display: flex; }
  body.search-open .top-bar { opacity:0; pointer-events:none; }
  .profile-tabs {display:flex;position:sticky;top:56px;z-index:8;margin:0 10px 8px;padding:5px;border-radius:999px;gap:3px}
  .profile-tab {flex:1;min-width:0;padding:8px 3px;border:0;border-radius:999px;background:transparent;color:rgba(255,255,255,.65);font-size:10px;font-weight:700;cursor:pointer}
  .profile-tab.active {color:#111;background:#fff}
  .follow-btn {border:1px solid rgba(255,255,255,.55);background:rgba(255,90,79,.88);color:#fff;border-radius:999px;padding:4px 11px;font-size:11px;font-weight:700;cursor:pointer}
  .avatar-wrap {overflow:visible}
  .avatar-wrap > img {border-radius:50%}

  /* ===== v52: negro profundo + cristal gris + coral ===== */
  html, body, .app-shell {background:#000}
  .glass {
    background: linear-gradient(135deg, rgba(120,122,128,0.26), rgba(60,62,68,0.14));
    border: 1px solid rgba(255,255,255,0.12);
    box-shadow: 0 8px 28px rgba(0,0,0,0.55), inset 0 1px 0 rgba(255,255,255,0.12);
  }
  .profile-tab.active {background:#ff5a4f;color:#fff}
  .profile-tab {font-size:9.5px}
  .tool-btn {position:absolute;right:14px;z-index:60;min-width:34px;height:34px;padding:0 8px;border-radius:999px;
    display:flex;align-items:center;justify-content:center;gap:4px;color:#fff;font-size:11px;font-weight:700;
    cursor:pointer;opacity:.78;transition:opacity .2s,transform .15s}
  .tool-btn:hover{opacity:1} .tool-btn:active{transform:scale(.9)}
  #btnVel{top:150px} #btnCine{top:192px}
  body.ui-hidden #btnVel{opacity:0!important;pointer-events:none}
  .seg-row {grid-column:1/-1;display:flex;align-items:center;gap:12px;padding:10px 12px;border-radius:16px;
    margin:0 0 8px;cursor:pointer;color:#fff}
  .seg-avatar {width:44px;height:44px;border-radius:50%;overflow:hidden;display:flex;align-items:center;
    justify-content:center;background:rgba(255,255,255,.12);font-weight:700;flex:none}
  .seg-avatar img {width:100%;height:100%;object-fit:cover}
  .seg-info {flex:1;min-width:0}
  .seg-name {font-size:13px;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .seg-sub {font-size:11px;color:rgba(255,255,255,.6)}
  .seg-btn {border:1px solid rgba(255,255,255,.35);background:transparent;color:#fff;border-radius:999px;
    padding:5px 12px;font-size:11px;font-weight:700;cursor:pointer}

  /* ===== v53 ===== */
  .profile-tabs {overflow-x:auto;scrollbar-width:none}
  .profile-tabs::-webkit-scrollbar {display:none}
  .profile-tab {flex:0 0 auto;padding:8px 11px}
  .search-overlay {max-height:72%;overflow-y:auto}
  .filter-chips {flex-wrap:wrap}
  .search-sec {font-size:10px;font-weight:700;color:rgba(255,255,255,.55);text-transform:uppercase;letter-spacing:.04em;display:flex;justify-content:space-between;align-items:center;margin-top:4px}
  .search-sec button {background:none;border:0;color:#ff5a4f;font-size:10px;font-weight:700;cursor:pointer}
  .creator-input {background:rgba(0,0,0,.35);border:1px solid rgba(255,255,255,.2);border-radius:12px;color:#fff;padding:7px 10px;font-size:12px;outline:none}
  #btnNotif {top:66px}
  body.ui-hidden #btnNotif {opacity:0!important;pointer-events:none}
  .badge {position:absolute;top:-3px;right:-3px;min-width:16px;height:16px;border-radius:8px;background:#ff5a4f;color:#fff;font-size:9px;font-weight:700;display:none;align-items:center;justify-content:center;padding:0 4px}
  .badge.show {display:flex}
  .sheet {position:absolute;left:0;right:0;bottom:0;max-height:70%;z-index:75;border-top-left-radius:24px;border-top-right-radius:24px;display:none;flex-direction:column;overflow:hidden;background:rgba(18,18,20,.94);color:#fff}
  .sheet.open {display:flex}
  .sheet-head {display:flex;justify-content:space-between;align-items:center;padding:14px 18px;border-bottom:1px solid rgba(255,255,255,.12);font-size:14px;font-weight:700}
  .sheet-head .acc {display:flex;gap:12px}
  .sheet-head button {background:none;border:0;color:#fff;font-size:12px;cursor:pointer}
  .sheet-body {flex:1;overflow-y:auto;padding:8px 12px 16px}
  .notif-row {display:flex;gap:10px;align-items:center;padding:10px 6px;border-radius:12px;cursor:pointer}
  .notif-row.nueva {background:rgba(255,90,79,.12)}
  .notif-dot {width:8px;height:8px;border-radius:50%;background:#ff5a4f;flex:none}
  .notif-dot.leida {background:transparent}
  .notif-txt {flex:1;font-size:12.5px}
  .notif-time {font-size:10px;color:rgba(255,255,255,.5);margin-top:2px}
  .notif-x {background:none;border:0;color:rgba(255,255,255,.5);font-size:14px;cursor:pointer}
  .coll-cover {width:48px;height:48px;border-radius:10px;object-fit:cover;background:rgba(255,255,255,.1);flex:none}
  .coll-opt {display:flex;justify-content:space-between;align-items:center;padding:12px 6px;font-size:13px;cursor:pointer;border-bottom:1px solid rgba(255,255,255,.08)}
  .coll-opt .ck {color:#ff5a4f;font-weight:700}
  .mini-btn {border:1px solid rgba(255,255,255,.3);background:transparent;color:#fff;border-radius:999px;padding:4px 10px;font-size:11px;font-weight:700;cursor:pointer}
  .mini-btn.coral {background:#ff5a4f;border-color:#ff5a4f}
  .set-sec {font-size:10px;font-weight:700;color:rgba(255,255,255,.55);text-transform:uppercase;letter-spacing:.04em;margin:14px 0 6px}
  .set-row {display:flex;justify-content:space-between;align-items:center;gap:8px;padding:6px 0;font-size:13px}
  .c-acts {display:flex;flex-wrap:wrap;gap:12px;margin-top:4px;font-size:11px;color:rgba(255,255,255,.6)}
  .c-acts button {background:none;border:0;color:inherit;font-size:11px;cursor:pointer;padding:0}
  .c-acts button.on {color:#ff5a4f;font-weight:700}
  .c-badge {display:inline-block;background:#ff5a4f;color:#fff;border-radius:6px;padding:0 5px;font-size:9px;font-weight:700;vertical-align:middle}
  .comment-reply {margin-left:38px}
  #btnPip {top:234px}
  body.ui-hidden #btnPip {opacity:0!important;pointer-events:none}
  /* ===== v57: herramientas al mantener pulsado, modo cine, perfil ===== */
  #toolsPanel {position:absolute;left:12px;right:12px;bottom:94px;z-index:60;display:flex;align-items:center;justify-content:space-around;padding:6px 10px;border-radius:999px;background:rgba(18,18,20,.78);border:1px solid rgba(255,255,255,.14);box-shadow:0 8px 24px rgba(0,0,0,.5),inset 0 1px 0 rgba(255,255,255,.1);-webkit-backdrop-filter:blur(16px);backdrop-filter:blur(16px);opacity:0;pointer-events:none;transform:translateY(10px);transition:opacity .2s,transform .2s}
  #toolsPanel.show {opacity:1;pointer-events:auto;transform:translateY(0)}
  #toolsPanel .tool-btn, #toolsPanel .floating-mute {position:relative;top:auto;right:auto;opacity:1;background:transparent;border:0;box-shadow:none;width:40px;height:40px;min-width:40px;padding:0;color:#fff}
  #toolsPanel #btnVel {color:#ff5a4f}
  body.ui-hidden #toolsPanel {left:auto;right:14px;bottom:58px;padding:0;background:none;border:0;box-shadow:none;-webkit-backdrop-filter:none;backdrop-filter:none;opacity:1;pointer-events:auto;transform:none}
  body.ui-hidden #toolsPanel > :not(#btnCine) {display:none}
  body.ui-hidden #btnCine {opacity:.7 !important;pointer-events:auto !important;background:rgba(18,18,20,.62)}
  body.perfil-abierto #toolsPanel {display:none !important}
  body.ui-hidden .progress-wrap {opacity:1 !important;pointer-events:auto !important;bottom:24px}
  body.perfil-abierto #mainFeed .progress-wrap {display:none}
  .profile-stats {gap:14px;padding:10px 14px;justify-content:center;max-width:calc(100% - 24px);box-sizing:border-box}
  .stat-box {min-width:0}
  .stat-num {font-size:15px}
  .busqueda-activa {position:relative;color:#ff5a4f}
  .busqueda-activa::after {content:'';position:absolute;top:4px;right:4px;width:7px;height:7px;border-radius:50%;background:#ff5a4f}
  /* ===== Historias ===== */
  #storyView {position:absolute;inset:0;z-index:95;background:#000;display:none;flex-direction:column;color:#fff}
  #storyView.open {display:flex}
  .story-bars {position:absolute;top:10px;left:10px;right:10px;display:flex;gap:4px;z-index:5}
  .story-bar {flex:1;height:3px;border-radius:3px;background:rgba(255,255,255,.28);overflow:hidden}
  .story-bar i {display:block;height:100%;width:0;background:#fff}
  .story-head {position:absolute;top:22px;left:12px;right:12px;display:flex;align-items:center;gap:10px;z-index:5}
  .story-av {width:34px;height:34px;border-radius:50%;overflow:hidden;background:rgba(255,255,255,.15);display:flex;align-items:center;justify-content:center;font-weight:700;flex:none}
  .story-av img {width:100%;height:100%;object-fit:cover}
  .story-meta {flex:1;min-width:0;display:flex;flex-direction:column;font-size:12px;line-height:1.25;text-shadow:0 1px 4px #000}
  .story-meta span {opacity:.75;font-size:11px}
  .story-x {background:none;border:0;color:#fff;font-size:20px;cursor:pointer;padding:4px 8px}
  .story-media {position:absolute;inset:0;display:flex;align-items:center;justify-content:center}
  .story-media video, .story-media img {width:100%;height:100%;object-fit:contain;background:#000}
  .story-zones {position:absolute;top:64px;bottom:100px;left:0;right:0;z-index:4;touch-action:none}
  .story-badge {position:absolute;top:74px;left:50%;transform:translateX(-50%);padding:5px 12px;border-radius:999px;background:rgba(18,18,20,.72);font-size:12px;font-weight:700;z-index:6;opacity:0;transition:opacity .15s;pointer-events:none}
  .story-badge.show {opacity:1}
  .story-reply {position:absolute;left:12px;right:12px;bottom:18px;z-index:6;display:flex;align-items:center;gap:6px;padding:6px 8px 6px 16px;border-radius:999px;background:rgba(18,18,20,.74);border:1px solid rgba(255,255,255,.16);-webkit-backdrop-filter:blur(16px);backdrop-filter:blur(16px)}
  .story-reply input {flex:1;min-width:0;background:transparent;border:0;outline:none;color:#fff;font-size:13px}
  .story-reply input::placeholder {color:rgba(255,255,255,.55)}
  .story-reply button {background:none;border:0;color:#fff;font-size:18px;cursor:pointer;width:34px;height:34px;border-radius:50%;flex:none}
  .story-reply button.on {color:#ff5a4f}
  .story-quick {position:absolute;left:12px;right:12px;bottom:68px;z-index:6;display:none;justify-content:space-around;padding:6px 10px;border-radius:999px;background:rgba(18,18,20,.82);border:1px solid rgba(255,255,255,.16)}
  .story-quick.show {display:flex}
  .story-quick button {background:none;border:0;font-size:24px;cursor:pointer}
  .ring {padding:3px;border-radius:50%;background:conic-gradient(#ff5a4f,#ffb0a8,#ff5a4f);flex:none}
  .ring.visto {background:rgba(255,255,255,.28)}
  .ring-in {width:58px;height:58px;border-radius:50%;background:#111;border:2px solid #000;overflow:hidden;display:flex;align-items:center;justify-content:center;color:#fff;font-weight:700;font-size:20px}
  .ring-in img {width:100%;height:100%;object-fit:cover}
  .hist-grid {display:grid;grid-template-columns:repeat(4,1fr);gap:14px 6px;padding:8px 4px}
  .hist-item {display:flex;flex-direction:column;align-items:center;gap:5px;cursor:pointer;color:#fff}
  .hist-item span {font-size:11px;max-width:72px;text-align:center;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .hist-item small {font-size:9px;color:rgba(255,255,255,.55)}
  .buf-spin {position:absolute;top:50%;left:50%;width:44px;height:44px;margin:-22px 0 0 -22px;border-radius:50%;border:3px solid rgba(255,255,255,.25);border-top-color:#ff5a4f;animation:girar .8s linear infinite;opacity:0;pointer-events:none;transition:opacity .15s;z-index:7}
  .buf-spin.on {opacity:1}
  @keyframes girar {to {transform:rotate(360deg)}}
  body.lite * {-webkit-backdrop-filter:none !important;backdrop-filter:none !important}
  body.lite .glass, body.lite .progress-wrap, body.lite #toolsPanel, body.lite .sheet {background:rgba(24,24,28,.92) !important}
  .caption-txt {cursor:pointer}
  .caption-txt.expanded {display:block;overflow:visible;-webkit-line-clamp:unset}
  .search-row {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .search-row input {
    flex: 1;
    background: rgba(0,0,0,0.35);
    border: 1px solid rgba(255,255,255,0.2);
    border-radius: 999px;
    padding: 7px 14px;
    color: #fff;
    font-size: 13px;
    outline: none;
  }
  .filter-chips {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
  }
  .chip {
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 600;
    background: rgba(255,255,255,0.1);
    color: rgba(255,255,255,0.75);
    border: 1px solid rgba(255,255,255,0.14);
    cursor: pointer;
  }
  .chip.active {
    background: #fff;
    color: #000;
  }

  /* Pildora de nuevos mensajes en vivo */

  .feed {
    width: 100%;
    height: 100%;
    overflow-y: scroll;
    scroll-snap-type: y mandatory;
    scrollbar-width: none;
  }
  .card {
    position: relative;
    width: 100%;
    height: 100%;
    scroll-snap-align: start;
    scroll-snap-stop: always;
    overflow: hidden;
    display: flex;
    align-items: center;
    justify-content: center;
    background: #000;
  }
  canvas.ambilight {
    position: absolute;
    inset: -12%;
    width: 124%;
    height: 124%;
    object-fit: cover;
    filter: blur(34px) brightness(0.75) saturate(150%);
    z-index: 1;
    pointer-events: none;
  }
  .media-el {
    position: relative;
    z-index: 2;
    width: 100%;
    height: 100%;
    object-fit: contain;
  }
  .media-el.cover-mode {
    object-fit: cover;
  }

  /* Corazon animado doble toque */
  .double-heart {
    position: absolute;
    left: 50%;
    top: 50%;
    z-index: 40;
    pointer-events: none;
    transform: translate(-50%, -50%) scale(0.3) rotate(-14deg);
    opacity: 0;
    filter: drop-shadow(0 8px 24px rgba(255, 45, 85, 0.6));
    transition: transform 0.34s cubic-bezier(0.22, 1.35, 0.36, 1), opacity 0.34s ease;
  }
  .double-heart.show {
    opacity: 1;
    transform: translate(-50%, -50%) scale(1.18) rotate(0deg);
  }
  .double-heart.fade-out {
    opacity: 0;
    transform: translate(-50%, -70%) scale(1.38) rotate(12deg);
  }

  /* Insignia 2x al mantener presionado */
  .speed-badge {
    position: absolute;
    top: 66px;
    left: 50%;
    transform: translateX(-50%);
    z-index: 40;
    pointer-events: none;
    padding: 5px 13px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.4px;
    opacity: 0;
    transition: opacity 0.15s ease;
  }
  .speed-badge.active { opacity: 1; }

  .info-left {
    position: absolute;
    left: 14px;
    bottom: 84px;
    right: 76px;
    z-index: 20;
    text-shadow: 0 1px 6px rgba(0,0,0,0.85);
    transition: opacity 0.25s;
  }
  .author-row {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    cursor: pointer;
    margin-bottom: 5px;
  }
  .author-name {
    font-size: 15px;
    font-weight: 700;
    color: #fff;
  }
  .caption-txt {
    font-size: 13px;
    color: rgba(255,255,255,0.92);
    line-height: 1.35;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .meta-sub {
    font-size: 11px;
    color: rgba(255,255,255,0.7);
    margin-top: 4px;
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .sound-pill {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    background: rgba(255,255,255,0.14);
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 10px;
    font-weight: 600;
    max-width: 190px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  /* Botones derecha */
  .actions-right {
    position: absolute;
    right: 12px;
    bottom: 86px;
    z-index: 25;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 15px;
    transition: opacity 0.25s;
  }
  .avatar-wrap {
    position: relative;
    width: 44px; height: 44px;
    border-radius: 50%;
    border: 1.5px solid rgba(255,255,255,0.85);
    overflow: hidden;
    display: flex; align-items: center; justify-content: center;
    background: rgba(255,255,255,0.14);
    backdrop-filter: blur(12px);
    font-weight: 700;
    font-size: 17px;
    cursor: pointer;
    margin-bottom: 2px;
  }
  .avatar-wrap img {
    width: 100%; height: 100%; object-fit: cover;
  }
  .clean-action {
    background: none;
    border: none;
    color: #fff;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 2px;
    cursor: pointer;
    filter: drop-shadow(0 2px 6px rgba(0,0,0,0.75));
    transition: transform 0.15s ease;
  }
  .clean-action:active { transform: scale(0.86); }
  .clean-action span {
    font-size: 10px;
    font-weight: 600;
  }
  .liked-heart svg {
    fill: #ff5a4f;
    stroke: #ff5a4f;
  }
  .saved-star svg {
    fill: #ff5a4f;
    stroke: #ff5a4f;
  }

  /* Barra de progreso inferior: capsula de cristal con tiempo actual / total */
  .progress-wrap {
    position: absolute;
    left: 12px; right: 12px;
    bottom: 66px;
    height: 22px;
    z-index: 28;
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 0 10px;
    cursor: pointer;
    border-radius: 999px;
    background: rgba(18,18,20,0.66);
    border: 1px solid rgba(255,255,255,0.14);
    -webkit-backdrop-filter: blur(10px);
    backdrop-filter: blur(10px);
    box-shadow: 0 4px 14px rgba(0,0,0,0.4);
  }
  .progress-track {
    flex: 1;
    height: 6px;
    background: rgba(255,255,255,0.18);
    border-radius: 999px;
    overflow: hidden;
  }
  .progress-fill {
    width: 0%;
    height: 100%;
    background: linear-gradient(90deg, #ff5a4f, #ff8a80);
    border-radius: 999px;
  }
  .time-label {
    min-width: 32px;
    text-align: center;
    font-size: 11px;
    font-weight: 700;
    color: #fff;
    text-shadow: 0 1px 3px rgba(0,0,0,0.8);
    font-variant-numeric: tabular-nums;
  }

  /* Barra inferior Liquid Glass */
  .bottom-nav {
    position: absolute;
    left: 12px; right: 12px;
    bottom: 12px;
    height: 48px;
    border-radius: 999px;
    z-index: 30;
    display: flex;
    align-items: center;
    justify-content: space-around;
    transition: opacity 0.25s;
  }
  .nav-btn {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 2px;
    color: rgba(255,255,255,0.62);
    font-size: 10px;
    font-weight: 600;
    cursor: pointer;
    background: none;
    border: none;
  }
  .nav-btn.active { color: #fff; }

  /* Pantalla de Perfil */
  .profile-view {
    position: absolute;
    inset: 0;
    z-index: 45;
    background: rgba(8,8,10,0.94);
    backdrop-filter: blur(28px);
    -webkit-backdrop-filter: blur(28px);
    display: none;
    flex-direction: column;
    overflow-y: auto;
    padding-bottom: 74px;
  }
  .profile-view.open { display: flex; }
  .profile-header-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 14px 16px;
    position: sticky;
    top: 0;
    z-index: 10;
  }
  .profile-hero {
    display: flex;
    flex-direction: column;
    align-items: center;
    padding: 8px 20px 18px;
    text-align: center;
  }
  .profile-big-avatar {
    width: 84px; height: 84px;
    border-radius: 50%;
    border: 1.5px solid rgba(255,255,255,0.28);
    display: flex; align-items: center; justify-content: center;
    font-size: 32px; font-weight: 700;
    overflow: hidden;
    margin-bottom: 10px;
  }
  .profile-big-avatar img { width: 100%; height: 100%; object-fit: cover; }
  .profile-name { font-size: 18px; font-weight: 700; }
  .profile-user { font-size: 13px; color: rgba(255,255,255,0.6); margin-top: 2px; }
  .profile-bio { font-size: 13px; color: rgba(255,255,255,0.85); margin-top: 8px; max-width: 300px; line-height: 1.35; }
  .profile-stats {
    display: flex;
    gap: 26px;
    margin-top: 14px;
    padding: 10px 22px;
    border-radius: 18px;
  }
  .stat-box { display: flex; flex-direction: column; align-items: center; }
  .stat-num { font-size: 16px; font-weight: 700; }
  .stat-lbl { font-size: 11px; color: rgba(255,255,255,0.6); }

  .profile-grid {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 2px;
    padding: 2px;
  }
  .grid-tile {
    position: relative;
    aspect-ratio: 9 / 14;
    background: #141418;
    overflow: hidden;
    cursor: pointer;
  }
  .grid-tile img { width: 100%; height: 100%; object-fit: cover; }
  .grid-views {
    position: absolute;
    left: 6px; bottom: 5px;
    display: flex; align-items: center; gap: 3px;
    font-size: 11px; font-weight: 600;
    text-shadow: 0 1px 4px #000;
  }

  /* Visor deslizable dentro del Perfil */
  .profile-player-modal {
    position: absolute;
    inset: 0;
    z-index: 55;
    background: #000;
    display: none;
  }
  .profile-player-modal.open { display: block; }
  .profile-back-bar {
    position: absolute;
    top: 16px; left: 14px;
    z-index: 60;
    transition: opacity 0.25s;
  }

  /* Panel de Comentarios y Compartir */
  .comments-sheet {
    position: absolute;
    left: 0; right: 0; bottom: 0;
    height: 62%;
    z-index: 70;
    border-top-left-radius: 24px;
    border-top-right-radius: 24px;
    display: none;
    flex-direction: column;
    overflow: hidden;
  }
  .comments-sheet.open { display: flex; }
  .comments-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 14px 18px;
    border-bottom: 1px solid rgba(255,255,255,0.12);
    font-size: 14px;
    font-weight: 700;
  }
  .comments-list {
    flex: 1;
    overflow-y: auto;
    padding: 12px 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .comment-row {
    display: flex;
    gap: 10px;
    align-items: flex-start;
  }
  .comment-av {
    width: 32px; height: 32px;
    border-radius: 50%;
    background: rgba(255,255,255,0.14);
    display: flex; align-items: center; justify-content: center;
    font-size: 13px; font-weight: 700;
    overflow: hidden;
    flex-shrink: 0;
  }
  .comment-av img { width: 100%; height: 100%; object-fit: cover; }
  .comment-body { flex: 1; }
  .comment-author { font-size: 12px; font-weight: 700; color: rgba(255,255,255,0.75); }
  .comment-text { font-size: 13px; color: #fff; margin-top: 2px; line-height: 1.35; }
  .comment-input-bar {
    display: flex;
    gap: 8px;
    padding: 10px 14px;
    border-top: 1px solid rgba(255,255,255,0.12);
  }
  .comment-input-bar input {
    flex: 1;
    background: rgba(255,255,255,0.1);
    border: 1px solid rgba(255,255,255,0.16);
    border-radius: 999px;
    padding: 8px 14px;
    color: #fff;
    font-size: 13px;
    outline: none;
  }
  .comment-send-btn {
    padding: 0 16px;
    border-radius: 999px;
    border: none;
    background: #fff;
    color: #000;
    font-weight: 700;
    font-size: 13px;
    cursor: pointer;
  }

  /* Toast flotante */
  .toast {
    position: absolute;
    bottom: 84px;
    left: 50%;
    transform: translateX(-50%) translateY(10px);
    z-index: 90;
    padding: 8px 16px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 700;
    opacity: 0;
    pointer-events: none;
    transition: opacity 0.22s ease, transform 0.22s ease;
    white-space: nowrap;
  }
  .toast.show {
    opacity: 1;
    transform: translateX(-50%) translateY(0);
  }

  .center-notice {
    position: absolute;
    inset: 0;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    text-align: center;
    padding: 32px;
    color: rgba(255,255,255,0.72);
    font-size: 14px;
    gap: 10px;
  }
</style>
</head>
<body>
<div class="app-shell" id="appShell">
  <!-- Herramientas: solo aparecen al mantener pulsado en medio del video o foto -->
  <div id="toolsPanel">
    <button class="tool-btn glass" id="btnNotif" onclick="abrirNotificaciones();ocultarHerramientas()" title="Notificaciones">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"></path><path d="M13.73 21a2 2 0 0 1-3.46 0"></path></svg>
      <span class="badge" id="notifBadge">0</span>
    </button>
    <button class="floating-mute glass" id="btnMute" onclick="toggleMuteGlobal()" title="Silenciar / Activar sonido (M)">
      <svg id="muteIcon" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
        <polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon>
        <path d="M19.07 4.93a10 10 0 0 1 0 14.14"></path>
        <path d="M15.54 8.46a5 5 0 0 1 0 7.07"></path>
      </svg>
    </button>
    <button class="tool-btn glass" id="btnVel" onclick="ciclarVelocidad()" title="Velocidad de reproducción">1x</button>
    <button class="tool-btn glass" id="btnCine" onclick="toggleClearUI()" title="Modo cine">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="4" width="20" height="16" rx="2"></rect><path d="M7 4v16M17 4v16"></path></svg>
    </button>
    <button class="tool-btn glass" id="btnPip" onclick="togglePip()" title="Mini reproductor flotante">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="4" width="20" height="16" rx="2"></rect><rect x="12" y="11" width="8" height="6" rx="1"></rect></svg>
    </button>
  </div>

  <!-- Barra superior Liquid Glass -->
  <div class="top-bar glass" id="topBar">
    <button class="icon-btn-mini" id="btnBuscar" onclick="abrirBuscador()" title="Buscar y filtrar">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>
    </button>
    <div class="top-tabs">
      <div class="top-tab" id="tabAmigos" onclick="cambiarSeccion('amigos')">Amigos</div>
      <div class="top-tab" id="tabSiguiendo" onclick="cambiarSeccion('siguiendo')">Siguiendo</div>
      <div class="top-tab" id="tabRecientes" onclick="cambiarSeccion('recientes')">Recientes</div>
      <div class="top-tab active" id="tabParati" onclick="cambiarSeccion('parati')">Para ti</div>
    </div>
  </div>

  <!-- Buscador rapido y filtros -->
  <div class="search-overlay glass" id="searchOverlay">
    <div class="search-row">
      <input type="text" id="searchInput" placeholder="Buscar por texto o usuario..." oninput="aplicarBusquedaConDebounce()">
      <button class="icon-btn-mini" onclick="cerrarBuscador()">✕</button>
    </div>
    <div class="filter-chips">
      <button class="chip active" id="chipTodos" onclick="setFiltroTipo('todos')">Todos</button>
      <button class="chip" id="chipVideo" onclick="setFiltroTipo('video')">Solo Videos</button>
      <button class="chip" id="chipPhoto" onclick="setFiltroTipo('photo')">Solo Fotos</button>
    </div>
    <div class="filter-chips" id="chipsFecha">
      <button class="chip active" data-f="todo" onclick="setFiltroFecha('todo')">Cualquier fecha</button>
      <button class="chip" data-f="hoy" onclick="setFiltroFecha('hoy')">Hoy</button>
      <button class="chip" data-f="semana" onclick="setFiltroFecha('semana')">Esta semana</button>
      <button class="chip" data-f="mes" onclick="setFiltroFecha('mes')">Este mes</button>
    </div>
    <div class="filter-chips" id="chipsDur">
      <button class="chip active" data-d="todas" onclick="setFiltroDur('todas')">Cualquier duración</button>
      <button class="chip" data-d="corta" title="Menos de 30 segundos" onclick="setFiltroDur('corta')">Cortos</button>
      <button class="chip" data-d="media" title="De 30 segundos a 2 minutos" onclick="setFiltroDur('media')">Medios</button>
      <button class="chip" data-d="larga" title="Más de 2 minutos" onclick="setFiltroDur('larga')">Largos</button>
    </div>
    <input class="creator-input" id="creatorInput" placeholder="Filtrar por creador (@usuario)" oninput="aplicarCreadorConDebounce()">
    <button class="chip" id="btnLimpiarBusqueda" style="display:none;align-self:flex-start" onclick="limpiarBusqueda()">✕ Limpiar búsqueda</button>
    <div id="searchSugs"></div>
  </div>

  <!-- Feed principal -->
  <div class="feed" id="mainFeed">
    <div class="center-notice" id="statusNotice">Conectando con Telegram...</div>
  </div>

  <!-- Barra inferior Liquid Glass -->
  <div class="bottom-nav glass" id="bottomNav">
    <button class="nav-btn active" id="navInicio" onclick="cambiarSeccion('inicio')">
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"></path><polyline points="9 22 9 12 15 12 15 22"></polyline></svg>
      <span>Inicio</span>
    </button>
    <button class="nav-btn" id="navHistorias" onclick="abrirHistorias()">
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9" stroke-dasharray="4 2.5"></circle><circle cx="12" cy="12" r="4"></circle></svg>
      <span>Historias</span>
    </button>
    <button class="nav-btn" id="navResumen" onclick="abrirResumen()">
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"></rect><line x1="16" y1="2" x2="16" y2="6"></line><line x1="8" y1="2" x2="8" y2="6"></line><line x1="3" y1="10" x2="21" y2="10"></line></svg>
      <span>Resumen</span>
    </button>
    <button class="nav-btn" id="navPerfil" onclick="abrirMiPerfil()">
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"></path><circle cx="12" cy="7" r="4"></circle></svg>
      <span>Mi Perfil</span>
    </button>
  </div>

  <!-- Vista de Perfil -->
  <div class="profile-view" id="profileView">
    <div class="profile-header-bar glass">
      <button class="icon-btn-mini" onclick="cerrarPerfil()">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"></polyline></svg>
      </button>
      <span id="profTopTitle" style="font-size:14px;font-weight:700;">Perfil</span>
      <button class="icon-btn-mini" id="btnAjustes" onclick="abrirAjustes()" title="Ajustes" style="visibility:hidden">
        <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"></circle><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h0a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51h0a1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v0a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"></path></svg>
      </button>
    </div>
    <div class="profile-hero">
      <div class="profile-big-avatar glass" id="profAvatar"></div>
      <div class="profile-name" id="profName"></div>
      <div class="profile-user" id="profUser"></div>
      <div class="profile-bio" id="profBio"></div>
      <div id="profAcciones" style="display:flex;gap:8px;justify-content:center;margin:8px 0 4px"></div>
      <div class="profile-stats glass">
        <div class="stat-box"><span class="stat-num" id="profPosts">0</span><span class="stat-lbl">Publicaciones</span></div>
        <div class="stat-box"><span class="stat-num" id="profLikes">0</span><span class="stat-lbl">Reacciones</span></div>
        <div class="stat-box"><span class="stat-num" id="profViews">0</span><span class="stat-lbl">Vistas</span></div>
        <div class="stat-box" id="statSeguidosBox" style="display:none;cursor:pointer" onclick="cambiarPestanaPerfil('seguidos')"><span class="stat-num" id="profSeguidos">0</span><span class="stat-lbl">Seguidos</span></div>
      </div>
    </div>
    <div class="profile-tabs glass" id="profileTabs">
      <button class="profile-tab active" data-tab="publicaciones" onclick="cambiarPestanaPerfil('publicaciones')">Publicaciones</button>
      <button class="profile-tab" data-tab="guardados" onclick="cambiarPestanaPerfil('guardados')">Guardados</button>
      <button class="profile-tab" data-tab="colecciones" onclick="cambiarPestanaPerfil('colecciones')">Colecciones</button>
      <button class="profile-tab" data-tab="me_gusta" onclick="cambiarPestanaPerfil('me_gusta')">Me gusta</button>
      <button class="profile-tab" data-tab="historial" onclick="cambiarPestanaPerfil('historial')">Historial</button>
      <button class="profile-tab" data-tab="seguidos" onclick="cambiarPestanaPerfil('seguidos')">Seguidos</button>
      <button class="profile-tab" data-tab="estadisticas" onclick="cambiarPestanaPerfil('estadisticas')">Estadísticas</button>
    </div>
    <div class="profile-grid" id="profileGrid"></div>
  </div>

  <!-- Visor deslizable dentro del perfil -->
  <div class="profile-player-modal" id="profilePlayerModal">
    <div class="profile-back-bar">
      <button class="icon-btn-mini glass" onclick="cerrarVisorPerfil()">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"></polyline></svg>
      </button>
    </div>
    <div class="feed" id="profileFeed"></div>
  </div>

  <!-- Panel de Comentarios -->
  <div class="comments-sheet glass" id="commentsSheet">
    <div class="comments-head">
      <span id="commentsTitle">Comentarios</span>
      <button class="icon-btn-mini" onclick="cerrarComentarios()">✕</button>
    </div>
    <div class="comments-list" id="commentsList"></div>
    <div class="comment-input-bar">
      <input type="text" id="commentInput" placeholder="Escribe un comentario..." onkeydown="if(event.key==='Enter') enviarComentario()">
      <button class="comment-send-btn" onclick="enviarComentario()">Enviar</button>
    </div>
  </div>

  <!-- Centro de notificaciones -->
  <div class="sheet glass" id="notifSheet">
    <div class="sheet-head"><span>Notificaciones</span>
      <div class="acc"><button onclick="marcarTodasLeidas()">Marcar leídas</button><button onclick="borrarTodasNotif()">Borrar todas</button><button onclick="cerrarNotificaciones()">✕</button></div>
    </div>
    <div class="sheet-body" id="notifBody"></div>
  </div>

  <!-- Añadir a colección -->
  <div class="sheet glass" id="collSheet">
    <div class="sheet-head"><span>Añadir a colección</span>
      <div class="acc"><button onclick="nuevaColeccionDesdeSheet()">+ Nueva</button><button onclick="cerrarCollSheet()">✕</button></div>
    </div>
    <div class="sheet-body" id="collBody"></div>
  </div>

  <!-- Resumen del día -->
  <div class="sheet glass" id="resumenSheet">
    <div class="sheet-head"><span id="resumenTitulo">Resumen del día</span>
      <div class="acc"><button onclick="reproducirResumen()">▶ Reproducir todo</button><button onclick="cerrarResumen()">✕</button></div>
    </div>
    <div class="sheet-body" id="resumenBody"></div>
  </div>

  <!-- Ajustes -->
  <div class="sheet glass" id="ajustesSheet">
    <div class="sheet-head"><span>Ajustes</span><div class="acc"><button onclick="cerrarAjustes()">✕</button></div></div>
    <div class="sheet-body" id="ajustesBody"></div>
  </div>

  <!-- Historias: lista -->
  <div class="sheet glass" id="historiasSheet">
    <div class="sheet-head"><span id="historiasTitulo">Historias</span><div class="acc"><button onclick="document.getElementById('historiasSheet').classList.remove('open')">✕</button></div></div>
    <div class="sheet-body" id="historiasBody"></div>
  </div>

  <!-- Historias: visor -->
  <div id="storyView">
    <div class="story-media" id="storyMedia"></div>
    <div class="story-bars" id="storyBars"></div>
    <div class="story-head">
      <div class="story-av" id="storyAv"></div>
      <div class="story-meta"><b id="storyName"></b><span id="storyTime"></span></div>
      <button class="story-x" onclick="cerrarStory()" title="Cerrar">✕</button>
    </div>
    <div class="story-zones" id="storyZones"></div>
    <div class="story-badge" id="storyBadge"></div>
    <div class="story-quick" id="storyQuick">
      <button onclick="reaccionRapida('🔥')">🔥</button><button onclick="reaccionRapida('😂')">😂</button><button onclick="reaccionRapida('😮')">😮</button><button onclick="reaccionRapida('👏')">👏</button><button onclick="reaccionRapida('😢')">😢</button>
    </div>
    <div class="story-reply">
      <input id="storyInput" type="text" placeholder="Responder a la historia..." onfocus="storyPausar()" onblur="storyReanudar()" onkeydown="if(event.key==='Enter')enviarRespuestaHistoria()">
      <button onclick="toggleReaccionesRapidas()" title="Reaccionar">☺</button>
      <button id="storyLike" onclick="reaccionarHistoria()" title="Me gusta">♥</button>
      <button onclick="enviarRespuestaHistoria()" title="Enviar">➤</button>
    </div>
  </div>

  <!-- Toast de notificaciones -->
  <div class="toast glass" id="toastMsg"></div>
</div>

<script>
let seccionActual = 'parati';
let listaFeedActual = [];
let listaPerfilActual = [];
let comentarioMsgId = null;
let reintentoTimer = null;

// Paginacion incremental
let offsetFeed = 0;
const LIMIT_FEED = 15;
let hayMasFeed = true;
let cargandoMas = false;
let cargaId = 0;
let feedSid = '';

// Busqueda y filtros
let queryBusqueda = '';
let filtroTipo = 'todos';
let filtroFecha = 'todo', filtroDur = 'todas', filtroCreador = '';
let debounceSearchTimer = null;

// Mute global y conteo en vivo
let isMutedGlobal = false;
let MI_UID = 0, SIGUIENDO_IDS = [], perfilUidActual = 0, pestanaPerfilActual = 'publicaciones';

function mostrarToast(msg) {
  const t = document.getElementById('toastMsg');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.remove('show'), 2200);
}

function formatearHashtags(texto) {
  return escapeHtml(texto).replace(/(^|\\s)(#[\\p{L}\\p{N}_]+)/gu,
    (m, pref, tag) => `${pref}<a href="#" onclick="event.stopPropagation();filtrarHashtag(event, '${tag}')" style="color:#ff6685;font-weight:700;text-decoration:none">${tag}</a>`);
}
function filtrarHashtag(ev, tag) {
  ev.preventDefault(); queryBusqueda=tag;
  document.getElementById('searchInput').value=tag; abrirBuscador(); cargarFeed(true);
}
async function toggleSeguir(uid, btn) {
  try {
    const d=await fetch(`/api/seguir/${uid}`,{method:'POST'}).then(r=>r.json());
    if(!d.ok)return;
    SIGUIENDO_IDS=d.siguiendo?[...new Set([...SIGUIENDO_IDS,uid])]:SIGUIENDO_IDS.filter(x=>x!==uid);
    document.querySelectorAll('.follow-btn').forEach(el=>{const row=el.closest('.author-row');if(row&&Number(row.getAttribute('onclick').match(/\\d+/)?.[0])===uid)el.textContent=d.siguiendo?'Siguiendo':'Seguir';});
    mostrarToast(d.siguiendo?'Ahora sigues a este creador':'Dejaste de seguir al creador');
  } catch(e){mostrarToast('No se pudo actualizar el seguimiento');}
}
function formatearDuracion(seg) {
  seg = Math.max(0, Math.floor(seg || 0));
  const m = Math.floor(seg / 60);
  const s = seg % 60;
  return `${m}:${s < 10 ? '0' : ''}${s}`;
}

function toggleClearUI() {
  document.body.classList.toggle('ui-hidden');
  ocultarHerramientas();
}

let toolsTimer = null;
let panelRecienCerrado = false;
function mostrarHerramientas() {
  if (document.body.classList.contains('ui-hidden')) return;
  document.getElementById('toolsPanel').classList.add('show');
  reiniciarTimerHerramientas();
}
function ocultarHerramientas() {
  clearTimeout(toolsTimer);
  const p = document.getElementById('toolsPanel');
  if (p) p.classList.remove('show');
}
function reiniciarTimerHerramientas() {
  clearTimeout(toolsTimer);
  /* se cierra al tocar en cualquier parte del video */
}

function toggleMuteGlobal() {
  isMutedGlobal = !isMutedGlobal;
  document.querySelectorAll('video').forEach(v => {
    v.muted = isMutedGlobal;
  });
  const icon = document.getElementById('muteIcon');
  if (isMutedGlobal) {
    icon.innerHTML = `<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon><line x1="23" y1="9" x2="17" y2="15"></line><line x1="17" y1="9" x2="23" y2="15"></line>`;
    mostrarToast('Sonido silenciado');
  } else {
    icon.innerHTML = `<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon><path d="M19.07 4.93a10 10 0 0 1 0 14.14"></path><path d="M15.54 8.46a5 5 0 0 1 0 7.07"></path>`;
    mostrarToast('Sonido activado');
  }
}

function abrirBuscador() {
  document.getElementById('searchOverlay').classList.add('open');
  document.body.classList.add('search-open');
  document.getElementById('searchInput').focus();
  cargarSugerencias();
}

function hayBusquedaActiva() {
  return queryBusqueda !== '' || filtroTipo !== 'todos' || filtroFecha !== 'todo' || filtroDur !== 'todas' || filtroCreador !== '';
}
function marcarBusquedaActiva() {
  const b = document.getElementById('btnBuscar');
  if (b) b.classList.toggle('busqueda-activa', hayBusquedaActiva());
  const c = document.getElementById('btnLimpiarBusqueda');
  if (c) c.style.display = hayBusquedaActiva() ? '' : 'none';
}
function cerrarBuscador() {
  document.getElementById('searchOverlay').classList.remove('open');
  document.body.classList.remove('search-open');
  guardarBusqueda(queryBusqueda);
  marcarBusquedaActiva();   // la busqueda y los filtros se conservan; se quitan con "Limpiar busqueda"
}
function limpiarBusqueda() {
  queryBusqueda = '';
  filtroTipo = 'todos';
  filtroFecha = 'todo';
  filtroDur = 'todas';
  filtroCreador = '';
  document.getElementById('searchInput').value = '';
  document.getElementById('creatorInput').value = '';
  actualizarChipsFiltro();
  marcarBusquedaActiva();
  cargarSugerencias();
  cargarFeed(true);
}

function setFiltroTipo(tipo) {
  filtroTipo = tipo;
  actualizarChipsFiltro();
  cargarFeed(true);
}

function actualizarChipsFiltro() {
  document.getElementById('chipTodos').classList.toggle('active', filtroTipo === 'todos');
  document.getElementById('chipVideo').classList.toggle('active', filtroTipo === 'video');
  document.getElementById('chipPhoto').classList.toggle('active', filtroTipo === 'photo');
  document.querySelectorAll('#chipsFecha .chip').forEach(c => c.classList.toggle('active', c.dataset.f === filtroFecha));
  document.querySelectorAll('#chipsDur .chip').forEach(c => c.classList.toggle('active', c.dataset.d === filtroDur));
  marcarBusquedaActiva();
}

function aplicarBusquedaConDebounce() {
  clearTimeout(debounceSearchTimer);
  debounceSearchTimer = setTimeout(() => {
    queryBusqueda = document.getElementById('searchInput').value.trim();
    cargarFeed(true);
    cargarSugerencias();
  }, 300);
}

function cambiarSeccion(sec) {
  cerrarPerfil();
  cerrarVisorPerfil();
  cerrarComentarios();
  seccionActual = sec;

  document.getElementById('tabAmigos').classList.toggle('active', sec === 'amigos');
  document.getElementById('tabSiguiendo').classList.toggle('active', sec === 'siguiendo');
  document.getElementById('tabRecientes').classList.toggle('active', sec === 'recientes');
  document.getElementById('tabParati').classList.toggle('active', sec === 'parati' || sec === 'inicio');

  document.getElementById('navInicio').classList.toggle('active', sec === 'inicio' || sec === 'parati');
  document.getElementById('navPerfil').classList.remove('active');

  cargarFeed(true);
}

async function cargarFeed(reset = true) {
  const feed = document.getElementById('mainFeed');
  if (reset) {
    offsetFeed = 0;
    hayMasFeed = true;
    listaFeedActual = [];
    feed.innerHTML = '<div class="center-notice">Cargando...</div>';
  }
  if (reset) { cargaId++; cargandoMas = false; feedSid = Math.random().toString(36).slice(2, 12); }
  if (!hayMasFeed || cargandoMas) return;
  cargandoMas = true;
  const miCarga = cargaId;

  try {
    const params = new URLSearchParams({
      seccion: seccionActual,
      offset: offsetFeed,
      limit: LIMIT_FEED,
      q: queryBusqueda,
      tipo: filtroTipo,
      fecha: filtroFecha,
      dur: filtroDur,
      creador: filtroCreador,
      sid: feedSid
    });
    const res = await fetch(`/api/feed?${params.toString()}`);
    const data = await res.json();
    if (miCarga !== cargaId) return;  // respuesta obsoleta de un feed anterior
    cargandoMas = false;

    if (!data.listo && data.items.length === 0 && reset) {
      feed.innerHTML = `<div class="center-notice">${data.estado}</div>`;
      clearTimeout(reintentoTimer);
      reintentoTimer = setTimeout(() => cargarFeed(true), 1500);
      return;
    }

    if (data.items.length === 0 && reset) {
      if (queryBusqueda || filtroTipo !== 'todos' || filtroFecha !== 'todo' || filtroDur !== 'todas' || filtroCreador) {
        feed.innerHTML = '<div class="center-notice">No hay resultados para tu busqueda</div>';
      } else if (seccionActual === 'recientes') {
        feed.innerHTML = '<div class="center-notice">No se subieron archivos hoy</div>';
      } else if (seccionActual === 'amigos') {
        feed.innerHTML = '<div class="center-notice">Tus amigos de chats privados aun no han subido archivos aqui</div>';
      } else if (seccionActual === 'guardados') {
        feed.innerHTML = '<div class="center-notice">Aun no has guardado publicaciones en Mensajes Guardados</div>';
      } else {
        feed.innerHTML = '<div class="center-notice">No se encontraron archivos multimedia en el grupo</div>';
      }
      return;
    }

    hayMasFeed = data.has_more;
    offsetFeed += data.items.length;

    if (reset) {
      feed.innerHTML = '';
      listaFeedActual = data.items;
      renderizarTarjetas(feed, data.items, false, false);
    } else {
      listaFeedActual = listaFeedActual.concat(data.items);
      renderizarTarjetas(feed, data.items, false, true);
    }
  } catch (e) {
    cargandoMas = false;
    if (reset) {
      feed.innerHTML = '<div class="center-notice">Error de red. Reintentando...</div>';
      clearTimeout(reintentoTimer);
      reintentoTimer = setTimeout(() => cargarFeed(true), 2000);
    }
  }
}

function renderizarTarjetas(contenedor, items, esPerfil, append = false) {
  if (!append) contenedor.innerHTML = '';
  const startIndex = append ? contenedor.querySelectorAll('.card').length : 0;
  const yaRenderizados = new Set(Array.from(contenedor.querySelectorAll('.card')).map(c => c.dataset.msgId));
  items = items.filter(it => {
    const k = String(it.id);
    if (yaRenderizados.has(k)) return false;
    yaRenderizados.add(k);
    return true;
  });

  items.forEach((it, idx) => {
    const globalIdx = startIndex + idx;
    const card = document.createElement('div');
    card.className = 'card';
    card.dataset.index = globalIdx;
    card.dataset.msgId = it.id;

    const esVertical = it.h > 0 && it.w > 0 && (it.h / it.w) >= 1.35;
    const claseFit = esVertical ? 'media-el cover-mode' : 'media-el';
    const avatarHtml = it.tiene_foto
      ? `<img src="/avatar/${it.uid}" onerror="this.remove()">`
      : `${it.inicial}`;

    const mediaHtml = it.tipo === 'video'
      ? `<video class="${claseFit}" src="/media/${it.id}" poster="/thumb/${it.id}" loop playsinline preload="metadata"></video>`
      : `<img class="${claseFit}" src="/media/${it.id}" loading="lazy">`;

    const duracionTxt = it.tipo === 'video' && it.duracion > 0
      ? `<span class="time-label">${formatearDuracion(it.duracion)}</span>`
      : '';

    const progressHtml = it.tipo === 'video'
      ? `<div class="progress-wrap" onclick="buscarTiempo(event, this)"><span class="time-label time-cur">0:00</span><div class="progress-track"><div class="progress-fill"></div></div>${duracionTxt}</div>`
      : '';

    const audioBadge = it.tipo === 'video'
      ? `<span class="sound-pill">♪ ${escapeHtml(it.titulo_audio || ('Sonido original - ' + it.nombre))}</span>`
      : '';

    const prefix = esPerfil ? 'p' : 'm';

    card.innerHTML = `
      <canvas class="ambilight"></canvas>
      <div class="buf-spin"></div>
      ${mediaHtml}
      <div class="double-heart">
        <svg width="96" height="96" viewBox="0 0 24 24" fill="#ff5a4f" stroke="#ff5a4f" stroke-width="1.5">
          <path d="M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"></path>
        </svg>
      </div>
      <div class="speed-badge glass">2x ▶▶</div>
      <div class="info-left">
        <div class="author-row" onclick="abrirPerfil(${it.uid})">
          <span class="author-name">${escapeHtml(it.nombre)}</span>
          ${it.uid > 0 && it.uid !== MI_UID ? `<button class="follow-btn" onclick="event.stopPropagation();toggleSeguir(${it.uid}, this)">${SIGUIENDO_IDS.includes(it.uid) ? 'Siguiendo' : 'Seguir'}</button>` : ''}
        </div>
        ${it.caption ? `<div class="caption-txt" onclick="event.stopPropagation();this.classList.toggle('expanded')">${formatearHashtags(it.caption)}</div>` : ''}
        <div class="meta-sub">
          <span>${it.fecha} • ${it.vistas} vistas</span>
          ${audioBadge}
        </div>
      </div>
      <div class="actions-right">
        <div class="avatar-wrap" onclick="abrirPerfil(${it.uid})">${avatarHtml}
        </div>
        <button class="clean-action ${it.liked ? 'liked-heart' : ''}" id="likeBtn_${prefix}_${it.id}" onclick="darLike(${it.id}, this)">
          <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"></path></svg>
          <span>${it.reacciones}</span>
        </button>
        <button class="clean-action" onclick="abrirComentarios(${it.id})">
          <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"></path></svg>
          <span id="commCount_${it.id}">${it.comentarios}</span>
        </button>
        <button class="clean-action ${it.guardado ? 'saved-star' : ''}" id="saveBtn_${prefix}_${it.id}" onclick="guardarEnMensajes(${it.id}, this)" title="Enviar a Mensajes Guardados">
          <svg width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"></path></svg>
          <span>Guardar</span>
        </button>
        <button class="clean-action" onclick="compartirODescargar(${it.id}, '${it.channel_id}')">
          <svg width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="18" cy="5" r="3"></circle><circle cx="6" cy="12" r="3"></circle><circle cx="18" cy="19" r="3"></circle><line x1="8.59" y1="13.51" x2="15.42" y2="17.49"></line><line x1="15.41" y1="6.51" x2="8.59" y2="10.49"></line></svg>
          <span>Compartir</span>
        </button>
        <button class="clean-action" onclick="abrirEnTelegram(${it.id}, '${it.channel_id}')">
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><line x1="22" y1="2" x2="11" y2="13"></line><polygon points="22 2 15 22 11 13 2 9 22 2"></polygon></svg>
          <span>TG</span>
        </button>
      </div>
      ${progressHtml}
    `;

    contenedor.appendChild(card);
    configurarAmbilightYProgreso(card);
    configurarGestosTarjeta(card, it, prefix);
    configurarReanudar(card, it);
    configurarGuardarLargo(card, it);
  });

  observarContenedor(contenedor, esPerfil);
}

function animarCorazonDobleToque(card) {
  const heart = card.querySelector('.double-heart');
  if (!heart) return;
  heart.classList.remove('show', 'fade-out');
  void heart.offsetWidth;
  heart.classList.add('show');
  setTimeout(() => heart.classList.add('fade-out'), 360);
  setTimeout(() => heart.classList.remove('show', 'fade-out'), 720);
}

function configurarGestosTarjeta(card, it, prefix) {
  const mediaEl = card.querySelector('.media-el');
  const speedBadge = card.querySelector('.speed-badge');
  if (!mediaEl) return;

  let holdTimer = null;
  let singleTapTimer = null;
  let holdTriggered = false;
  let lastTapTime = 0;
  let startX = 0;
  let startY = 0;

  const restaurarVelocidad = () => {
    clearTimeout(holdTimer);
    if (holdTriggered) {
      if (mediaEl.tagName === 'VIDEO') {
        mediaEl.playbackRate = velocidadBase;
      }
      if (speedBadge) speedBadge.classList.remove('active');
    }
  };

  mediaEl.addEventListener('pointerdown', (e) => {
    if (e.button !== undefined && e.button !== 0) return;
    startX = e.clientX;
    startY = e.clientY;
    holdTriggered = false;

    const caja = mediaEl.getBoundingClientRect();
    const fx = (e.clientX - caja.left) / Math.max(1, caja.width);
    const enMedio = fx > 0.3 && fx < 0.7;
    holdTimer = setTimeout(() => {
      holdTriggered = true;
      if (enMedio) { mostrarHerramientas(); return; }
      if (mediaEl.tagName === 'VIDEO') {
        mediaEl.playbackRate = 2.0;
        if (mediaEl.paused) mediaEl.play().catch(() => {});
        if (speedBadge) speedBadge.classList.add('active');
      }
    }, 340);
  });

  mediaEl.addEventListener('pointermove', (e) => {
    if (Math.hypot(e.clientX - startX, e.clientY - startY) > 12) {
      clearTimeout(holdTimer);
    }
  });

  mediaEl.addEventListener('pointerup', (e) => {
    clearTimeout(holdTimer);
    if (holdTriggered) {
      restaurarVelocidad();
      holdTriggered = false;
      return;
    }
    if (panelRecienCerrado) { panelRecienCerrado = false; return; }
    if (Math.hypot(e.clientX - startX, e.clientY - startY) > 12) {
      return;
    }

    const now = Date.now();
    if (now - lastTapTime < 280) {
      // Doble toque detectado
      clearTimeout(singleTapTimer);
      lastTapTime = 0;
      animarCorazonDobleToque(card);
      const likeBtn = document.getElementById(`likeBtn_${prefix}_${it.id}`);
      if (likeBtn && !likeBtn.classList.contains('liked-heart')) {
        darLike(it.id, likeBtn);
      }
    } else {
      lastTapTime = now;
      singleTapTimer = setTimeout(() => {
        if (mediaEl.tagName === 'VIDEO') {
          toggleVideo(mediaEl);
        }
      }, 250);
    }
  });

  mediaEl.addEventListener('pointercancel', () => {
    restaurarVelocidad();
    holdTriggered = false;
  });

  mediaEl.addEventListener('contextmenu', (e) => e.preventDefault());
}

function configurarAmbilightYProgreso(card) {
  const canvas = card.querySelector('canvas.ambilight');
  const ctx = canvas.getContext('2d');
  canvas.width = 32;
  canvas.height = 56;

  const vid = card.querySelector('video');
  const img = card.querySelector('img.media-el');
  const fill = card.querySelector('.progress-fill');
  const cur = card.querySelector('.time-cur');

  if (vid) {
    vid.muted = isMutedGlobal;
    vid.addEventListener('timeupdate', () => { if (cur) cur.textContent = formatearDuracion(vid.currentTime); });
    let animId = null;
    const pintarFrame = () => {
      if (!vid.paused && !vid.ended) {
        try { ctx.drawImage(vid, 0, 0, canvas.width, canvas.height); } catch (e) {}
        if (fill && vid.duration) {
          fill.style.width = ((vid.currentTime / vid.duration) * 100) + '%';
        }
        animId = requestAnimationFrame(pintarFrame);
      }
    };
    vid.addEventListener('play', () => { cancelAnimationFrame(animId); pintarFrame(); });
    vid.addEventListener('loadeddata', () => {
      try { ctx.drawImage(vid, 0, 0, canvas.width, canvas.height); } catch (e) {}
    });
    vid.addEventListener('timeupdate', () => {
      if (fill && vid.duration) {
        fill.style.width = ((vid.currentTime / vid.duration) * 100) + '%';
      }
    });
  } else if (img) {
    img.addEventListener('load', () => {
      try { ctx.drawImage(img, 0, 0, canvas.width, canvas.height); } catch (e) {}
    });
  }
}

function buscarTiempo(e, wrap) {
  e.stopPropagation();
  const card = wrap.closest('.card');
  const vid = card.querySelector('video');
  if (!vid || !vid.duration) return;
  const rect = wrap.getBoundingClientRect();
  const pct = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
  vid.currentTime = pct * vid.duration;
}

function toggleVideo(vid) {
  if (vid.paused) vid.play().catch(() => {});
  else vid.pause();
}

function precargarSiguienteTarjeta(contenedor, idxActual) {
  const tarjetas = contenedor.querySelectorAll('.card');
  const sig = tarjetas[idxActual + 1];
  if (sig) {
    const sigVid = sig.querySelector('video');
    if (sigVid && sigVid.preload !== 'auto') sigVid.preload = 'auto';
  }
  [1, 2].forEach(n => {
    const t = tarjetas[idxActual + n];
    if (t && t.dataset.msgId) fetch(`/api/precargar/${t.dataset.msgId}`).catch(() => {});
  });
}

function bufferAdelante(vid) {
  try {
    for (let i = 0; i < vid.buffered.length; i++) {
      if (vid.currentTime >= vid.buffered.start(i) - 0.1 && vid.currentTime <= vid.buffered.end(i)) return vid.buffered.end(i) - vid.currentTime;
    }
  } catch (e) {}
  return 0;
}
function bufferSuficiente(vid) {
  if (vid.readyState >= 4) return true;
  const restante = vid.duration ? vid.duration - vid.currentTime : 99;
  return bufferAdelante(vid) >= Math.min(3, Math.max(0.5, restante - 0.3));
}
function reproducirConBuffer(vid, card) {
  const sp = card.querySelector('.buf-spin');
  const spin = (on) => { if (sp) sp.classList.toggle('on', !!on); };
  if (!vid._eventosBuffer) {
    vid._eventosBuffer = true;
    vid.addEventListener('waiting', () => { if (vid._visible) spin(true); });
    vid.addEventListener('playing', () => spin(false));
    vid.addEventListener('pause', () => { if (!vid._esperando) spin(false); });
  }
  if (bufferSuficiente(vid)) { vid._esperando = false; spin(false); vid.play().catch(() => {}); return; }
  // todavia no hay suficiente video descargado: se espera (con indicador) en vez de arrancar y cortarse
  vid.preload = 'auto';
  vid._esperando = true;
  spin(true);
  const eventos = ['progress', 'canplay', 'canplaythrough', 'loadeddata', 'durationchange'];
  const listo = () => {
    eventos.forEach(e => vid.removeEventListener(e, revisar));
    clearTimeout(vid._tBuffer);
    if (vid._esperando && vid._visible) { vid._esperando = false; spin(false); vid.play().catch(() => {}); }
  };
  const revisar = () => { if (!vid._esperando || !vid._visible) { eventos.forEach(e => vid.removeEventListener(e, revisar)); return; } if (bufferSuficiente(vid)) listo(); };
  eventos.forEach(e => vid.addEventListener(e, revisar));
  clearTimeout(vid._tBuffer);
  vid._tBuffer = setTimeout(listo, 9000);      // no quedarse esperando para siempre
}

function observarContenedor(contenedor, esPerfil) {
  const obs = new IntersectionObserver((entries) => {
    entries.forEach(ent => {
      registrarPermanencia(ent);
      const vid = ent.target.querySelector('video');
      const idx = parseInt(ent.target.dataset.index || '0', 10);

      if (ent.isIntersecting) {
        if (!esPerfil) fetch(`/api/historial/${ent.target.dataset.msgId}`,{method:'POST'}).catch(()=>{});
        if (vid) {
          vid.muted = isMutedGlobal;
          vid.playbackRate = velocidadBase;
          vid._visible = true;
          if (ajustesCliente.autoplay) reproducirConBuffer(vid, ent.target);
        }
        precargarSiguienteTarjeta(contenedor, idx);

        // Paginacion incremental al acercarse al final del feed
        if (!esPerfil && idx >= listaFeedActual.length - 4 && hayMasFeed && !cargandoMas) {
          cargarFeed(false);
        }
      } else if (vid) {
        vid._visible = false;
        vid._esperando = false;
        const sp = ent.target.querySelector('.buf-spin'); if (sp) sp.classList.remove('on');
        if (document.pictureInPictureElement !== vid) vid.pause();
        vid.playbackRate = velocidadBase;
      }
    });
  }, { root: contenedor, threshold: 0.72 });

  contenedor.querySelectorAll('.card').forEach(c => {
    if (!c.dataset.observed) {
      c.dataset.observed = '1';
      obs.observe(c);
    }
  });
}

async function darLike(msgId, btn) {
  try {
    const res = await fetch(`/api/like/${msgId}`, { method: 'POST' });
    const data = await res.json();
    if (data.ok) {
      btn.classList.toggle('liked-heart', data.liked);
      btn.querySelector('span').textContent = data.reacciones;
      const item = listaFeedActual.find(x => x.id === msgId);
      if (item) {
        item.liked = data.liked;
        item.reacciones = data.reacciones;
      }
    }
  } catch (e) {}
}

async function guardarEnMensajes(msgId, btn) {
  if (lpDisparado) { lpDisparado = false; return; }
  try {
    mostrarToast('Enviando a Mensajes Guardados...');
    const res = await fetch(`/api/guardar/${msgId}`, { method: 'POST' });
    const data = await res.json();
    if (data.ok) {
      btn.classList.add('saved-star');
      mostrarToast('Guardado. Mantén pulsado el botón para añadirlo a una colección');
    } else {
      mostrarToast('No se pudo guardar');
    }
  } catch (e) {
    mostrarToast('Error al guardar');
  }
}

function compartirODescargar(msgId, channelId) {
  const urlLocal = `${window.location.origin}/media/${msgId}`;
  const linkTg = `https://t.me/c/${channelId}/${msgId}`;

  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(linkTg).catch(() => {});
  }

  const a = document.createElement('a');
  a.href = urlLocal;
  a.download = `teletok_${msgId}`;
  document.body.appendChild(a);
  a.click();
  a.remove();

  mostrarToast('Enlace copiado y descarga iniciada');
}

let comentariosData = [];
let ordenComentarios = 'recientes';
let responderA = null;
let comentariosEsMio = false;

function resaltarMenciones(t) {
  return escapeHtml(t).replace(new RegExp('(^|[ ])(@[A-Za-z0-9_]{3,})', 'g'), '$1<span style="color:#ff5a4f;font-weight:600">$2</span>');
}

async function abrirComentarios(msgId) {
  comentarioMsgId = msgId;
  const sheet = document.getElementById('commentsSheet');
  const list = document.getElementById('commentsList');
  sheet.classList.add('open');
  list.innerHTML = '<div style="text-align:center;color:#999;padding:20px;">Cargando comentarios...</div>';
  try {
    const data = await fetch(`/api/comentarios/${msgId}`).then(r => r.json());
    comentariosData = data.comentarios || [];
    comentariosEsMio = !!data.es_mio;
    renderComentarios();
  } catch (e) {
    list.innerHTML = '<div style="text-align:center;color:#999;padding:20px;">No se pudieron cargar los comentarios.</div>';
  }
}

function renderComentarios() {
  const list = document.getElementById('commentsList');
  document.getElementById('commentsTitle').textContent = `${comentariosData.length} comentarios`;
  list.innerHTML = '';
  const bar = document.createElement('div');
  bar.style.cssText = 'display:flex;gap:6px;padding:6px 0 10px;flex-wrap:wrap';
  bar.innerHTML = `<button class="chip ${ordenComentarios === 'recientes' ? 'active' : ''}" onclick="setOrdenComentarios('recientes')">Recientes</button><button class="chip ${ordenComentarios === 'populares' ? 'active' : ''}" onclick="setOrdenComentarios('populares')">Populares</button>`
    + (responderA ? `<button class="chip active" onclick="cancelarRespuesta()">Respondiendo a ${escapeHtml(responderA.nombre)} ✕</button>` : '');
  list.appendChild(bar);
  if (!comentariosData.length) {
    list.insertAdjacentHTML('beforeend', '<div style="text-align:center;color:#999;padding:20px;">Sin comentarios aún. Sé el primero en comentar.</div>');
    return;
  }
  const ids = new Set(comentariosData.map(c => c.id));
  const hijos = {}; const raices = [];
  comentariosData.forEach(c => {
    if (c.responde_a && ids.has(c.responde_a)) (hijos[c.responde_a] = hijos[c.responde_a] || []).push(c);
    else raices.push(c);
  });
  const desc = (id, vistos) => {
    const out = [];
    (hijos[id] || []).forEach(h => { if (vistos.has(h.id)) return; vistos.add(h.id); out.push(h); out.push(...desc(h.id, vistos)); });
    return out;
  };
  raices.sort((a, b) => (Number(b.fijado) - Number(a.fijado)) || (ordenComentarios === 'populares' ? ((b.likes - a.likes) || (b.ts - a.ts)) : (b.ts - a.ts)));
  raices.forEach(c => {
    const respuestas = desc(c.id, new Set([c.id])).sort((a, b) => a.ts - b.ts);
    list.appendChild(filaComentario(c, false, respuestas.length));
    respuestas.forEach(h => list.appendChild(filaComentario(h, true, 0)));
  });
}

function filaComentario(c, esResp, nResp) {
  const row = document.createElement('div');
  row.className = 'comment-row' + (esResp ? ' comment-reply' : '');
  const av = c.tiene_foto ? `<img src="/avatar/${c.uid}" onerror="this.remove()">` : escapeHtml(c.inicial);
  const acts = [];
  acts.push(`<button class="${c.liked ? 'on' : ''}" onclick="likeComentario(${c.id})">♥ ${c.likes}</button>`);
  acts.push(`<button onclick="responderComentario(${c.id})">Responder</button>`);
  if (c.mio) {
    acts.push(`<button onclick="editarComentario(${c.id})">Editar</button>`);
    acts.push(`<button onclick="eliminarComentario(${c.id})">Eliminar</button>`);
  } else {
    acts.push(`<button onclick="reportarComentario(${c.id})">Reportar</button>`);
  }
  if (comentariosEsMio && !esResp) acts.push(`<button class="${c.fijado ? 'on' : ''}" onclick="fijarComentario(${c.id})">${c.fijado ? 'Desfijar' : 'Fijar'}</button>`);
  acts.push(`<button onclick="compartirComentario(${c.id})">Compartir</button>`);
  const cuenta = nResp ? ` • ${nResp} ${nResp === 1 ? 'respuesta' : 'respuestas'}` : '';
  row.innerHTML = `
    <div class="comment-av">${av}</div>
    <div class="comment-body">
      <div class="comment-author">${escapeHtml(c.nombre)}${c.es_autor ? ' <span class="c-badge">Autor</span>' : ''}${c.fijado ? ' <span class="c-badge">Fijado</span>' : ''} • ${escapeHtml(c.fecha)}${cuenta}</div>
      <div class="comment-text">${resaltarMenciones(c.texto)}</div>
      <div class="c-acts">${acts.join('')}</div>
    </div>`;
  return row;
}

async function recargarComentariosSilencioso() {
  if (!comentarioMsgId) return;
  try {
    const data = await fetch(`/api/comentarios/${comentarioMsgId}`).then(r => r.json());
    const nuevos = data.comentarios || [];
    const locales = comentariosData.filter(c => c.local && !nuevos.some(n => n.mio && n.texto === c.texto));
    comentariosData = nuevos.concat(locales);
    comentariosEsMio = !!data.es_mio;
    renderComentarios();
  } catch (e) {}
}

function setOrdenComentarios(o) { ordenComentarios = o; renderComentarios(); }
function cancelarRespuesta() { responderA = null; document.getElementById('commentInput').placeholder = 'Escribe un comentario...'; renderComentarios(); }
function responderComentario(id) {
  const c = comentariosData.find(x => x.id === id); if (!c) return;
  responderA = {id: c.id, nombre: c.nombre};
  const inp = document.getElementById('commentInput');
  inp.placeholder = 'Responder a ' + c.nombre + '...';
  if (c.username && !inp.value) inp.value = '@' + c.username + ' ';
  inp.focus();
  renderComentarios();
}
async function likeComentario(id) {
  const c = comentariosData.find(x => x.id === id); if (!c) return;
  const activo = !c.liked;
  const r = await postJSON('/api/comentario/' + id + '/like', {activo});
  if (!r.ok) { mostrarToast('No se pudo dar me gusta'); return; }
  c.liked = activo; c.likes = Math.max(0, c.likes + (activo ? 1 : -1));
  renderComentarios();
}
async function editarComentario(id) {
  const c = comentariosData.find(x => x.id === id); if (!c) return;
  const t = prompt('Editar comentario', c.texto);
  if (t === null || !t.trim() || t.trim() === c.texto) return;
  const r = await postJSON('/api/comentario/' + id + '/editar', {texto: t.trim()});
  if (!r.ok) { mostrarToast('No se pudo editar'); return; }
  c.texto = t.trim(); renderComentarios();
}
async function eliminarComentario(id) {
  if (!confirm('¿Eliminar tu comentario?')) return;
  const r = await postJSON('/api/comentario/' + id + '/eliminar', {});
  if (!r.ok) { mostrarToast('No se pudo eliminar'); return; }
  comentariosData = comentariosData.filter(x => x.id !== id);
  const cntEl = document.getElementById(`commCount_${comentarioMsgId}`);
  if (cntEl) cntEl.textContent = Math.max(0, parseInt(cntEl.textContent || '0') - 1);
  renderComentarios();
}
async function fijarComentario(id) {
  const r = await postJSON('/api/comentario/' + id + '/fijar', {msg_id: comentarioMsgId});
  if (!r.ok) { mostrarToast('No se pudo fijar'); return; }
  comentariosData.forEach(x => { x.fijado = r.fijado && x.id === id; });
  renderComentarios();
}
async function reportarComentario(id) {
  if (!confirm('¿Reportar este comentario como inapropiado?')) return;
  await postJSON('/api/reportar', {tipo: 'comentario', id, motivo: 'inapropiado'});
  comentariosData = comentariosData.filter(x => x.id !== id);
  mostrarToast('Gracias, el reporte quedó registrado');
  renderComentarios();
}
function compartirComentario(id) {
  const c = comentariosData.find(x => x.id === id); if (!c) return;
  navigator.clipboard.writeText(c.nombre + ': ' + c.texto).then(() => mostrarToast('Comentario copiado')).catch(() => mostrarToast('No se pudo copiar'));
}

function cerrarComentarios() {
  document.getElementById('commentsSheet').classList.remove('open');
  comentarioMsgId = null;
  responderA = null;
  const inp = document.getElementById('commentInput'); if (inp) inp.placeholder = 'Escribe un comentario...';
}

async function enviarComentario() {
  if (!comentarioMsgId) return;
  const inp = document.getElementById('commentInput');
  const texto = inp.value.trim();
  if (!texto) return;
  inp.value = '';
  try {
    const res = await fetch(`/api/comentar/${comentarioMsgId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ texto, responder_a: responderA ? responderA.id : null })
    });
    const data = await res.json();
    if (data.ok) {
      const cntEl = document.getElementById(`commCount_${comentarioMsgId}`);
      if (cntEl) cntEl.textContent = parseInt(cntEl.textContent || '0') + 1;
      const mio = {id: data.id || -Date.now(), uid: MI_UID, nombre: 'Tú', username: '', inicial: 'T', tiene_foto: false,
        texto, fecha: 'ahora', ts: Math.floor(Date.now() / 1000), likes: 0, liked: false, mio: true,
        responde_a: responderA ? responderA.id : null, fijado: false, es_autor: false, local: true};
      comentariosData.push(mio);
      responderA = null;
      inp.placeholder = 'Escribe un comentario...';
      renderComentarios();
      const l = document.getElementById('commentsList'); if (l) l.scrollTop = 0;
      setTimeout(recargarComentariosSilencioso, 1200);
      setTimeout(recargarComentariosSilencioso, 3500);
    } else mostrarToast('No se pudo enviar el comentario');
  } catch (e) { mostrarToast('No se pudo enviar el comentario'); }
}

function abrirEnTelegram(msgId, channelId) {
  window.open(`tg://privatepost?channel=${channelId}&post=${msgId}`, '_blank');
}

async function abrirMiPerfil() {
  document.getElementById('navInicio').classList.remove('active');
  document.getElementById('navPerfil').classList.add('active');
  const res = await fetch('/api/mi_id');
  const d = await res.json();
  abrirPerfil(d.uid);
}

async function abrirPerfil(uid) {
  document.body.classList.add('perfil-abierto');
  cerrarComentarios(); document.querySelectorAll('#mainFeed video').forEach(v=>v.pause());
  document.getElementById('profileView').classList.add('open');
  perfilUidActual=Number(uid); pestanaPerfilActual='publicaciones';
  const mi=await fetch('/api/mi_id').then(r=>r.json()).catch(()=>({uid:0})); MI_UID=mi.uid||0;
  const p=await fetch(`/api/perfil/${uid}?tab=publicaciones`).then(r=>r.json());
  document.getElementById('profileTabs').style.display = Number(uid) === MI_UID ? 'flex' : 'none';
  document.getElementById('profTopTitle').textContent=p.nombre;
  document.getElementById('profName').textContent=p.nombre;
  document.getElementById('profUser').textContent='@'+p.username;
  document.getElementById('profBio').textContent=p.bio||'';
  document.getElementById('profPosts').textContent=p.items.length;
  document.getElementById('profLikes').textContent=p.total_reacciones;
  document.getElementById('profViews').textContent=p.total_vistas;
  const esMio = Number(uid) === MI_UID;
  document.getElementById('statSeguidosBox').style.display = esMio ? '' : 'none';
  document.getElementById('btnAjustes').style.visibility = esMio ? 'visible' : 'hidden';
  pintarAccionesPerfil(p, esMio);
  if (esMio) document.getElementById('profSeguidos').textContent = (typeof p.seguidos === 'number') ? p.seguidos : SIGUIENDO_IDS.length;
  document.getElementById('profAvatar').innerHTML=p.tiene_foto?`<img src="/avatar/${p.uid}" onerror="this.remove()">`:p.inicial;
  await cargarContenidoPerfil();
}
async function cargarContenidoPerfil() {
  document.querySelectorAll('.profile-tab').forEach(b=>b.classList.toggle('active',b.dataset.tab===pestanaPerfilActual));
  const grid=document.getElementById('profileGrid');
  if (pestanaPerfilActual === 'seguidos') return renderizarSeguidos(grid);
  if (pestanaPerfilActual === 'colecciones') return renderizarColecciones(grid);
  if (pestanaPerfilActual === 'estadisticas') return renderizarEstadisticas(grid);
  const p=await fetch(`/api/perfil/${perfilUidActual}?tab=${pestanaPerfilActual}`).then(r=>r.json());
  listaPerfilActual=p.items||[];
  grid.innerHTML='';
  const host=document.createElement('div'); host.style.display='contents';
  if (pestanaPerfilActual === 'guardados' && listaPerfilActual.length) {
    const todas = listaPerfilActual;
    const box=document.createElement('div'); box.style.cssText='grid-column:1/-1';
    box.innerHTML='<input class="creator-input" style="width:100%;box-sizing:border-box" placeholder="Buscar en Guardados...">';
    box.querySelector('input').oninput=(e)=>{
      const q=e.target.value.trim().toLowerCase();
      listaPerfilActual = q ? todas.filter(x => (x.caption||'').toLowerCase().includes(q) || (x.nombre||'').toLowerCase().includes(q)) : todas;
      pintarTiles(host, listaPerfilActual);
    };
    grid.appendChild(box);
  }
  grid.appendChild(host);
  pintarTiles(host, listaPerfilActual);
}

function pintarTiles(host, lista, quitarDe) {
  host.innerHTML='';
  if(!lista.length){host.innerHTML='<div class="center-notice" style="position:relative;grid-column:1/-1;min-height:130px">Todavía no hay elementos en esta sección</div>';return;}
  lista.forEach((it,idx)=>{
    const tile=document.createElement('div'); tile.className='grid-tile'; tile.style.position='relative';
    const src=it.tipo==='video'?`/thumb/${it.id}`:`/media/${it.id}`;
    tile.innerHTML=`<img src="${src}" loading="lazy"><div class="grid-views"><span>${it.vistas} vistas</span></div>`;
    tile.onclick=()=>abrirVisorDesdePerfil(idx);
    if (quitarDe) {
      const x=document.createElement('button'); x.className='mini-btn'; x.textContent='✕'; x.title='Quitar de la colección';
      x.style.cssText='position:absolute;top:4px;right:4px;background:rgba(0,0,0,.55)';
      x.onclick=async(e)=>{e.stopPropagation(); await postJSON('/api/colecciones',{accion:'alternar',nombre:quitarDe,msg_id:it.id}); abrirColeccion(quitarDe);};
      tile.appendChild(x);
    }
    host.appendChild(tile);
  });
}

// ===== v53: colecciones, notificaciones y búsqueda avanzada =====
async function postJSON(url, data) {
  return fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data||{})}).then(r=>r.json()).catch(()=>({ok:false}));
}

// --- Colecciones ---
let collCache = [];
let collMsgId = null;
let lpDisparado = false;

async function cargarColecciones() {
  const d = await fetch('/api/colecciones').then(r=>r.json()).catch(()=>({items:[]}));
  collCache = d.items || [];
  return collCache;
}

async function renderizarColecciones(grid) {
  const lista = await cargarColecciones();
  grid.innerHTML='';
  const top=document.createElement('div');
  top.style.cssText='grid-column:1/-1;display:flex;justify-content:space-between;align-items:center;padding:2px 4px 6px';
  top.innerHTML='<span class="seg-sub">'+lista.length+' colecciones</span><button class="mini-btn coral">+ Nueva colección</button>';
  top.querySelector('button').onclick=async()=>{
    const n=prompt('Nombre de la colección'); if(!n) return;
    const r=await postJSON('/api/colecciones',{accion:'crear',nombre:n});
    if(!r.ok) mostrarToast('Ese nombre no es válido o ya existe');
    renderizarColecciones(grid);
  };
  grid.appendChild(top);
  lista.forEach(c=>{
    const row=document.createElement('div'); row.className='seg-row glass';
    const src=c.portada ? (c.portada_tipo==='video' ? `/thumb/${c.portada}` : `/media/${c.portada}`) : '';
    const cover=src ? `<img class="coll-cover" src="${src}" onerror="this.style.visibility='hidden'">` : '<div class="coll-cover"></div>';
    row.innerHTML=cover+`<div class="seg-info"><div class="seg-name">${escapeHtml(c.nombre)}</div><div class="seg-sub">${c.total} publicaciones</div></div><button class="mini-btn" data-a="play" title="Reproducir colección">▶</button><button class="mini-btn" data-a="ren" title="Renombrar">✎</button><button class="mini-btn" data-a="del" title="Eliminar">✕</button>`;
    row.onclick=()=>abrirColeccion(c.nombre);
    row.querySelectorAll('.mini-btn').forEach(b=>{
      b.onclick=async(e)=>{
        e.stopPropagation();
        const a=b.dataset.a;
        if(a==='play'){ await abrirColeccion(c.nombre,true); }
        else if(a==='ren'){
          const nn=prompt('Nuevo nombre',c.nombre); if(!nn||nn===c.nombre) return;
          const r=await postJSON('/api/colecciones',{accion:'renombrar',nombre:c.nombre,nuevo:nn});
          if(!r.ok) mostrarToast('No se pudo renombrar');
          renderizarColecciones(grid);
        } else if(a==='del'){
          if(!confirm('¿Eliminar la colección "'+c.nombre+'"? Los videos no se borran.')) return;
          await postJSON('/api/colecciones',{accion:'eliminar',nombre:c.nombre});
          renderizarColecciones(grid);
        }
      };
    });
    grid.appendChild(row);
  });
  if(!lista.length) grid.insertAdjacentHTML('beforeend','<div class="center-notice" style="position:relative;grid-column:1/-1;min-height:110px">Crea una colección y mantén pulsado el botón Guardar de un video para añadirlo</div>');
}

async function abrirColeccion(nombre, reproducir) {
  const d = await fetch('/api/colecciones?nombre='+encodeURIComponent(nombre)).then(r=>r.json()).catch(()=>({ok:false,items:[]}));
  listaPerfilActual = d.items || [];
  if (reproducir) {
    if(!listaPerfilActual.length){ mostrarToast('La colección está vacía'); return; }
    abrirVisorDesdePerfil(0); return;
  }
  const grid=document.getElementById('profileGrid'); grid.innerHTML='';
  const head=document.createElement('div');
  head.style.cssText='grid-column:1/-1;display:flex;justify-content:space-between;align-items:center;gap:8px;padding:2px 4px 6px';
  head.innerHTML='<button class="mini-btn" data-a="back">‹ Colecciones</button><span class="seg-name" style="flex:1;text-align:center;color:#fff">'+escapeHtml(nombre)+'</span><button class="mini-btn coral" data-a="play">▶ Reproducir</button>';
  head.querySelector('[data-a=back]').onclick=()=>renderizarColecciones(grid);
  head.querySelector('[data-a=play]').onclick=()=>{ if(!listaPerfilActual.length){mostrarToast('La colección está vacía');return;} abrirVisorDesdePerfil(0); };
  grid.appendChild(head);
  const host=document.createElement('div'); host.style.display='contents'; grid.appendChild(host);
  pintarTiles(host, listaPerfilActual, nombre);
}

async function abrirCollSheet(msgId) {
  collMsgId = msgId;
  await cargarColecciones();
  pintarCollSheet();
  document.getElementById('collSheet').classList.add('open');
}
function cerrarCollSheet() { document.getElementById('collSheet').classList.remove('open'); }
function pintarCollSheet() {
  const body=document.getElementById('collBody');
  if(!collCache.length){ body.innerHTML='<div class="center-notice" style="position:relative;min-height:90px">Aún no tienes colecciones. Crea la primera con + Nueva.</div>'; return; }
  body.innerHTML=collCache.map((c,i)=>`<div class="coll-opt" onclick="alternarEnColeccion(${i})"><span>${escapeHtml(c.nombre)} <span class="seg-sub">· ${c.total}</span></span><span class="ck">${c.ids.includes(collMsgId)?'✓':''}</span></div>`).join('');
}
async function alternarEnColeccion(i) {
  const c=collCache[i]; if(!c) return;
  const r=await postJSON('/api/colecciones',{accion:'alternar',nombre:c.nombre,msg_id:collMsgId});
  if(!r.ok){ mostrarToast('No se pudo actualizar'); return; }
  await cargarColecciones(); pintarCollSheet();
  mostrarToast(r.presente ? 'Añadido a '+c.nombre : 'Quitado de '+c.nombre);
}
async function nuevaColeccionDesdeSheet() {
  const n=prompt('Nombre de la colección'); if(!n) return;
  const r=await postJSON('/api/colecciones',{accion:'crear',nombre:n});
  if(!r.ok){ mostrarToast('Nombre no válido o repetido'); return; }
  await cargarColecciones(); pintarCollSheet();
}
function configurarGuardarLargo(card, it) {
  const btn=card.querySelector('.clean-action[title^="Enviar a Mensajes"]'); if(!btn) return;
  let t=null;
  btn.addEventListener('pointerdown',()=>{ lpDisparado=false; t=setTimeout(()=>{ lpDisparado=true; abrirCollSheet(it.id); },500); });
  ['pointerup','pointerleave','pointercancel'].forEach(ev=>btn.addEventListener(ev,()=>clearTimeout(t)));
  btn.addEventListener('contextmenu',e=>e.preventDefault());
}

// --- Notificaciones ---
let notifItems = [];
function tiempoRelativo(iso) {
  const s=Math.max(0,(Date.now()-new Date(iso).getTime())/1000);
  if(s<60) return 'ahora';
  if(s<3600) return Math.floor(s/60)+' min';
  if(s<86400) return Math.floor(s/3600)+' h';
  return Math.floor(s/86400)+' d';
}
async function actualizarBadgeNotif() {
  const d=await fetch('/api/notificaciones').then(r=>r.json()).catch(()=>null);
  if(!d) return;
  notifItems=d.items||[];
  const b=document.getElementById('notifBadge');
  b.textContent = d.no_leidas>99 ? '99+' : d.no_leidas;
  b.classList.toggle('show', d.no_leidas>0);
  if(document.getElementById('notifSheet').classList.contains('open')) pintarNotifs();
}
function pintarNotifs() {
  const body=document.getElementById('notifBody');
  if(!notifItems.length){ body.innerHTML='<div class="center-notice" style="position:relative;min-height:110px">Sin notificaciones</div>'; return; }
  body.innerHTML=notifItems.map(n=>`<div class="notif-row ${n.leida?'':'nueva'}" onclick="abrirNotif(${n.id})"><span class="notif-dot ${n.leida?'leida':''}"></span><div class="notif-txt">${escapeHtml(n.texto)}<div class="notif-time">${tiempoRelativo(n.ts)}</div></div><button class="notif-x" title="Eliminar" onclick="event.stopPropagation();borrarNotif(${n.id})">✕</button></div>`).join('');
}
function abrirNotificaciones() { document.getElementById('notifSheet').classList.add('open'); pintarNotifs(); actualizarBadgeNotif(); }
function cerrarNotificaciones() { document.getElementById('notifSheet').classList.remove('open'); }
async function abrirNotif(id) {
  const n=notifItems.find(x=>x.id===id); if(!n) return;
  await postJSON('/api/notificaciones/leer',{id});
  cerrarNotificaciones(); actualizarBadgeNotif(); abrirPerfil(n.uid);
}
async function marcarTodasLeidas() { await postJSON('/api/notificaciones/leer',{todas:true}); actualizarBadgeNotif(); }
async function borrarNotif(id) { await postJSON('/api/notificaciones/borrar',{id}); actualizarBadgeNotif(); }
async function borrarTodasNotif() { await postJSON('/api/notificaciones/borrar',{todas:true}); actualizarBadgeNotif(); }
actualizarBadgeNotif();
setInterval(actualizarBadgeNotif, 20000);

// --- Búsqueda avanzada ---
function setFiltroFecha(f) { filtroFecha=f; actualizarChipsFiltro(); cargarFeed(true); }
function setFiltroDur(d) { filtroDur=d; actualizarChipsFiltro(); cargarFeed(true); }
let debounceCreador = null;
function aplicarCreadorConDebounce() {
  clearTimeout(debounceCreador);
  debounceCreador=setTimeout(()=>{ filtroCreador=document.getElementById('creatorInput').value.trim(); cargarFeed(true); },300);
}
function leerBusquedas() { try { return JSON.parse(localStorage.getItem('tt_busquedas')||'[]'); } catch(e) { return []; } }
function guardarBusqueda(q) {
  q=(q||'').trim(); if(q.length<2) return;
  try { const l=leerBusquedas().filter(x=>x!==q); l.unshift(q); localStorage.setItem('tt_busquedas',JSON.stringify(l.slice(0,8))); } catch(e) {}
}
function borrarBusquedas() { try { localStorage.removeItem('tt_busquedas'); } catch(e) {} cargarSugerencias(); }
function usarBusqueda(q) {
  document.getElementById('searchInput').value=q; queryBusqueda=q; guardarBusqueda(q);
  cargarFeed(true); cargarSugerencias();
}
async function cargarSugerencias() {
  marcarBusquedaActiva();
  const cont=document.getElementById('searchSugs'); if(!cont) return;
  const rec=leerBusquedas();
  const q=(document.getElementById('searchInput').value||'').trim().toLowerCase();
  const esTag=q.startsWith('#');
  const d=await fetch('/api/hashtags?q='+encodeURIComponent(esTag?q:'')).then(r=>r.json()).catch(()=>({items:[]}));
  let html='';
  if(rec.length) html+=`<div class="search-sec"><span>Búsquedas recientes</span><button onclick="borrarBusquedas()">Borrar</button></div><div class="filter-chips">${rec.map(r=>`<button class="chip" data-q="${escapeHtml(r)}" onclick="usarBusqueda(this.dataset.q)">${escapeHtml(r)}</button>`).join('')}</div>`;
  if(d.items.length) html+=`<div class="search-sec"><span>${esTag?'Hashtags relacionados':'Hashtags populares'}</span></div><div class="filter-chips">${d.items.map(h=>`<button class="chip" data-q="${escapeHtml(h.tag)}" onclick="usarBusqueda(this.dataset.q)">${escapeHtml(h.tag)} · ${h.n}</button>`).join('')}</div>`;
  cont.innerHTML=html;
}
document.getElementById('searchInput').addEventListener('keydown',e=>{ if(e.key==='Enter') guardarBusqueda(e.target.value); });


// ===== v54: feed adaptable, resumen del día y estadísticas =====
function registrarPermanencia(ent) {
  const card = ent.target;
  if (ent.isIntersecting) { card._t0 = Date.now(); return; }
  if (!card._t0) return;
  const dwell = (Date.now() - card._t0) / 1000;
  card._t0 = 0;
  const vid = card.querySelector('video');
  const dur = vid && isFinite(vid.duration) ? vid.duration : 0;
  const id = Number(card.dataset.msgId);
  if (!id) return;
  fetch('/api/senal', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({msg_id:id, dwell:dwell, dur:dur})}).catch(()=>{});
}

let resumenData = {items:[], grupos:[], total:0};
async function abrirResumen() {
  document.getElementById('resumenSheet').classList.add('open');
  const body = document.getElementById('resumenBody');
  body.innerHTML = '<div class="center-notice" style="position:relative;min-height:90px">Cargando...</div>';
  resumenData = await fetch('/api/resumen').then(r=>r.json()).catch(()=>({items:[], grupos:[], total:0}));
  document.getElementById('resumenTitulo').textContent = (resumenData.modo === 'grupo' ? 'Lo nuevo del grupo · ' : 'Resumen del día · ') + resumenData.total;
  if (!resumenData.grupos.length) {
    body.innerHTML = '<div class="center-notice" style="position:relative;min-height:110px">No hay publicaciones nuevas en las últimas 24 horas</div>';
    return;
  }
  const aviso = resumenData.modo === 'grupo' ? '<div class="seg-sub" style="padding:0 4px 8px">Tus seguidos no tienen novedades; te muestro lo más nuevo del grupo (últimas 24 h).</div>' : '';
  body.innerHTML = aviso + resumenData.grupos.map(g => `<div class="seg-row" style="padding:8px 4px" onclick="reproducirResumen(${g.inicio})"><div class="seg-avatar">${g.tiene_foto ? `<img src="/avatar/${g.uid}" onerror="this.remove()">` : escapeHtml(g.inicial)}</div><div class="seg-info"><div class="seg-name">${escapeHtml(g.nombre)}</div><div class="seg-sub">${g.n} ${g.n === 1 ? 'publicación nueva' : 'publicaciones nuevas'}</div></div><button class="mini-btn" onclick="event.stopPropagation();abrirResumenPerfil(${g.uid})">Perfil</button></div>`).join('');
}
function cerrarResumen() { document.getElementById('resumenSheet').classList.remove('open'); }
function reproducirResumen(i) {
  if (!resumenData.items.length) { mostrarToast('No hay nada nuevo por reproducir'); return; }
  cerrarResumen();
  listaPerfilActual = resumenData.items;
  abrirVisorDesdePerfil(typeof i === 'number' ? i : 0);
}
function abrirResumenPerfil(uid) { cerrarResumen(); abrirPerfil(uid); }

function difPct(a, b) {
  if (b === 0) return a > 0 ? 'nuevo' : '—';
  const p = Math.round((a - b) / b * 100);
  return (p >= 0 ? '+' : '') + p + '%';
}
async function renderizarEstadisticas(grid) {
  const d = await fetch('/api/estadisticas').then(r=>r.json()).catch(()=>null);
  grid.innerHTML = '';
  if (!d) { grid.innerHTML = '<div class="center-notice" style="position:relative;grid-column:1/-1;min-height:110px">No se pudieron cargar las estadísticas</div>'; return; }
  const box = document.createElement('div');
  box.style.cssText = 'grid-column:1/-1;display:flex;flex-direction:column;gap:10px;color:#fff';
  const tarjeta = (titulo, html) => `<div class="glass" style="border-radius:16px;padding:12px"><div class="seg-sub" style="margin-bottom:8px;font-weight:700">${titulo}</div>${html}</div>`;
  const t = d.total, s = d.semana, a = d.semana_anterior;
  const metricas = [['Publicaciones','publicaciones'],['Vistas','vistas'],['Me gusta','reacciones'],['Comentarios','comentarios']];
  const totales = `<div style="display:grid;grid-template-columns:repeat(4,1fr);gap:6px;text-align:center">${metricas.map(m => `<div><div style="font-size:16px;font-weight:800">${t[m[1]]}</div><div class="seg-sub">${m[0]}</div></div>`).join('')}</div>`;
  const comparacion = metricas.map(m => `<div style="display:flex;justify-content:space-between;font-size:12px;padding:3px 0"><span>${m[0]}</span><span>${s[m[1]]} <span class="seg-sub">(antes ${a[m[1]]})</span> <b style="color:${s[m[1]] >= a[m[1]] ? '#ff5a4f' : 'rgba(255,255,255,.6)'}">${difPct(s[m[1]], a[m[1]])}</b></span></div>`).join('');
  const maxH = Math.max(1, ...d.horas);
  const barras = d.horas.map((n, h) => `<div title="${h}:00 · ${n}" style="flex:1;display:flex;align-items:flex-end"><div style="width:100%;height:${Math.round(n / maxH * 60) + 2}px;background:${h === d.mejor_hora ? '#ff5a4f' : 'rgba(255,255,255,.28)'};border-radius:3px"></div></div>`).join('');
  const horario = d.mejor_hora === null
    ? '<div class="seg-sub">Aún no hay publicaciones tuyas para calcularlo</div>'
    : `<div style="display:flex;gap:2px;height:64px;align-items:flex-end">${barras}</div><div style="display:flex;justify-content:space-between;font-size:9px;color:rgba(255,255,255,.5);margin-top:3px"><span>0h</span><span>6h</span><span>12h</span><span>18h</span><span>23h</span></div><div style="font-size:12px;margin-top:6px">Sueles publicar más a las <b>${d.mejor_hora}:00</b></div>`;
  const c = d.consumo;
  const consumo = `<div style="display:grid;grid-template-columns:repeat(4,1fr);gap:6px;text-align:center">${[['Vistos',c.vistos],['Me gusta dados',c.me_gusta],['Guardados',c.guardados],['Siguiendo',c.siguiendo]].map(m => `<div><div style="font-size:16px;font-weight:800">${m[1]}</div><div class="seg-sub">${m[0]}</div></div>`).join('')}</div>`;
  box.innerHTML = tarjeta('Total de tus publicaciones', totales)
    + tarjeta('Últimos 7 días frente a los 7 anteriores', comparacion)
    + tarjeta('Horarios de mayor actividad', horario)
    + tarjeta('Tu actividad', consumo)
    + '<div class="glass" style="border-radius:16px;padding:12px"><div class="seg-sub" style="margin-bottom:8px;font-weight:700">Publicaciones más populares</div><div id="statsTop"></div></div>';
  grid.appendChild(box);
  const top = box.querySelector('#statsTop');
  listaPerfilActual = d.top || [];
  if (!listaPerfilActual.length) { top.innerHTML = '<div class="seg-sub">Todavía no hay publicaciones</div>'; return; }
  listaPerfilActual.forEach((it, idx) => {
    const row = document.createElement('div');
    row.style.cssText = 'display:flex;gap:10px;align-items:center;padding:6px 0;cursor:pointer';
    const src = it.tipo === 'video' ? `/thumb/${it.id}` : `/media/${it.id}`;
    row.innerHTML = `<img class="coll-cover" src="${src}" onerror="this.style.visibility='hidden'"><div class="seg-info"><div class="seg-name">${escapeHtml((it.caption || 'Sin descripción').slice(0, 60))}</div><div class="seg-sub">${it.vistas} vistas · ${it.reacciones} me gusta · ${it.comentarios} comentarios</div></div>`;
    row.onclick = () => abrirVisorDesdePerfil(idx);
    top.appendChild(row);
  });
}

async function togglePip() {
  const v = Array.from(document.querySelectorAll('video')).find(x => {
    const r = x.getBoundingClientRect();
    return r.top >= -80 && r.top < window.innerHeight * 0.5 && r.height > 200;
  });
  try {
    if (document.pictureInPictureElement) { await document.exitPictureInPicture(); return; }
    if (!v) { mostrarToast('No hay un video para flotar'); return; }
    if (!document.pictureInPictureEnabled) { mostrarToast('Tu navegador no admite el mini reproductor'); return; }
    await v.requestPictureInPicture();
  } catch (e) { mostrarToast('No se pudo abrir el mini reproductor'); }
}

// ===== v55: bloquear/silenciar, ajustes, respaldo y diagnóstico =====
let ajustesCliente = {pestana_inicial:'parati', autoplay:true, notif_publicaciones:true, cache_max_mb:1500, historias_horas:24};
let feedSucio = false;
let listaBloq = {bloqueados:[], silenciados:[], favoritos:[]};
let diagHtml = '';

async function cargarAjustes() {
  const d = await fetch('/api/ajustes').then(r=>r.json()).catch(()=>null);
  if (!d) return;
  ajustesCliente = d;
  if (d.pestana_inicial && d.pestana_inicial !== 'parati') cambiarSeccion(d.pestana_inicial);
}

function pintarAccionesPerfil(p, esMio) {
  const c = document.getElementById('profAcciones'); if (!c) return;
  if (esMio || !(p.uid > 0)) { c.innerHTML = ''; return; }
  const b = (a, txt, cls) => `<button class="mini-btn ${cls || ''}" onclick="accionPerfil('${a}',${p.uid},${p.bloqueado ? 1 : 0})">${txt}</button>`;
  c.style.flexWrap = 'wrap';
  c.innerHTML = (p.bloqueado ? '' : b('seguir', p.siguiendo ? 'Siguiendo' : 'Seguir', p.siguiendo ? '' : 'coral') + b('favorito', p.favorito ? 'Favorito ✓' : 'Favorito') + b('silenciar', p.silenciado ? 'Silenciado' : 'Silenciar'))
    + b('bloquear', p.bloqueado ? 'Desbloquear' : 'Bloquear') + b('reportar', 'Reportar');
}
async function accionPerfil(accion, uid, estabaBloqueado) {
  if (accion === 'bloquear' && !estabaBloqueado && !confirm('¿Bloquear a este usuario? Dejarás de ver sus publicaciones y de seguirlo.')) return;
  if (accion === 'reportar') {
    if (!confirm('¿Reportar a este usuario?')) return;
    await postJSON('/api/reportar', {tipo: 'usuario', id: uid, motivo: 'inapropiado'});
    mostrarToast('Gracias, el reporte quedó registrado');
    return;
  }
  const base = accion === 'seguir' ? '/api/seguir/' : accion === 'silenciar' ? '/api/silenciar/' : accion === 'favorito' ? '/api/favorito/' : '/api/bloquear/';
  const d = await fetch(base + uid, {method:'POST'}).then(r=>r.json()).catch(()=>({ok:false}));
  if (!d.ok) { mostrarToast('No se pudo completar la acción'); return; }
  if (accion === 'seguir') SIGUIENDO_IDS = d.siguiendo ? [...new Set([...SIGUIENDO_IDS, uid])] : SIGUIENDO_IDS.filter(x => x !== uid);
  if (accion === 'bloquear') SIGUIENDO_IDS = SIGUIENDO_IDS.filter(x => x !== uid);
  feedSucio = true;
  mostrarToast(accion === 'seguir' ? (d.siguiendo ? 'Ahora sigues a este usuario' : 'Dejaste de seguirlo')
    : accion === 'silenciar' ? (d.silenciado ? 'Usuario silenciado' : 'Usuario reactivado')
    : accion === 'favorito' ? (d.favorito ? 'Añadido a tus creadores favoritos' : 'Quitado de favoritos')
    : (d.bloqueado ? 'Usuario bloqueado' : 'Usuario desbloqueado'));
  abrirPerfil(uid);
}

async function abrirAjustes() {
  document.getElementById('ajustesSheet').classList.add('open');
  const d = await fetch('/api/bloqueados').then(r=>r.json()).catch(()=>null);
  if (d) listaBloq = d;
  pintarAjustes();
}
function cerrarAjustes() { document.getElementById('ajustesSheet').classList.remove('open'); }

function chipAj(k, v, label) {
  const t = typeof v === 'number' ? 'n' : typeof v === 'boolean' ? 'b' : 's';
  const dv = typeof v === 'boolean' ? (v ? '1' : '0') : v;
  return `<button class="chip ${ajustesCliente[k] === v ? 'active' : ''}" data-k="${k}" data-v="${dv}" data-t="${t}" onclick="setAjusteBtn(this)">${label}</button>`;
}
async function setAjusteBtn(b) {
  const k = b.dataset.k; let v = b.dataset.v;
  if (b.dataset.t === 'n') v = Number(v); else if (b.dataset.t === 'b') v = (v === '1');
  const d = await postJSON('/api/ajustes', {[k]: v});
  if (d.ok) { ajustesCliente = d.ajustes; pintarAjustes(); mostrarToast('Ajuste guardado'); }
  else mostrarToast('No se pudo guardar');
}

function pintarAjustes() {
  const fila = (u, tipo) => `<div class="set-row"><span>${escapeHtml(u.nombre)} <span class="seg-sub">@${escapeHtml(u.username)}</span></span><button class="mini-btn" data-uid="${u.uid}" data-tipo="${tipo}" onclick="revertirUsuario(this)">${tipo === 'bloqueado' ? 'Desbloquear' : tipo === 'silenciado' ? 'Reactivar' : 'Quitar'}</button></div>`;
  const sec = (t, h) => `<div class="set-sec">${t}</div>${h}`;
  const bloq = listaBloq.bloqueados.length ? listaBloq.bloqueados.map(u => fila(u, 'bloqueado')).join('') : '<div class="seg-sub">Nadie bloqueado</div>';
  const sil = listaBloq.silenciados.length ? listaBloq.silenciados.map(u => fila(u, 'silenciado')).join('') : '<div class="seg-sub">Nadie silenciado</div>';
  const favs = (listaBloq.favoritos || []).length ? listaBloq.favoritos.map(u => fila(u, 'favorito')).join('') : '<div class="seg-sub">Marca creadores como favoritos desde su perfil</div>';
  const A = (k, v, l) => chipAj(k, v, l);
  document.getElementById('ajustesBody').innerHTML =
    sec('Pestaña inicial', `<div class="filter-chips">${[['parati','Para ti'],['siguiendo','Siguiendo'],['amigos','Amigos'],['recientes','Recientes']].map(x => A('pestana_inicial', x[0], x[1])).join('')}</div>`)
    + sec('Reproducción', `<div class="set-row"><span>Reproducción automática</span><div class="filter-chips">${A('autoplay', true, 'Sí')}${A('autoplay', false, 'No')}</div></div>`)
    + sec('Historias', `<div class="set-row"><span>Mostrar publicaciones de las últimas</span><div class="filter-chips">${[[24,'24 h'],[72,'3 días'],[168,'7 días']].map(x => A('historias_horas', x[0], x[1])).join('')}</div></div>`)
    + sec('Notificaciones', `<div class="set-row"><span>Publicaciones nuevas de quienes sigo</span><div class="filter-chips">${A('notif_publicaciones', true, 'Sí')}${A('notif_publicaciones', false, 'No')}</div></div>`)
    + sec('Caché en disco', `<div class="set-row"><span>Tamaño máximo</span><div class="filter-chips">${[500, 1500, 5000].map(v => A('cache_max_mb', v, v >= 1000 ? (v / 1000) + ' GB' : v + ' MB')).join('')}</div></div><div class="filter-chips"><button class="chip" data-q="thumbs" onclick="limpiarCache(this.dataset.q)">Limpiar miniaturas</button><button class="chip" data-q="media" onclick="limpiarCache(this.dataset.q)">Limpiar fotos</button><button class="chip" data-q="todo" onclick="limpiarCache(this.dataset.q)">Limpiar todo</button></div>`)
    + sec('Creadores favoritos', favs)
    + sec('Usuarios bloqueados', bloq)
    + sec('Usuarios silenciados', sil)
    + sec('Cuenta', `<div class="filter-chips"><button class="chip" onclick="cambiarGrupo()">Cambiar de grupo</button><button class="chip" onclick="cerrarSesionTG()">Cerrar sesión</button></div>`)
    + sec('Respaldo de preferencias', `<div class="filter-chips"><button class="chip" onclick="descargarRespaldo()">Descargar respaldo</button><label class="chip" style="cursor:pointer">Restaurar respaldo<input type="file" accept="application/json,.json" style="display:none" onchange="restaurarRespaldo(this)"></label></div>`)
    + sec('Diagnóstico', `<div class="filter-chips"><button class="chip" onclick="cargarDiagnostico()">Actualizar diagnóstico</button></div><div id="diagBox" style="margin-top:8px">${diagHtml}</div>`);
}

async function revertirUsuario(btn) {
  const uid = Number(btn.dataset.uid);
  const url = btn.dataset.tipo === 'bloqueado' ? '/api/bloquear/' : btn.dataset.tipo === 'favorito' ? '/api/favorito/' : '/api/silenciar/';
  const d = await fetch(url + uid, {method:'POST'}).then(r=>r.json()).catch(()=>({ok:false}));
  if (!d.ok) { mostrarToast('No se pudo completar la acción'); return; }
  feedSucio = true;
  const l = await fetch('/api/bloqueados').then(r=>r.json()).catch(()=>null);
  if (l) listaBloq = l;
  pintarAjustes();
}

async function cambiarGrupo() {
  await postJSON('/api/sesion/cambiar', {});
  location.reload();
}
async function cerrarSesionTG() {
  if (!confirm('¿Cerrar la sesión de Telegram en esta app?')) return;
  await postJSON('/api/sesion/salir', {});
  location.reload();
}

async function limpiarCache(q) {
  const r = await postJSON('/api/admin/limpiar', {que: q});
  mostrarToast(r.ok ? ('Liberado ' + r.liberado_mb + ' MB') : 'No se pudo limpiar');
}

async function descargarRespaldo() {
  const d = await fetch('/api/respaldo').then(r=>r.json()).catch(()=>null);
  if (!d) { mostrarToast('No se pudo crear el respaldo'); return; }
  const blob = new Blob([JSON.stringify(d, null, 2)], {type:'application/json'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'teletok_respaldo_' + new Date().toISOString().slice(0, 10) + '.json';
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}
function restaurarRespaldo(inp) {
  const f = inp.files[0]; if (!f) return;
  const rd = new FileReader();
  rd.onload = async () => {
    let data;
    try { data = JSON.parse(rd.result); } catch (e) { mostrarToast('El archivo no es un respaldo válido'); inp.value = ''; return; }
    if (!confirm('Esto reemplazará tus preferencias actuales. ¿Continuar?')) { inp.value = ''; return; }
    const r = await postJSON('/api/restaurar', data);
    mostrarToast(r.ok ? 'Respaldo restaurado' : 'Respaldo inválido');
    inp.value = '';
    if (r.ok) {
      const d = await fetch('/api/ajustes').then(x=>x.json()).catch(()=>null);
      if (d) ajustesCliente = d;
      const l = await fetch('/api/bloqueados').then(x=>x.json()).catch(()=>null);
      if (l) listaBloq = l;
      pintarAjustes(); cargarFeed(true);
    }
  };
  rd.readAsText(f);
}

async function cargarDiagnostico() {
  const box = document.getElementById('diagBox'); if (!box) return;
  box.innerHTML = '<div class="seg-sub">Consultando...</div>';
  const res = await Promise.all([
    fetch('/api/admin/diagnostico').then(r=>r.json()).catch(()=>null),
    fetch('/api/admin/errores').then(r=>r.json()).catch(()=>null)
  ]);
  const d = res[0], e = res[1];
  if (!d) { box.textContent = 'No se pudo obtener el diagnóstico'; return; }
  const fila = (k, v) => `<div class="set-row" style="padding:2px 0"><span>${k}</span><b>${escapeHtml(String(v))}</b></div>`;
  const hms = s => Math.floor(s / 3600) + ' h ' + Math.floor((s % 3600) / 60) + ' min';
  diagHtml = fila('Telegram', d.conexion.telegram_conectado ? 'Conectado' : 'Desconectado')
    + fila('Estado', d.conexion.estado)
    + fila('Publicaciones indexadas', d.conexion.publicaciones)
    + fila('Tiempo activo', hms(d.uptime_s))
    + fila('Memoria del proceso', d.proceso_mb === null ? 'n/d' : d.proceso_mb + ' MB')
    + fila('Caché en RAM', d.ram_cache_mb + ' / ' + d.ram_cache_max_mb + ' MB')
    + fila('Disco: miniaturas / fotos / avatares', d.disco.thumbs_mb + ' / ' + d.disco.media_mb + ' / ' + d.disco.avatars_mb + ' MB')
    + fila('Respuesta media (archivos / API)', d.latencia.media_ms_prom + ' / ' + d.latencia.api_ms_prom + ' ms')
    + fila('Dispositivos activos (10 min)', d.dispositivos.length)
    + fila('Errores registrados', d.errores)
    + fila('Reportes enviados', d.reportes);
  const errs = ((e && e.items) || []).slice(-10).reverse();
  if (errs.length) diagHtml += '<div class="set-sec">Últimos errores</div>' + errs.map(x => `<div style="font-family:monospace;font-size:10px;word-break:break-all;padding:2px 0">${escapeHtml(x)}</div>`).join('');
  box.innerHTML = diagHtml;
}

// ===== v58: Historias =====
let storyGrupos = [], storyG = 0, storyI = 0, storyActivo = false, storyPausado = false, storyRaf = null, storyAcum = 0, storyUltimoTs = 0;

function leerStoriesVistas() { try { return new Set(JSON.parse(localStorage.getItem('tt_stories_vistas') || '[]')); } catch (e) { return new Set(); } }
function marcarStoryVista(id) {
  try { const s = leerStoriesVistas(); s.add(id); localStorage.setItem('tt_stories_vistas', JSON.stringify(Array.from(s).slice(-2000))); } catch (e) {}
}
function reanudarVideoVisible() {
  const feed = document.getElementById('profilePlayerModal').classList.contains('open') ? document.getElementById('profileFeed') : document.getElementById('mainFeed');
  const v = Array.from(feed.querySelectorAll('video')).find(x => { const r = x.getBoundingClientRect(); return r.top >= -80 && r.top < window.innerHeight * 0.5 && r.height > 200; });
  if (v && ajustesCliente.autoplay) v.play().catch(() => {});
}

async function abrirHistorias() {
  ocultarHerramientas();
  document.getElementById('historiasSheet').classList.add('open');
  const body = document.getElementById('historiasBody');
  body.innerHTML = '<div class="center-notice" style="position:relative;min-height:90px">Cargando...</div>';
  const d = await fetch('/api/historias').then(r => r.json()).catch(() => null);
  if (!d) { body.innerHTML = '<div class="center-notice" style="position:relative;min-height:90px">No se pudieron cargar las historias</div>'; return; }
  storyGrupos = d.grupos || [];
  document.getElementById('historiasTitulo').textContent = 'Historias · últimas ' + (d.horas >= 48 ? Math.round(d.horas / 24) + ' días' : d.horas + ' h');
  pintarHistorias();
}
function pintarHistorias() {
  const vistas = leerStoriesVistas();
  const body = document.getElementById('historiasBody');
  if (!storyGrupos.length) { body.innerHTML = '<div class="center-notice" style="position:relative;min-height:110px">No hay historias recientes en el grupo</div>'; return; }
  const orden = storyGrupos.map((g, i) => ({g: g, i: i, nuevo: g.items.some(x => !vistas.has(x.id))}));
  orden.sort((a, b) => Number(b.nuevo) - Number(a.nuevo));
  body.innerHTML = '<div class="hist-grid">' + orden.map(o => `<div class="hist-item" onclick="abrirStory(${o.i})"><div class="ring ${o.nuevo ? '' : 'visto'}"><div class="ring-in">${o.g.tiene_foto ? `<img src="/avatar/${o.g.uid}" onerror="this.remove()">` : escapeHtml(o.g.inicial)}</div></div><span>${escapeHtml(o.g.nombre)}</span><small>${o.g.n} ${o.g.n === 1 ? 'historia' : 'historias'}</small></div>`).join('') + '</div>';
}

function itemStory() { const g = storyGrupos[storyG]; return g ? g.items[storyI] : null; }
function storyVideo() { return document.querySelector('#storyMedia video'); }

function abrirStory(gi) {
  document.getElementById('historiasSheet').classList.remove('open');
  const vistas = leerStoriesVistas();
  const g = storyGrupos[gi]; if (!g) return;
  let i = g.items.findIndex(x => !vistas.has(x.id)); if (i < 0) i = 0;
  storyActivo = true;
  document.getElementById('storyView').classList.add('open');
  document.querySelectorAll('video').forEach(v => { if (!v.closest('#storyMedia')) v.pause(); });
  storyMostrar(gi, i);
}

function storyMostrar(g, i) {
  storyG = g; storyI = i; storyAcum = 0; storyPausado = false;
  const grp = storyGrupos[g], it = grp.items[i];
  marcarStoryVista(it.id);
  document.getElementById('storyBars').innerHTML = grp.items.map((_, k) => `<div class="story-bar"><i style="width:${k < i ? '100' : '0'}%"></i></div>`).join('');
  document.getElementById('storyAv').innerHTML = grp.tiene_foto ? `<img src="/avatar/${grp.uid}" onerror="this.remove()">` : escapeHtml(grp.inicial);
  document.getElementById('storyName').textContent = grp.nombre;
  document.getElementById('storyTime').textContent = tiempoRelativo(new Date(it.ts * 1000).toISOString());
  const cont = document.getElementById('storyMedia');
  if (it.tipo === 'video') {
    cont.innerHTML = `<video src="/media/${it.id}" poster="/thumb/${it.id}" playsinline autoplay preload="auto"></video>`;
    const v = cont.querySelector('video');
    v.muted = isMutedGlobal;
    v.onended = storySiguiente;
    v.play().catch(() => {});
  } else {
    cont.innerHTML = `<img src="/media/${it.id}">`;
  }
  document.getElementById('storyLike').classList.toggle('on', !!it.liked);
  document.getElementById('storyQuick').classList.remove('show');
  document.getElementById('storyInput').value = '';
  const sig = grp.items[i + 1];
  if (sig && sig.tipo === 'video') fetch(`/api/precargar/${sig.id}`).catch(() => {});
  cancelAnimationFrame(storyRaf);
  storyUltimoTs = performance.now();
  storyRaf = requestAnimationFrame(storyLoop);
}

function storyLoop(ts) {
  if (!storyActivo) return;
  const vid = storyVideo();
  let frac = 0;
  if (vid) {
    frac = vid.duration ? vid.currentTime / vid.duration : 0;
  } else {
    if (!storyPausado) storyAcum += ts - storyUltimoTs;
    frac = storyAcum / 5000;
  }
  storyUltimoTs = ts;
  const barra = document.querySelectorAll('#storyBars .story-bar i')[storyI];
  if (barra) barra.style.width = Math.min(100, frac * 100) + '%';
  if (!vid && frac >= 1) { storySiguiente(); return; }
  storyRaf = requestAnimationFrame(storyLoop);
}

function storySiguiente() {
  const g = storyGrupos[storyG];
  if (storyI < g.items.length - 1) storyMostrar(storyG, storyI + 1);
  else if (storyG < storyGrupos.length - 1) storyMostrar(storyG + 1, 0);
  else cerrarStory();
}
function storyAnterior() {
  const vid = storyVideo();
  const avance = vid ? vid.currentTime : storyAcum / 1000;
  if (avance > 2) { storyMostrar(storyG, storyI); return; }
  if (storyI > 0) storyMostrar(storyG, storyI - 1);
  else if (storyG > 0) storyMostrar(storyG - 1, storyGrupos[storyG - 1].items.length - 1);
  else storyMostrar(storyG, 0);
}
function storyPausar() { storyPausado = true; const v = storyVideo(); if (v) v.pause(); }
function storyReanudar() {
  if (document.activeElement && document.activeElement.id === 'storyInput') return;
  storyPausado = false;
  storyUltimoTs = performance.now();
  const v = storyVideo(); if (v) v.play().catch(() => {});
}
function cerrarStory() {
  storyActivo = false;
  cancelAnimationFrame(storyRaf);
  document.getElementById('storyView').classList.remove('open');
  document.getElementById('storyMedia').innerHTML = '';
  document.getElementById('storyInput').blur();
  pintarHistorias();
  reanudarVideoVisible();
}

let storyBadgeTimer = null;
function mostrarBadgeStory(txt, auto) {
  const b = document.getElementById('storyBadge');
  b.textContent = txt; b.classList.add('show');
  clearTimeout(storyBadgeTimer);
  if (auto) storyBadgeTimer = setTimeout(() => b.classList.remove('show'), auto);
}
function ocultarBadgeStory() { document.getElementById('storyBadge').classList.remove('show'); }

function storyConfigurarGestos() {
  const z = document.getElementById('storyZones');
  let x0 = 0, y0 = 0, xUlt = 0, hold = null, sostenido = false;
  z.addEventListener('pointerdown', (e) => {
    x0 = xUlt = e.clientX; y0 = e.clientY; sostenido = false;
    try { z.setPointerCapture(e.pointerId); } catch (err) {}
    hold = setTimeout(() => { sostenido = true; storyPausar(); mostrarBadgeStory('Pausado'); }, 260);
  });
  z.addEventListener('pointermove', (e) => {
    const dx = e.clientX - x0, dy = e.clientY - y0;
    if (!sostenido) { if (Math.abs(dx) > 12 || Math.abs(dy) > 12) clearTimeout(hold); return; }
    const vid = storyVideo();
    if (vid && vid.duration) {
      const paso = (e.clientX - xUlt) / Math.max(1, z.clientWidth) * Math.min(vid.duration, 40) * 1.4;
      vid.currentTime = Math.max(0, Math.min(vid.duration - 0.05, vid.currentTime + paso));
      mostrarBadgeStory((paso >= 0 ? '▶▶ ' : '◀◀ ') + formatearDuracion(vid.currentTime) + ' / ' + formatearDuracion(vid.duration));
    }
    xUlt = e.clientX;
  });
  z.addEventListener('pointerup', (e) => {
    clearTimeout(hold);
    const dx = e.clientX - x0, dy = e.clientY - y0;
    if (sostenido) { sostenido = false; ocultarBadgeStory(); storyReanudar(); return; }
    if (dy > 110 && Math.abs(dx) < 80) { cerrarStory(); return; }
    if (Math.abs(dx) > 12 || Math.abs(dy) > 12) return;
    const r = z.getBoundingClientRect();
    if (e.clientX - r.left > r.width / 2) storySiguiente(); else storyAnterior();
  });
  z.addEventListener('pointercancel', () => {
    clearTimeout(hold);
    if (sostenido) { sostenido = false; ocultarBadgeStory(); storyReanudar(); }
  });
}
storyConfigurarGestos();
document.addEventListener('keydown', (e) => {
  if (!storyActivo || (document.activeElement && document.activeElement.id === 'storyInput')) return;
  if (['ArrowRight', 'ArrowLeft', 'Escape'].includes(e.key)) {
    e.stopImmediatePropagation(); e.preventDefault();
    if (e.key === 'ArrowRight') storySiguiente(); else if (e.key === 'ArrowLeft') storyAnterior(); else cerrarStory();
  }
}, true);

function toggleReaccionesRapidas(forzar) {
  const q = document.getElementById('storyQuick');
  q.classList.toggle('show', typeof forzar === 'boolean' ? forzar : !q.classList.contains('show'));
}
async function reaccionarHistoria() {
  const it = itemStory(); if (!it) return;
  const d = await fetch('/api/like/' + it.id, {method: 'POST'}).then(r => r.json()).catch(() => ({ok: false}));
  if (!d.ok) { mostrarToast('No se pudo reaccionar'); return; }
  it.liked = d.liked;
  document.getElementById('storyLike').classList.toggle('on', !!d.liked);
  if (d.liked) mostrarBadgeStory('♥', 700);
}
async function reaccionRapida(emoji) {
  const it = itemStory(); if (!it) return;
  const r = await postJSON('/api/reaccionar/' + it.id, {emoji: emoji});
  toggleReaccionesRapidas(false);
  if (r.ok) mostrarBadgeStory(emoji, 800); else mostrarToast('No se pudo reaccionar');
}
async function enviarRespuestaHistoria() {
  const it = itemStory(); const inp = document.getElementById('storyInput');
  const t = inp.value.trim();
  if (!it || !t) return;
  const r = await postJSON('/api/comentar/' + it.id, {texto: t});
  if (r.ok) { inp.value = ''; inp.blur(); mostrarBadgeStory('Respuesta enviada', 1200); } else mostrarToast('No se pudo enviar la respuesta');
}

// ===== v52: velocidad persistente, reanudar posición, lista de seguidos =====
const VELOCIDADES = [1, 1.25, 1.5, 2];
let velocidadBase = 1;
try { velocidadBase = parseFloat(localStorage.getItem('tt_vel')) || 1; } catch (e) {}
if (!VELOCIDADES.includes(velocidadBase)) velocidadBase = 1;
function actualizarBotonVel() { const b = document.getElementById('btnVel'); if (b) b.textContent = velocidadBase + 'x'; }
function ciclarVelocidad() {
  velocidadBase = VELOCIDADES[(VELOCIDADES.indexOf(velocidadBase) + 1) % VELOCIDADES.length];
  try { localStorage.setItem('tt_vel', velocidadBase); } catch (e) {}
  document.querySelectorAll('video').forEach(v => { v.playbackRate = velocidadBase; });
  actualizarBotonVel();
  mostrarToast('Velocidad ' + velocidadBase + 'x');
}
document.addEventListener('DOMContentLoaded', actualizarBotonVel);

function leerPosiciones() { try { return JSON.parse(localStorage.getItem('tt_pos') || '{}'); } catch (e) { return {}; } }
function guardarPosicion(id, t, dur) {
  try {
    const m = leerPosiciones();
    if (t > 3 && dur && t < dur - 3) m[id] = Math.floor(t); else delete m[id];
    const claves = Object.keys(m);
    if (claves.length > 300) claves.slice(0, claves.length - 300).forEach(k => delete m[k]);
    localStorage.setItem('tt_pos', JSON.stringify(m));
  } catch (e) {}
}
function configurarReanudar(card, it) {
  const vid = card.querySelector('video');
  if (!vid) return;
  const pos = leerPosiciones()[it.id];
  if (pos) vid.addEventListener('loadedmetadata', () => { if (pos < vid.duration - 3) vid.currentTime = pos; }, { once: true });
  let ultimo = 0;
  vid.addEventListener('timeupdate', () => {
    const ahora = Date.now();
    if (ahora - ultimo > 2000) { ultimo = ahora; guardarPosicion(it.id, vid.currentTime, vid.duration); }
  });
  vid.addEventListener('pause', () => guardarPosicion(it.id, vid.currentTime, vid.duration));
}

async function renderizarSeguidos(grid) {
  const d = await fetch('/api/seguidos').then(r => r.json()).catch(() => ({ items: [] }));
  grid.innerHTML = '';
  if (!d.items.length) {
    grid.innerHTML = '<div class="center-notice" style="position:relative;grid-column:1/-1;min-height:130px">Aún no sigues a nadie</div>';
    return;
  }
  d.items.forEach(u => {
    const row = document.createElement('div');
    row.className = 'seg-row glass';
    row.innerHTML = `<div class="seg-avatar">${u.tiene_foto ? `<img src="/avatar/${u.uid}" onerror="this.remove()">` : escapeHtml(u.inicial)}</div>
      <div class="seg-info"><div class="seg-name">${escapeHtml(u.nombre)}</div><div class="seg-sub">@${escapeHtml(u.username)} · ${u.publicaciones} publicaciones</div></div>
      <button class="seg-btn">Dejar de seguir</button>`;
    row.onclick = () => abrirPerfil(u.uid);
    row.querySelector('.seg-btn').onclick = async (e) => {
      e.stopPropagation();
      await fetch(`/api/seguir/${u.uid}`, { method: 'POST' }).catch(() => {});
      SIGUIENDO_IDS = SIGUIENDO_IDS.filter(x => x !== u.uid);
      row.remove();
      const c = document.getElementById('profSeguidos'); if (c) c.textContent = Math.max(0, parseInt(c.textContent || '0') - 1);
    };
    grid.appendChild(row);
  });
}

function cambiarPestanaPerfil(tab){
  pestanaPerfilActual=tab;
  cargarContenidoPerfil();
  const b=document.querySelector('.profile-tab[data-tab="'+tab+'"]');
  if (b && b.scrollIntoView) b.scrollIntoView({inline:'center', block:'nearest', behavior:'smooth'});
}

function cerrarPerfil() {
  document.getElementById('profileView').classList.remove('open');
  document.body.classList.remove('perfil-abierto');
  if (feedSucio) { feedSucio = false; cargarFeed(true); }
}

function abrirVisorDesdePerfil(indiceInicial) {
  const modal = document.getElementById('profilePlayerModal');
  const pFeed = document.getElementById('profileFeed');
  modal.classList.add('open');
  renderizarTarjetas(pFeed, listaPerfilActual, true, false);
  setTimeout(() => {
    const tarjetas = pFeed.querySelectorAll('.card');
    if (tarjetas[indiceInicial]) {
      tarjetas[indiceInicial].scrollIntoView({ behavior: 'instant' });
    }
  }, 40);
}

function cerrarVisorPerfil() {
  document.querySelectorAll('#profileFeed video').forEach(v => v.pause());
  document.getElementById('profilePlayerModal').classList.remove('open');
}

function escapeHtml(str) {
  return String(str || '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
}

// Atajos de teclado en PC
document.addEventListener('keydown', (e) => {
  if (document.activeElement && document.activeElement.tagName === 'INPUT') return;
  const feed = document.getElementById('profilePlayerModal').classList.contains('open')
    ? document.getElementById('profileFeed')
    : document.getElementById('mainFeed');

  if (e.key === 'ArrowDown') {
    e.preventDefault();
    feed.scrollBy({ top: feed.clientHeight, behavior: 'smooth' });
  } else if (e.key === 'ArrowUp') {
    e.preventDefault();
    feed.scrollBy({ top: -feed.clientHeight, behavior: 'smooth' });
  } else if (e.key === ' ') {
    e.preventDefault();
    const cards = Array.from(feed.querySelectorAll('.card'));
    const visible = cards.find(c => Math.abs(c.getBoundingClientRect().top) < 80);
    const v = visible ? visible.querySelector('video') : null;
    if (v) toggleVideo(v);
  } else if (e.key.toLowerCase() === 'm') {
    toggleMuteGlobal();
  }
});

if (navigator.userAgent.indexOf('; wv)') >= 0) document.body.classList.add('lite');   // WebView de la app: sin desenfoques costosos
document.getElementById('toolsPanel').addEventListener('pointerdown', reiniciarTimerHerramientas);
document.addEventListener('scroll', ocultarHerramientas, true);
document.addEventListener('pointerdown', (e) => {
  const p = document.getElementById('toolsPanel');
  if (p.classList.contains('show') && !p.contains(e.target)) {
    ocultarHerramientas();
    panelRecienCerrado = true;
    setTimeout(() => { panelRecienCerrado = false; }, 450);
  }
}, true);
cargarFeed(true);
cargarAjustes();
marcarBusquedaActiva();
if (!document.pictureInPictureEnabled) { const bp = document.getElementById('btnPip'); if (bp) bp.style.display = 'none'; }
</script>
</body>
</html>
"""


async def api_estado_usuario(request):
    return web.json_response({'siguiendo':estado_usuario['siguiendo']})

async def api_feed(request):
    sec = request.query.get('seccion', 'parati')
    offset = int(request.query.get('offset', '0'))
    limit = int(request.query.get('limit', '15'))
    q = (request.query.get('q') or '').strip().lower()
    tipo_filtro = (request.query.get('tipo') or 'todos').strip().lower()

    sid = (request.query.get('sid') or '')[:40]
    clave_cache = (sec, tipo_filtro, q, request.query.get('fecha', ''), request.query.get('dur', ''),
                   request.query.get('creador', ''), sid)
    en_cache = feed_cache.get(clave_cache) if sid else None
    if en_cache and time.time() - en_cache[0] < 900:
        previos = [items_por_id[i] for i in en_cache[1] if i in items_por_id]
        return _respuesta_feed(previos, offset, limit)

    hoy_str = datetime.datetime.now().strftime('%Y-%m-%d')

    if sec == 'recientes':
        filtrados = [it for it in todos_los_items if it['fecha_iso'] == hoy_str]
    elif sec == 'amigos':
        filtrados = [it for it in todos_los_items if it['uid'] in amigos_ids]
        filtrados = ordenar_por_afinidad(filtrados)
    elif sec == 'guardados':
        filtrados = [it for it in todos_los_items if it['id'] in guardados_ids]
    elif sec == 'siguiendo':
        filtrados = [it for it in todos_los_items if it['uid'] in set(estado_usuario['siguiendo'])]
    else:
        filtrados = ordenar_por_afinidad(list(todos_los_items))

    bloq = set(estado_usuario['bloqueados'])
    sil = set(estado_usuario['silenciados'])
    filtrados = [it for it in filtrados if it['uid'] not in bloq]
    if sec not in ('siguiendo', 'guardados'):
        filtrados = [it for it in filtrados if it['uid'] not in sil]

    if tipo_filtro in ('video', 'photo'):
        filtrados = [it for it in filtrados if it['tipo'] == tipo_filtro]

    if q:
        filtrados = [
            it for it in filtrados
            if q in it['caption'].lower() or q in it['nombre'].lower() or q in it['username'].lower()
        ]

    fecha_f = (request.query.get('fecha') or 'todo').strip().lower()
    dur_f = (request.query.get('dur') or 'todas').strip().lower()
    creador = (request.query.get('creador') or '').strip().lower().lstrip('@')
    if fecha_f in ('hoy', 'semana', 'mes'):
        dias = {'hoy': 0, 'semana': 7, 'mes': 30}[fecha_f]
        limite = (datetime.datetime.now() - datetime.timedelta(days=dias)).strftime('%Y-%m-%d')
        filtrados = [it for it in filtrados if it['fecha_iso'] >= limite]
    if dur_f == 'corta':
        filtrados = [it for it in filtrados if it['tipo'] == 'video' and it['duracion'] < 30]
    elif dur_f == 'media':
        filtrados = [it for it in filtrados if it['tipo'] == 'video' and 30 <= it['duracion'] <= 120]
    elif dur_f == 'larga':
        filtrados = [it for it in filtrados if it['tipo'] == 'video' and it['duracion'] > 120]
    if creador:
        filtrados = [it for it in filtrados if creador in it['username'].lower() or creador in it['nombre'].lower()]

    filtrados = intercalar_usuarios(filtrados)
    if sid:
        feed_cache[clave_cache] = (time.time(), [it['id'] for it in filtrados])
        while len(feed_cache) > 16:
            feed_cache.popitem(last=False)
    return _respuesta_feed(filtrados, offset, limit)


def _respuesta_feed(filtrados, offset, limit):
    pagina = filtrados[offset:offset + limit]
    has_more = (offset + limit) < len(filtrados)
    return web.json_response({
        'listo': len(todos_los_items) > 0 or indexacion_completa,
        'estado': estado_conexion,
        'total_global': len(todos_los_items),
        'has_more': has_more,
        'items': [serializar_item(x) for x in pagina]
    })


async def api_mi_id(request):
    return web.json_response({'uid': mi_usuario_id})


async def api_perfil(request):
    uid = int(request.match_info['uid'])
    info = usuarios_info.get(uid, {
        'uid': uid, 'nombre': 'Usuario', 'username': f'id{uid}', 'inicial': 'U', 'tiene_foto': False, 'bio': ''
    })
    if info.get('bio') is None and uid > 0 and info.get('entity'):
        try:
            full = await client(functions.users.GetFullUserRequest(id=info['entity']))
            info['bio'] = getattr(full.full_user, 'about', '') or ''
        except Exception:
            info['bio'] = ''

    items = list(items_por_usuario.get(uid, []))
    tab = request.query.get('tab', 'publicaciones')
    if uid == mi_usuario_id:
        if tab == 'guardados':
            items = [x for x in todos_los_items if x['id'] in guardados_ids]
        elif tab == 'me_gusta':
            items = [x for x in todos_los_items if x['id'] in set(estado_usuario['me_gusta'])]
        elif tab == 'historial':
            orden = {mid:i for i,mid in enumerate(estado_usuario['historial'])}
            items = sorted([x for x in todos_los_items if x['id'] in orden],key=lambda x:orden[x['id']],reverse=True)
    if uid in estado_usuario['bloqueados'] and uid != mi_usuario_id:
        items = []
    total_reac = sum(x['reacciones'] for x in items)
    total_vistas = sum(x['vistas'] for x in items)

    return web.json_response({
        'uid': uid,
        'nombre': info['nombre'],
        'username': info['username'],
        'inicial': info['inicial'],
        'tiene_foto': info['tiene_foto'],
        'bio': info.get('bio', ''),
        'siguiendo': uid in estado_usuario['siguiendo'],
        'silenciado': uid in estado_usuario['silenciados'],
        'bloqueado': uid in estado_usuario['bloqueados'],
        'favorito': uid in estado_usuario['favoritos'],
        'seguidos': len(estado_usuario['siguiendo']),
        'total_reacciones': total_reac,
        'total_vistas': total_vistas,
        'items': [serializar_item(x) for x in items]
    })


async def api_seguir(request):
    uid=int(request.match_info['uid'])
    if uid<=0 or uid==mi_usuario_id or uid in estado_usuario['bloqueados']:return web.json_response({'ok':False})
    ids=estado_usuario['siguiendo']
    if uid in ids: ids.remove(uid); activo=False
    else:
        ids.append(uid); activo=True
        registrar_afinidad(uid, 8.0)
    guardar_estado_usuario()
    return web.json_response({'ok':True,'siguiendo':activo})

async def api_seguidos(request):
    lista = []
    for uid in estado_usuario['siguiendo']:
        info = usuarios_info.get(uid, {'nombre': 'Usuario', 'username': f'id{uid}', 'inicial': 'U', 'tiene_foto': False})
        lista.append({
            'uid': uid,
            'nombre': info.get('nombre', 'Usuario'),
            'username': info.get('username', f'id{uid}'),
            'inicial': info.get('inicial', 'U'),
            'tiene_foto': bool(info.get('tiene_foto')),
            'publicaciones': len(items_por_usuario.get(uid, [])),
        })
    return web.json_response({'items': lista})


async def _json_body(request):
    try:
        return await request.json()
    except Exception:
        return {}


async def api_notificaciones(request):
    items = sorted(notificaciones, key=lambda n: n['ts'], reverse=True)[:100]
    return web.json_response({'items': items, 'no_leidas': sum(1 for n in notificaciones if not n['leida'])})


async def api_notif_leer(request):
    b = await _json_body(request)
    for n in notificaciones:
        if b.get('todas') or n['id'] == b.get('id'):
            n['leida'] = True
    guardar_notificaciones()
    return web.json_response({'ok': True})


async def api_notif_borrar(request):
    b = await _json_body(request)
    if b.get('todas'):
        notificaciones.clear()
    else:
        notificaciones[:] = [n for n in notificaciones if n['id'] != b.get('id')]
    guardar_notificaciones()
    return web.json_response({'ok': True})


async def api_colecciones(request):
    if request.method == 'GET':
        nombre = request.query.get('nombre')
        if nombre is not None:
            ids = colecciones.get(nombre)
            if ids is None:
                return web.json_response({'ok': False, 'items': []})
            items = [items_por_id[i] for i in ids if i in items_por_id]
            return web.json_response({'ok': True, 'nombre': nombre, 'items': [serializar_item(x) for x in items]})
        lista = []
        for nom, ids in colecciones.items():
            existentes = [i for i in ids if i in items_por_id]
            portada = items_por_id[existentes[-1]] if existentes else None
            lista.append({
                'nombre': nom, 'total': len(existentes), 'ids': ids,
                'portada': portada['id'] if portada else None,
                'portada_tipo': portada['tipo'] if portada else None
            })
        return web.json_response({'items': lista})

    b = await _json_body(request)
    accion = b.get('accion')
    nombre = (b.get('nombre') or '').strip()[:40]
    if accion == 'crear':
        if not nombre or nombre in colecciones:
            return web.json_response({'ok': False})
        colecciones[nombre] = []
    elif accion == 'renombrar':
        nuevo = (b.get('nuevo') or '').strip()[:40]
        if nombre not in colecciones or not nuevo or (nuevo in colecciones and nuevo != nombre):
            return web.json_response({'ok': False})
        nuevas = {(nuevo if k == nombre else k): v for k, v in colecciones.items()}
        colecciones.clear()
        colecciones.update(nuevas)
    elif accion == 'eliminar':
        colecciones.pop(nombre, None)
    elif accion == 'alternar':
        msg_id = b.get('msg_id')
        if nombre not in colecciones or not isinstance(msg_id, int) or msg_id not in items_por_id:
            return web.json_response({'ok': False})
        ids = colecciones[nombre]
        if msg_id in ids:
            ids.remove(msg_id)
            presente = False
        else:
            ids.append(msg_id)
            presente = True
        guardar_colecciones()
        return web.json_response({'ok': True, 'presente': presente})
    else:
        return web.json_response({'ok': False})
    guardar_colecciones()
    return web.json_response({'ok': True})


async def api_hashtags(request):
    q = (request.query.get('q') or '').strip().lower()
    cont = {}
    for it in todos_los_items:
        tags = set(t.lower() for t in re.findall(r'#\w+', it.get('caption') or ''))
        if q.startswith('#'):
            if q not in tags:
                continue
            tags.discard(q)
        for t in tags:
            cont[t] = cont.get(t, 0) + 1
    top = sorted(cont.items(), key=lambda kv: -kv[1])[:12]
    return web.json_response({'items': [{'tag': t, 'n': n} for t, n in top]})


async def api_senal(request):
    b = await _json_body(request)
    try:
        it = items_por_id.get(int(b.get('msg_id')))
        dwell = float(b.get('dwell', 0))
        dur = float(b.get('dur', 0))
    except (TypeError, ValueError):
        return web.json_response({'ok': False})
    if not it or it['uid'] == mi_usuario_id:
        return web.json_response({'ok': False})
    frac = dwell / dur if dur > 0 else (1.0 if dwell >= 8 else 0.0)
    if dwell < 1.5:
        pts = -0.6      # lo salto rapido: menos de esto
    elif frac >= 0.7:
        pts = 1.2       # lo vio casi completo: mas de esto
    else:
        pts = 0.2
    registrar_afinidad(it['uid'], pts)
    registrar_tags(it, pts if pts > 0 else pts * 0.5)
    return web.json_response({'ok': True})


async def api_estadisticas(request):
    mis = list(items_por_usuario.get(mi_usuario_id, []))
    hoy = datetime.date.today()

    def en_rango(it, d0, d1):
        try:
            f = datetime.date.fromisoformat(it['fecha_iso'])
        except ValueError:
            return False
        return d0 <= f <= d1

    def resumen(lista):
        return {
            'publicaciones': len(lista),
            'vistas': sum(x['vistas'] for x in lista),
            'reacciones': sum(x['reacciones'] for x in lista),
            'comentarios': sum(x['comentarios'] for x in lista),
        }

    semana = [x for x in mis if en_rango(x, hoy - datetime.timedelta(days=6), hoy)]
    anterior = [x for x in mis if en_rango(x, hoy - datetime.timedelta(days=13), hoy - datetime.timedelta(days=7))]
    horas = [0] * 24
    for x in mis:
        horas[x.get('hora', 0) % 24] += 1
    mejor = max(range(24), key=lambda h: horas[h]) if mis else None
    top = sorted(mis, key=lambda x: x['vistas'] + x['reacciones'] * 5 + x['comentarios'] * 10, reverse=True)[:5]
    return web.json_response({
        'total': resumen(mis),
        'semana': resumen(semana),
        'semana_anterior': resumen(anterior),
        'horas': horas,
        'mejor_hora': mejor,
        'top': [serializar_item(x) for x in top],
        'consumo': {
            'vistos': len(estado_usuario['historial']),
            'me_gusta': len(estado_usuario['me_gusta']),
            'guardados': len(guardados_ids),
            'siguiendo': len(estado_usuario['siguiendo']),
        }
    })


def _agrupar_por_usuario(lista):
    por = {}
    for it in lista:
        por.setdefault(it['uid'], []).append(it)
    grupos, plano = [], []
    for uid, lst in sorted(por.items(), key=lambda kv: (-afinidad_autores.get(kv[0], 0.0), -max(x.get('ts', 0) for x in kv[1]))):
        lst.sort(key=lambda x: x.get('ts', 0), reverse=True)
        info = usuarios_info.get(uid, {})
        grupos.append({
            'uid': uid, 'nombre': info.get('nombre', 'Usuario'), 'username': info.get('username', f'id{uid}'),
            'inicial': info.get('inicial', 'U'), 'tiene_foto': bool(info.get('tiene_foto')),
            'n': len(lst), 'inicio': len(plano)
        })
        plano.extend(lst)
    return grupos, plano


async def api_resumen(request):
    limite = time.time() - 24 * 3600
    sig = set(estado_usuario['siguiendo']) | set(estado_usuario['favoritos'])
    bloq = set(estado_usuario['bloqueados'])
    sil = set(estado_usuario['silenciados'])
    recientes = [it for it in todos_los_items
                 if it.get('ts', 0) >= limite and it['uid'] not in bloq and it['uid'] != mi_usuario_id]
    modo = 'seguidos'
    elegidos = [it for it in recientes if it['uid'] in sig]
    if not elegidos:
        modo = 'grupo'
        elegidos = [it for it in recientes if it['uid'] not in sil]
    grupos, plano = _agrupar_por_usuario(elegidos)
    return web.json_response({'modo': modo, 'total': len(plano), 'grupos': grupos,
                              'items': [serializar_item(x) for x in plano]})


EMOJIS_REACCION = ('❤️', '🔥', '😂', '😮', '👏', '😢')


async def api_reaccionar(request):
    msg_id = int(request.match_info['msg_id'])
    emoji = (await _json_body(request)).get('emoji')
    it = items_por_id.get(msg_id)
    if emoji not in EMOJIS_REACCION or not it or not entidad_grupo:
        return web.json_response({'ok': False})
    try:
        await client(functions.messages.SendReactionRequest(
            peer=entidad_grupo, msg_id=msg_id, reaction=[types.ReactionEmoji(emoticon=emoji)]))
        registrar_afinidad(it['uid'], 1.5)
        return web.json_response({'ok': True})
    except Exception as e:
        registrar_error('reaccionar', e)
        return web.json_response({'ok': False})


async def api_historias(request):
    horas = ajustes.get('historias_horas', 24)
    limite = time.time() - horas * 3600
    bloq = set(estado_usuario['bloqueados'])
    sil = set(estado_usuario['silenciados'])
    fav = set(estado_usuario['favoritos'])
    sig = set(estado_usuario['siguiendo'])
    por = {}
    for it in todos_los_items:
        if it.get('ts', 0) >= limite and it['uid'] > 0 and it['uid'] not in bloq and it['uid'] not in sil:
            por.setdefault(it['uid'], []).append(it)
    grupos = []
    for uid, lst in por.items():
        lst.sort(key=lambda x: x['ts'])
        lst = lst[-15:]
        info = usuarios_info.get(uid, {})
        grupos.append({
            'uid': uid, 'nombre': info.get('nombre', lst[0]['nombre']), 'username': info.get('username', lst[0]['username']),
            'inicial': info.get('inicial', lst[0]['inicial']), 'tiene_foto': bool(info.get('tiene_foto')),
            'n': len(lst), 'ultimo_ts': lst[-1]['ts'],
            'prioridad': 2 if uid in fav else (1 if uid in sig else 0),
            'items': [serializar_item(x) for x in lst],
        })
    grupos.sort(key=lambda g: (-g['prioridad'], -g['ultimo_ts']))
    return web.json_response({'horas': horas, 'grupos': grupos[:40]})


def _usuario_resumen(uid):
    info = usuarios_info.get(uid, {})
    return {'uid': uid, 'nombre': info.get('nombre', 'Usuario'), 'username': info.get('username', f'id{uid}')}


def _alternar_lista(uid, clave):
    ids = estado_usuario[clave]
    if uid in ids:
        ids.remove(uid)
        return False
    ids.append(uid)
    return True


async def api_bloquear(request):
    uid = int(request.match_info['uid'])
    if uid <= 0 or uid == mi_usuario_id:
        return web.json_response({'ok': False})
    activo = _alternar_lista(uid, 'bloqueados')
    if activo:
        for k in ('siguiendo', 'silenciados', 'favoritos'):
            if uid in estado_usuario[k]:
                estado_usuario[k].remove(uid)
        notificaciones[:] = [n for n in notificaciones if n['uid'] != uid]
        guardar_notificaciones()
    guardar_estado_usuario()
    return web.json_response({'ok': True, 'bloqueado': activo})


async def api_silenciar(request):
    uid = int(request.match_info['uid'])
    if uid <= 0 or uid == mi_usuario_id or uid in estado_usuario['bloqueados']:
        return web.json_response({'ok': False})
    activo = _alternar_lista(uid, 'silenciados')
    if activo:
        notificaciones[:] = [n for n in notificaciones if n['uid'] != uid]
        guardar_notificaciones()
    guardar_estado_usuario()
    return web.json_response({'ok': True, 'silenciado': activo})


async def api_bloqueados(request):
    return web.json_response({
        'bloqueados': [_usuario_resumen(u) for u in estado_usuario['bloqueados']],
        'silenciados': [_usuario_resumen(u) for u in estado_usuario['silenciados']],
        'favoritos': [_usuario_resumen(u) for u in estado_usuario['favoritos']],
    })


async def api_ajustes(request):
    if request.method == 'POST':
        cambios = validar_ajustes(await _json_body(request))
        if not cambios:
            return web.json_response({'ok': False})
        ajustes.update(cambios)
        guardar_ajustes()
        return web.json_response({'ok': True, 'ajustes': ajustes})
    return web.json_response(ajustes)


def _a_enteros(lista):
    return list(dict.fromkeys(int(x) for x in lista if str(x).lstrip('-').isdigit()))


async def api_respaldo(request):
    return web.json_response({
        'version': 1,
        'creado': datetime.datetime.now().isoformat(timespec='seconds'),
        'estado_usuario': estado_usuario,
        'colecciones': colecciones,
        'ajustes': ajustes,
        'afinidad': {'autores': {str(k): round(v, 2) for k, v in afinidad_autores.items()}, 'tags': afinidad_tags},
    }, headers={'Content-Disposition': 'attachment; filename="teletok_respaldo.json"'})


async def api_restaurar(request):
    b = await _json_body(request)
    if not isinstance(b, dict) or b.get('version') != 1:
        return web.json_response({'ok': False})
    eu = b.get('estado_usuario')
    if isinstance(eu, dict):
        for k in estado_usuario:
            if isinstance(eu.get(k), list):
                estado_usuario[k] = _a_enteros(eu[k])
        guardar_estado_usuario()
    col = b.get('colecciones')
    if isinstance(col, dict):
        colecciones.clear()
        for k, v in col.items():
            if isinstance(v, list):
                colecciones[str(k)[:40]] = _a_enteros(v)
        guardar_colecciones()
    ajustes.update(validar_ajustes(b.get('ajustes')))
    guardar_ajustes()
    af = b.get('afinidad')
    if isinstance(af, dict):
        for k, v in (af.get('autores') or {}).items():
            try:
                afinidad_autores[int(k)] = max(-5.0, min(25.0, float(v)))
            except (ValueError, TypeError):
                pass
        for k, v in (af.get('tags') or {}).items():
            try:
                afinidad_tags[str(k)] = max(-5.0, min(20.0, float(v)))
            except (ValueError, TypeError):
                pass
        guardar_afinidad(True)
    return web.json_response({'ok': True})


async def api_admin_diagnostico(request):
    archivos = _archivos_cache()
    por = {'thumbs': 0, 'avatars': 0, 'media': 0}
    for _, tam, _, d in archivos:
        por[d] += tam
    try:
        conectado = bool(client.is_connected())
    except Exception:
        conectado = False

    def prom(dq):
        return round(sum(dq) / len(dq)) if dq else 0

    ahora = time.time()
    dispositivos = [
        {'ip': ip, 'hace_s': int(ahora - v['ultimo']), 'ua': v['ua']}
        for ip, v in sesiones.items() if ahora - v['ultimo'] < 600
    ]
    return web.json_response({
        'conexion': {'estado': estado_conexion, 'telegram_conectado': conectado,
                     'indexacion_completa': indexacion_completa, 'publicaciones': len(todos_los_items)},
        'uptime_s': int(ahora - INICIO),
        'ram_cache_mb': round(ram_cache_actual / 1048576, 1),
        'ram_cache_max_mb': round(MAX_RAM_BYTES / 1048576),
        'proceso_mb': memoria_proceso_mb(),
        'disco': {k + '_mb': round(v / 1048576, 1) for k, v in por.items()},
        'latencia': {'media_ms_prom': prom(latencias['media']), 'api_ms_prom': prom(latencias['api'])},
        'dispositivos': dispositivos,
        'errores': len(errores_recientes),
        'reportes': len(reportes),
    })


async def api_admin_errores(request):
    return web.json_response({'items': list(errores_recientes)})


async def api_admin_limpiar(request):
    b = await _json_body(request)
    que = b.get('que')
    if que not in ('thumbs', 'media', 'todo'):
        return web.json_response({'ok': False})
    dirs = {'thumbs': (THUMBS_DIR,), 'media': (MEDIA_DIR,), 'todo': (THUMBS_DIR, AVATARS_DIR, MEDIA_DIR)}[que]
    liberado = 0
    for d in dirs:
        try:
            for nombre in os.listdir(d):
                ruta = os.path.join(d, nombre)
                try:
                    tam = os.path.getsize(ruta)
                    os.remove(ruta)
                    liberado += tam
                except OSError:
                    pass
        except OSError:
            pass
    if que in ('thumbs', 'todo'):
        thumbs_cache.clear()
    if que == 'todo':
        fotos_perfil_cache.clear()
    if que in ('media', 'todo'):
        videos_ram_cache.clear()
        global ram_cache_actual
        ram_cache_actual = 0
    return web.json_response({'ok': True, 'liberado_mb': round(liberado / 1048576, 1)})


async def api_historial(request):
    msg_id=int(request.match_info['msg_id'])
    if msg_id not in items_por_id:return web.json_response({'ok':False})
    ids=estado_usuario['historial']
    if msg_id in ids:ids.remove(msg_id)
    ids.append(msg_id); del ids[:-500]
    guardar_estado_usuario()
    return web.json_response({'ok':True})


async def api_like(request):
    msg_id = int(request.match_info['msg_id'])
    it = items_por_id.get(msg_id)
    if not it or not entidad_grupo:
        return web.json_response({'ok': False})
    try:
        nuevo_estado = not it['liked']
        reac = [types.ReactionEmoji(emoticon='❤️')] if nuevo_estado else []
        await client(functions.messages.SendReactionRequest(
            peer=entidad_grupo,
            msg_id=msg_id,
            reaction=reac
        ))
        it['liked'] = nuevo_estado
        it['reacciones'] = max(0, it['reacciones'] + (1 if nuevo_estado else -1))
        if nuevo_estado:
            registrar_afinidad(it['uid'], 3.0)
            registrar_tags(it, 3.0)
            if msg_id not in estado_usuario['me_gusta']: estado_usuario['me_gusta'].append(msg_id)
        elif msg_id in estado_usuario['me_gusta']: estado_usuario['me_gusta'].remove(msg_id)
        guardar_estado_usuario()
        return web.json_response({'ok': True, 'liked': it['liked'], 'reacciones': it['reacciones']})
    except Exception:
        return web.json_response({'ok': False})


async def api_guardar_telegram(request):
    msg_id = int(request.match_info['msg_id'])
    it = items_por_id.get(msg_id)
    if not it or not entidad_grupo:
        return web.json_response({'ok': False})
    try:
        await client.forward_messages('me', it['msg'])
        guardados_ids.add(msg_id)
        it['guardado'] = True
        registrar_afinidad(it['uid'], 4.0)
        registrar_tags(it, 4.0)
        return web.json_response({'ok': True})
    except Exception:
        return web.json_response({'ok': False})


async def api_precargar(request):
    msg_id = int(request.match_info['msg_id'])
    it = items_por_id.get(msg_id)
    if not it:
        return web.json_response({'ok': False})
    # Precalienta miniatura en disco y primeros 1.5 MB si es video corto
    thumb_path = os.path.join(THUMBS_DIR, f"{msg_id}.jpg")
    if not os.path.exists(thumb_path):
        try:
            await client.download_media(it['msg'], thumb=-1, file=thumb_path)
        except Exception:
            pass
    if it['tipo'] == 'video':
        asegurar_descarga(msg_id, it['msg'])   # se baja en segundo plano antes de que llegues a verlo
    return web.json_response({'ok': True})


def _reaccion_info(r):
    likes, liked = 0, False
    rs = getattr(r, 'reactions', None)
    for x in (getattr(rs, 'results', None) or []):
        likes += getattr(x, 'count', 0) or 0
        if getattr(x, 'chosen_order', None) is not None:
            liked = True
    return likes, liked


async def api_comentarios(request):
    msg_id = int(request.match_info['msg_id'])
    it = items_por_id.get(msg_id)
    es_mio = bool(it and it['uid'] == mi_usuario_id)
    if not entidad_grupo:
        return web.json_response({'comentarios': [], 'es_mio': es_mio})
    bloq = set(estado_usuario['bloqueados'])
    autor = it['uid'] if it else None
    fijado = comentarios_extra['fijados'].get(str(msg_id))
    resp_map = comentarios_extra['respuestas']
    lista = []
    try:
        async for r in client.iter_messages(entidad_grupo, reply_to=msg_id, limit=100):
            txt = (r.message or '').strip()
            if not txt:
                continue
            s_ = r.sender
            if s_ is None:
                try:
                    s_ = await r.get_sender()
                except Exception:
                    s_ = None
            if isinstance(s_, User):
                fn = getattr(s_, 'first_name', '') or ''
                ln = getattr(s_, 'last_name', '') or ''
                nom = f"{fn} {ln}".strip() or f"Usuario {s_.id}"
                uid = s_.id
                tf = bool(getattr(s_, 'photo', None))
                username = getattr(s_, 'username', '') or ''
            else:
                nom = getattr(s_, 'title', 'Miembro') if s_ else 'Miembro'
                uid = getattr(s_, 'id', 0) if s_ else 0
                tf = False
                username = ''
            if uid in bloq:
                continue
            likes, liked = _reaccion_info(r)
            parent = resp_map.get(str(r.id))
            if parent is None:
                rt = getattr(getattr(r, 'reply_to', None), 'reply_to_msg_id', None)
                if rt and rt != msg_id:
                    parent = rt
            lista.append({
                'id': r.id,
                'uid': uid,
                'nombre': nom,
                'username': username,
                'inicial': (nom[0] if nom else 'U').upper(),
                'tiene_foto': tf,
                'texto': txt,
                'fecha': r.date.strftime('%d/%m %H:%M') if r.date else '',
                'ts': int(r.date.timestamp()) if r.date else 0,
                'likes': likes,
                'liked': liked,
                'mio': bool(getattr(r, 'out', False)),
                'responde_a': parent,
                'fijado': r.id == fijado,
                'es_autor': uid == autor,
            })
    except Exception as e:
        registrar_error('comentarios', e)
    lista.reverse()
    return web.json_response({'comentarios': lista, 'es_mio': es_mio})


async def api_comentar(request):
    msg_id = int(request.match_info['msg_id'])
    if not entidad_grupo:
        return web.json_response({'ok': False})
    try:
        body = await request.json()
        texto = (body.get('texto') or '').strip()[:4000]
        if not texto:
            return web.json_response({'ok': False})
        enviado = await client.send_message(entidad_grupo, texto, reply_to=msg_id)
        nuevo_id = enviado.id if enviado is not None else None
        padre = body.get('responder_a')
        if isinstance(padre, int) and not isinstance(padre, bool) and enviado is not None:
            comentarios_extra['respuestas'][str(enviado.id)] = padre
            guardar_comentarios_extra()
        if msg_id in items_por_id:
            items_por_id[msg_id]['comentarios'] += 1
            registrar_afinidad(items_por_id[msg_id]['uid'], 3.5)
        return web.json_response({'ok': True, 'id': nuevo_id})
    except Exception as e:
        registrar_error('comentar', e)
        return web.json_response({'ok': False})


async def _mensaje_propio(cid):
    if not entidad_grupo:
        return None
    try:
        m = await client.get_messages(entidad_grupo, ids=cid)
    except Exception as e:
        registrar_error('comentario', e)
        return None
    return m if m and getattr(m, 'out', False) else None


async def api_comentario_like(request):
    cid = int(request.match_info['cid'])
    b = await _json_body(request)
    if not entidad_grupo:
        return web.json_response({'ok': False})
    try:
        reac = [types.ReactionEmoji(emoticon='❤️')] if b.get('activo') else []
        await client(functions.messages.SendReactionRequest(peer=entidad_grupo, msg_id=cid, reaction=reac))
        return web.json_response({'ok': True})
    except Exception as e:
        registrar_error('comentario_like', e)
        return web.json_response({'ok': False})


async def api_comentario_editar(request):
    cid = int(request.match_info['cid'])
    texto = ((await _json_body(request)).get('texto') or '').strip()[:4000]
    m = await _mensaje_propio(cid)
    if not m or not texto:
        return web.json_response({'ok': False})
    try:
        await client.edit_message(entidad_grupo, m, texto)
        return web.json_response({'ok': True})
    except Exception as e:
        registrar_error('comentario_editar', e)
        return web.json_response({'ok': False})


async def api_comentario_eliminar(request):
    cid = int(request.match_info['cid'])
    m = await _mensaje_propio(cid)
    if not m:
        return web.json_response({'ok': False})
    try:
        await client.delete_messages(entidad_grupo, [cid])
        comentarios_extra['respuestas'].pop(str(cid), None)
        for k in [k for k, v in comentarios_extra['fijados'].items() if v == cid]:
            comentarios_extra['fijados'].pop(k, None)
        guardar_comentarios_extra()
        return web.json_response({'ok': True})
    except Exception as e:
        registrar_error('comentario_eliminar', e)
        return web.json_response({'ok': False})


async def api_comentario_fijar(request):
    cid = int(request.match_info['cid'])
    b = await _json_body(request)
    msg_id = b.get('msg_id')
    it = items_por_id.get(msg_id) if isinstance(msg_id, int) else None
    if not it or it['uid'] != mi_usuario_id:
        return web.json_response({'ok': False})
    clave = str(msg_id)
    if comentarios_extra['fijados'].get(clave) == cid:
        comentarios_extra['fijados'].pop(clave, None)
        fijado = False
    else:
        comentarios_extra['fijados'][clave] = cid
        fijado = True
    guardar_comentarios_extra()
    return web.json_response({'ok': True, 'fijado': fijado})


async def api_reportar(request):
    b = await _json_body(request)
    tipo, ident = b.get('tipo'), b.get('id')
    if tipo not in ('usuario', 'comentario', 'video') or not isinstance(ident, int) or isinstance(ident, bool):
        return web.json_response({'ok': False})
    if not any(r['tipo'] == tipo and r['id'] == ident for r in reportes):
        reportes.append({'tipo': tipo, 'id': ident, 'motivo': str(b.get('motivo') or 'inapropiado')[:200],
                         'ts': datetime.datetime.now().isoformat(timespec='seconds')})
        guardar_reportes()
    return web.json_response({'ok': True})


async def api_admin_reportes(request):
    return web.json_response({'items': list(reversed(reportes))})


async def api_favorito(request):
    uid = int(request.match_info['uid'])
    if uid <= 0 or uid == mi_usuario_id or uid in estado_usuario['bloqueados']:
        return web.json_response({'ok': False})
    activo = _alternar_lista(uid, 'favoritos')
    if activo:
        registrar_afinidad(uid, 6.0)
    guardar_estado_usuario()
    return web.json_response({'ok': True, 'favorito': activo})


async def servir_avatar(request):
    uid = int(request.match_info['uid'])
    if uid in fotos_perfil_cache:
        data = fotos_perfil_cache[uid]
        if not data:
            return web.Response(status=404)
        return web.Response(body=data, content_type='image/jpeg')

    disk_path = os.path.join(AVATARS_DIR, f"{uid}.jpg")
    if os.path.exists(disk_path):
        with open(disk_path, 'rb') as f:
            data = f.read()
        fotos_perfil_cache[uid] = data
        return web.Response(body=data, content_type='image/jpeg')

    info = usuarios_info.get(uid)
    if not info or not info.get('entity'):
        fotos_perfil_cache[uid] = b''
        return web.Response(status=404)
    try:
        buf = io.BytesIO()
        res = await client.download_profile_photo(info['entity'], file=buf)
        if res:
            data = buf.getvalue()
            fotos_perfil_cache[uid] = data
            with open(disk_path, 'wb') as f:
                f.write(data)
            return web.Response(body=data, content_type='image/jpeg')
    except Exception:
        pass
    fotos_perfil_cache[uid] = b''
    return web.Response(status=404)


async def servir_thumb(request):
    msg_id = int(request.match_info['msg_id'])
    if msg_id in thumbs_cache:
        data = thumbs_cache[msg_id]
        if not data:
            return web.Response(status=404)
        return web.Response(body=data, content_type='image/jpeg')

    disk_path = os.path.join(THUMBS_DIR, f"{msg_id}.jpg")
    if os.path.exists(disk_path):
        with open(disk_path, 'rb') as f:
            data = f.read()
        thumbs_cache[msg_id] = data
        return web.Response(body=data, content_type='image/jpeg')

    it = items_por_id.get(msg_id)
    if not it:
        return web.Response(status=404)
    try:
        buf = io.BytesIO()
        res = await client.download_media(it['msg'], thumb=-1, file=buf)
        if res:
            data = buf.getvalue()
            thumbs_cache[msg_id] = data
            with open(disk_path, 'wb') as f:
                f.write(data)
            return web.Response(body=data, content_type='image/jpeg')
    except Exception:
        pass
    thumbs_cache[msg_id] = b''
    return web.Response(status=404)


VIDEO_DESCARGA_MAX = 500 * 1024 * 1024
descargas = {}
_descargas_sem = None


def ruta_video(msg_id):
    return os.path.join(MEDIA_DIR, f"video_{msg_id}.mp4")


CHUNK_VIDEO = 512 * 1024
PARALELO_VIDEO = 4


async def _leer_trozo(msg, pos, tam):
    async for chunk in client.iter_download(msg.media, offset=pos, limit=1, chunk_size=CHUNK_VIDEO,
                                            request_size=CHUNK_VIDEO, file_size=tam):
        return bytes(chunk)
    return b''


async def _volcar_a_disco(msg, d):
    """Baja el video en trozos de 512 KB con varios pedidos a la vez; `d['bytes']` es lo ya contiguo desde el inicio."""
    d['iniciado'] = True
    tam = d['tam']
    total = -(-tam // CHUNK_VIDEO)
    hechos = [False] * total
    estado = {'sig': 0}
    trabajadores = 1 if total <= 3 else PARALELO_VIDEO
    try:
        f = open(d['parcial'], 'r+b')
    except FileNotFoundError:
        f = open(d['parcial'], 'w+b')
    with f:
        f.truncate(tam)

        async def trabajador(k):
            for idx in range(k, total, trabajadores):
                intentos = 0
                while True:
                    try:
                        datos = await _leer_trozo(msg, idx * CHUNK_VIDEO, tam)
                        esperado = min(CHUNK_VIDEO, tam - idx * CHUNK_VIDEO)
                        if len(datos) != esperado:
                            raise IOError('trozo %d incompleto (%d de %d bytes)' % (idx, len(datos), esperado))
                        break
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        intentos += 1
                        if intentos >= 3:
                            raise
                        await asyncio.sleep(1.0 * intentos)    # p. ej. al cambiar de WiFi a datos
                f.seek(idx * CHUNK_VIDEO)
                f.write(datos)
                f.flush()
                hechos[idx] = True
                while estado['sig'] < total and hechos[estado['sig']]:
                    estado['sig'] += 1
                d['bytes'] = tam if estado['sig'] >= total else estado['sig'] * CHUNK_VIDEO
                d['ultimo'] = time.time()

        tareas = [asyncio.ensure_future(trabajador(k)) for k in range(trabajadores)]
        try:
            await asyncio.gather(*tareas)
        except BaseException:
            for t in tareas:
                t.cancel()
            raise
    if d['bytes'] >= tam:
        os.replace(d['parcial'], d['ruta'])
        d['listo'] = True
    else:
        d['error'] = True


async def _descargar_video(msg_id, d, msg, urgente):
    global _descargas_sem
    try:
        if urgente:
            await _volcar_a_disco(msg, d)
        else:
            if _descargas_sem is None:
                _descargas_sem = asyncio.Semaphore(2)
            async with _descargas_sem:
                await _volcar_a_disco(msg, d)
    except asyncio.CancelledError:
        d['error'] = True
        raise
    except Exception as e:
        d['error'] = True
        registrar_error('descarga_video', e)


def asegurar_descarga(msg_id, msg, urgente=False):
    """Descarga el video completo en segundo plano; se puede reproducir mientras se baja."""
    tam = getattr(getattr(msg, 'file', None), 'size', 0) or 0
    if not tam or tam > VIDEO_DESCARGA_MAX:
        return None
    d = descargas.get(msg_id)
    if d and d['listo'] and not os.path.exists(d['ruta']):
        descargas.pop(msg_id, None)
        d = None
    if d and not d['error']:
        if urgente and not d['iniciado'] and not d['listo'] and d.get('tarea'):
            d['tarea'].cancel()     # estaba en cola como precarga: se pasa al frente
            d = None
        else:
            return d
    ruta = ruta_video(msg_id)
    try:
        if os.path.exists(ruta) and os.path.getsize(ruta) == tam:
            d = {'ruta': ruta, 'parcial': ruta + '.part', 'tam': tam, 'bytes': tam, 'listo': True, 'error': False,
                 'iniciado': True, 'ultimo': time.time(), 'tarea': None}
            descargas[msg_id] = d
            return d
    except OSError:
        pass
    d = {'ruta': ruta, 'parcial': ruta + '.part', 'tam': tam, 'bytes': 0, 'listo': False, 'error': False,
         'iniciado': False, 'ultimo': time.time(), 'tarea': None}
    descargas[msg_id] = d
    try:
        open(d['parcial'], 'wb').close()      # existe desde ya para poder empezar a leerlo
    except OSError:
        pass
    d['tarea'] = asyncio.create_task(_descargar_video(msg_id, d, msg, urgente))
    if len(descargas) > 150:
        for k in [k for k, v in descargas.items() if (v['listo'] or v['error']) and k != msg_id][:50]:
            descargas.pop(k, None)
    return d


async def _servir_desde_disco(response, d, offset, limit):
    """Envia desde el archivo en disco, esperando a que la descarga avance si hace falta. Devuelve bytes enviados."""
    pos, restante, enviados = offset, limit, 0
    try:
        with open(d['ruta'] if d['listo'] else d['parcial'], 'rb') as f:
            while restante > 0:
                disponible = d['tam'] if d['listo'] else d['bytes']
                if pos >= disponible:
                    if d['error'] or time.time() - d['ultimo'] > 25:
                        break
                    await asyncio.sleep(0.04)
                    continue
                f.seek(pos)
                data = f.read(min(restante, disponible - pos, 512 * 1024))
                if not data:
                    await asyncio.sleep(0.04)
                    continue
                await response.write(data)
                pos += len(data)
                restante -= len(data)
                enviados += len(data)
    except (OSError, ConnectionResetError):
        pass
    return enviados


async def servir_media(request):
    msg_id = int(request.match_info['msg_id'])
    it = items_por_id.get(msg_id)
    if not it:
        return web.Response(status=404)
    msg = it['msg']

    if it['tipo'] == 'photo':
        ram_data = get_ram_cache(f"photo_{msg_id}")
        if ram_data:
            return web.Response(body=ram_data, content_type='image/jpeg')

        disk_path = os.path.join(MEDIA_DIR, f"{msg_id}.jpg")
        if os.path.exists(disk_path):
            with open(disk_path, 'rb') as f:
                data = f.read()
            put_ram_cache(f"photo_{msg_id}", data)
            return web.Response(body=data, content_type='image/jpeg')

        buf = io.BytesIO()
        await client.download_media(msg, file=buf)
        data = buf.getvalue()
        if data:
            with open(disk_path, 'wb') as f:
                f.write(data)
            put_ram_cache(f"photo_{msg_id}", data)
        return web.Response(body=data, content_type='image/jpeg')

    file_size = msg.file.size
    mime_type = msg.file.mime_type or 'video/mp4'
    range_header = request.headers.get('Range')

    offset = 0
    limit = file_size
    status = 200
    headers = {'Content-Type': mime_type, 'Accept-Ranges': 'bytes'}

    if range_header and range_header.startswith('bytes='):
        parts = range_header.replace('bytes=', '').split('-')
        offset = int(parts[0]) if parts[0] else 0
        end = int(parts[1]) if len(parts) > 1 and parts[1] else file_size - 1
        limit = end - offset + 1
        status = 206
        headers['Content-Range'] = f'bytes {offset}-{end}/{file_size}'
        headers['Content-Length'] = str(limit)
    else:
        headers['Content-Length'] = str(file_size)

    d = asegurar_descarga(msg_id, msg, urgente=True)
    usar_disco = bool(d and not d['error'] and offset <= (d['tam'] if d['listo'] else d['bytes'] + 8 * 1024 * 1024))

    response = web.StreamResponse(status=status, headers=headers)
    await response.prepare(request)

    enviados = 0
    if usar_disco:
        enviados = await _servir_desde_disco(response, d, offset, limit)
        offset += enviados
    else:
        head_cached = get_ram_cache(f"head_{msg_id}") if offset == 0 else None
        if head_cached:
            trozo = head_cached[:limit]
            await response.write(trozo)
            enviados += len(trozo)
            offset += len(trozo)

    if enviados >= limit:
        return response

    try:
        async for chunk in client.iter_download(msg.media, offset=offset, chunk_size=1024 * 1024):
            if enviados + len(chunk) > limit:
                chunk = chunk[:limit - enviados]
            await response.write(chunk)
            enviados += len(chunk)
            if enviados >= limit:
                break
    except Exception:
        pass
    return response


def limpiar_datos():
    todos_los_items.clear()
    items_por_id.clear()
    items_por_usuario.clear()
    usuarios_info.clear()
    amigos_ids.clear()
    feed_cache.clear()
    descargas.clear()


SESION = {'fase': 'iniciando', 'error': '', 'telefono': '', 'hash': ''}


def _crear_cliente():
    return TelegramClient(os.path.join(DATOS, 'sesion_telegram'), API_ID, API_HASH, **_kwargs_cliente())


async def _tras_autenticar():
    global mi_usuario_id
    SESION['error'] = ''
    if not GRUPO_ORIGEN:
        SESION['fase'] = 'grupo'
        return
    SESION['fase'] = 'listo'
    asyncio.create_task(tarea_conectar_e_indexar())


async def _conectar_y_decidir():
    global client
    SESION['fase'] = 'iniciando'
    try:
        await asyncio.wait_for(client.connect(), timeout=30)
        if not await client.is_user_authorized():
            SESION['fase'] = 'telefono'
            return
        await _tras_autenticar()
    except Exception as e:
        registrar_error('sesion', e)
        if APK and _leer_config().get('transporte') != 'ofuscado' and not SESION.get('_probo_ofuscado'):
            # algunas redes bloquean la conexion normal: se prueba una vez con el transporte ofuscado
            SESION['_probo_ofuscado'] = True
            _guardar_config(transporte='ofuscado')
            try:
                await client.disconnect()
            except Exception:
                pass
            client = _crear_cliente()
            return await _conectar_y_decidir()
        SESION['error'] = f"No se pudo conectar con Telegram: {e}"
        SESION['fase'] = 'sin_conexion'


async def tarea_arranque():
    if not APK:
        SESION['fase'] = 'listo'
        await tarea_conectar_e_indexar()
        return
    if not API_ID:
        SESION['fase'] = 'credenciales'
        return
    await _conectar_y_decidir()


_fondo_bytes = None


def _cargar_fondo():
    global _fondo_bytes
    if _fondo_bytes is None:
        try:
            import base64
            import fondo_data         # lo genera preparar.py desde fondo.mp4
            _fondo_bytes = base64.b64decode(fondo_data.DATOS)
        except Exception:
            _fondo_bytes = b''
    return _fondo_bytes


async def api_fondo(request):
    datos = _cargar_fondo()
    if not datos:
        return web.Response(status=404)
    tam = len(datos)
    ini, fin, status = 0, tam - 1, 200
    m = re.match(r'bytes=(\d*)-(\d*)', request.headers.get('Range', ''))
    if m and (m.group(1) or m.group(2)):
        if m.group(1):
            ini = int(m.group(1))
            fin = int(m.group(2)) if m.group(2) else tam - 1
        else:
            ini = max(0, tam - int(m.group(2)))
        fin = min(fin, tam - 1)
        if ini > fin:
            return web.Response(status=416, headers={'Content-Range': 'bytes */%d' % tam})
        status = 206
    cab = {'Accept-Ranges': 'bytes', 'Cache-Control': 'max-age=86400'}
    if status == 206:
        cab['Content-Range'] = 'bytes %d-%d/%d' % (ini, fin, tam)
    return web.Response(status=status, body=datos[ini:fin + 1], content_type='video/mp4', headers=cab)


def _ok(**extra):
    return web.json_response({'ok': True, **extra})


def _fallo(msg):
    return web.json_response({'ok': False, 'error': msg})


async def api_sesion(request):
    return web.json_response({'fase': SESION['fase'], 'error': SESION['error'], 'telefono': SESION['telefono']})


async def api_sesion_credenciales(request):
    global API_ID, API_HASH, client
    b = await _json_body(request)
    api_id = str(b.get('api_id', '')).strip()
    api_hash = str(b.get('api_hash', '')).strip()
    if not api_id.isdigit() or not re.fullmatch(r'[0-9a-fA-F]{32}', api_hash):
        return _fallo('Revisa el API_ID (solo números) y el API_HASH (32 caracteres).')
    _guardar_config(api_id=api_id, api_hash=api_hash)
    API_ID, API_HASH = int(api_id), api_hash
    client = _crear_cliente()
    asyncio.create_task(_conectar_y_decidir())
    return _ok()


async def api_sesion_reintentar(request):
    asyncio.create_task(_conectar_y_decidir())
    return _ok()


async def api_sesion_telefono(request):
    b = await _json_body(request)
    tel = re.sub(r'[^0-9+]', '', str(b.get('telefono', '')))
    if client is None or len(tel) < 8 or not tel.startswith('+'):
        return _fallo('Escribe tu número con el código de país, por ejemplo +51987654321.')
    try:
        if not client.is_connected():
            await client.connect()
        r = await client.send_code_request(tel)
        SESION.update(telefono=tel, hash=r.phone_code_hash, fase='codigo', error='')
        return _ok()
    except errors.PhoneNumberInvalidError:
        return _fallo('Ese número no es válido.')
    except errors.FloodWaitError as e:
        return _fallo(f'Telegram pide esperar {e.seconds} segundos antes de pedir otro código.')
    except Exception as e:
        registrar_error('sesion_telefono', e)
        return _fallo(f'No se pudo pedir el código: {e}')


async def api_sesion_codigo(request):
    b = await _json_body(request)
    code = re.sub(r'[^0-9]', '', str(b.get('codigo', '')))
    if not code:
        return _fallo('Escribe el código que te llegó a Telegram.')
    try:
        await client.sign_in(phone=SESION['telefono'], code=code, phone_code_hash=SESION['hash'])
    except errors.SessionPasswordNeededError:
        SESION['fase'] = 'password'
        return _ok()
    except errors.PhoneCodeInvalidError:
        return _fallo('El código no es correcto.')
    except errors.PhoneCodeExpiredError:
        SESION['fase'] = 'telefono'
        return _fallo('El código venció. Pide uno nuevo.')
    except errors.FloodWaitError as e:
        return _fallo(f'Demasiados intentos. Espera {e.seconds} segundos.')
    except Exception as e:
        registrar_error('sesion_codigo', e)
        return _fallo(f'No se pudo iniciar sesión: {e}')
    await _tras_autenticar()
    return _ok()


async def api_sesion_password(request):
    b = await _json_body(request)
    pw = str(b.get('password', ''))
    if not pw:
        return _fallo('Escribe tu contraseña de verificación en dos pasos.')
    try:
        await client.sign_in(password=pw)
    except errors.PasswordHashInvalidError:
        return _fallo('La contraseña no es correcta.')
    except errors.FloodWaitError as e:
        return _fallo(f'Demasiados intentos. Espera {e.seconds} segundos.')
    except Exception as e:
        registrar_error('sesion_password', e)
        return _fallo(f'No se pudo iniciar sesión: {e}')
    await _tras_autenticar()
    return _ok()


async def api_sesion_grupos(request):
    lista = []
    try:
        async for d in client.iter_dialogs(limit=300):
            if d.is_group or d.is_channel:
                lista.append({'id': d.id, 'titulo': d.name or 'Sin nombre',
                              'tipo': 'Canal' if (d.is_channel and not d.is_group) else 'Grupo'})
    except Exception as e:
        registrar_error('sesion_grupos', e)
    return web.json_response({'grupos': lista})


async def api_sesion_grupo(request):
    global GRUPO_ORIGEN
    b = await _json_body(request)
    gid = b.get('id')
    if not isinstance(gid, int) or isinstance(gid, bool):
        return _fallo('Grupo no válido.')
    GRUPO_ORIGEN = gid
    _guardar_config(grupo=gid)
    limpiar_datos()
    SESION['fase'] = 'listo'
    asyncio.create_task(tarea_conectar_e_indexar())
    return _ok()


async def api_sesion_cambiar(request):
    SESION['fase'] = 'grupo'
    return _ok()


async def api_sesion_salir(request):
    global client, GRUPO_ORIGEN
    try:
        await client.log_out()
    except Exception as e:
        registrar_error('sesion_salir', e)
    client = _crear_cliente()
    GRUPO_ORIGEN = 0
    _guardar_config(grupo=0)
    limpiar_datos()
    SESION.update(fase='telefono', telefono='', hash='', error='')
    return _ok()


LOGIN_HTML = r"""<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>TeleTok</title>
<style>
:root{--coral:#ff5a4f}
*{box-sizing:border-box}
html,body{margin:0;min-height:100%;background:#000;color:#fff;font-family:system-ui,-apple-system,Roboto,sans-serif}
#bgv{position:fixed;inset:0;width:100%;height:100%;object-fit:cover;z-index:0;background:#000}
.velo{position:fixed;inset:0;z-index:1;background:linear-gradient(180deg,rgba(0,0,0,.45),rgba(0,0,0,.72))}
.wrap{position:relative;z-index:2;max-width:420px;margin:0 auto;padding:calc(env(safe-area-inset-top,0px) + 36px) 22px 40px}
h1{font-size:30px;margin:0 0 4px}h1 b{color:var(--coral)}
p{color:#bbb;font-size:14px;line-height:1.45}
.card{background:linear-gradient(135deg,rgba(120,122,128,.26),rgba(60,62,68,.14));border:1px solid rgba(255,255,255,.12);border-radius:20px;padding:18px;margin-top:18px}
label{display:block;font-size:12px;color:#aaa;margin:12px 0 6px}
input{width:100%;padding:13px 14px;border-radius:14px;border:1px solid rgba(255,255,255,.2);background:rgba(0,0,0,.4);color:#fff;font-size:16px;outline:none}
input:focus{border-color:var(--coral)}
button{width:100%;margin-top:16px;padding:14px;border:0;border-radius:999px;background:var(--coral);color:#fff;font-size:16px;font-weight:700}
button.sec{background:transparent;border:1px solid rgba(255,255,255,.3);margin-top:10px;font-weight:600}
button:disabled{opacity:.5}
.err{color:#ff8a80;font-size:13px;margin-top:12px;min-height:18px}
.g{display:flex;justify-content:space-between;gap:10px;padding:13px 6px;border-bottom:1px solid rgba(255,255,255,.08)}
.g small{color:#888}
a{color:var(--coral)}
</style></head><body>
<video id="bgv" src="/fondo.mp4" autoplay muted loop playsinline preload="auto"></video><div class="velo"></div>
<div class="wrap">
<h1>Tele<b>Tok</b></h1>
<div id="paso"></div>
</div>
<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
let fase='',grupos=[];
const bgv=document.getElementById('bgv');bgv.addEventListener('error',()=>{bgv.style.display='none'});bgv.play().catch(()=>{});
async function post(url,data){
  try{const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data||{})});return await r.json()}
  catch(e){return {ok:false,error:'No se pudo comunicar con la app.'}}
}
function errorMsg(t){const e=$('err');if(e)e.textContent=t||''}
async function enviar(url,datos,btn){
  btn.disabled=true;errorMsg('');
  const r=await post(url,datos);
  btn.disabled=false;
  if(!r.ok)errorMsg(r.error||'Algo salió mal.');
  else refrescar();
}
function pintar(s){
  const p=$('paso');
  if(s.fase==='listo'){location.href='/';return}
  if(s.fase===fase&&s.fase!=='grupo'&&s.fase!=='sin_conexion'){return}
  fase=s.fase;
  if(s.fase==='iniciando'){p.innerHTML='<div class="card"><p>Conectando con Telegram…</p></div>';return}
  if(s.fase==='sin_conexion'){p.innerHTML='<div class="card"><p>'+esc(s.error||'Sin conexión con Telegram.')+'</p><button id="b">Reintentar</button></div>';$('b').onclick=()=>post('/api/sesion/reintentar').then(refrescar);return}
  if(s.fase==='credenciales'){
    p.innerHTML='<p>Para usar TeleTok necesitas las credenciales de tu app de Telegram. Entra a <a href="https://my.telegram.org" target="_blank">my.telegram.org</a>, inicia sesión, abre “API development tools” y copia el <b>api_id</b> y el <b>api_hash</b>.</p>'
    +'<div class="card"><label>API_ID</label><input id="a" inputmode="numeric" autocomplete="off"><label>API_HASH</label><input id="h" autocomplete="off" autocapitalize="off"><div class="err" id="err"></div><button id="b">Guardar</button></div>';
    $('b').onclick=()=>enviar('/api/sesion/credenciales',{api_id:$('a').value,api_hash:$('h').value},$('b'));return}
  if(s.fase==='telefono'){
    p.innerHTML='<p>Inicia sesión con tu número de Telegram. Te enviaremos un código a tu app de Telegram.</p>'
    +'<div class="card"><label>Número con código de país</label><input id="t" type="tel" placeholder="+51 987 654 321" autocomplete="tel"><div class="err" id="err">'+esc(s.error||'')+'</div><button id="b">Enviar código</button></div>';
    $('b').onclick=()=>enviar('/api/sesion/telefono',{telefono:$('t').value},$('b'));return}
  if(s.fase==='codigo'){
    p.innerHTML='<p>Abre tu app de Telegram: te llegó un mensaje de <b>Telegram</b> con el código para <b>'+esc(s.telefono)+'</b>.</p>'
    +'<div class="card"><label>Código</label><input id="c" type="tel" inputmode="numeric" autocomplete="one-time-code" placeholder="12345"><div class="err" id="err"></div><button id="b">Entrar</button><button class="sec" id="x">Usar otro número</button></div>';
    $('b').onclick=()=>enviar('/api/sesion/codigo',{codigo:$('c').value},$('b'));
    $('x').onclick=()=>{fase='';pintar({fase:'telefono',error:''});};return}
  if(s.fase==='password'){
    p.innerHTML='<p>Tu cuenta tiene verificación en dos pasos. Escribe tu contraseña de Telegram.</p>'
    +'<div class="card"><label>Contraseña</label><input id="w" type="password" autocomplete="current-password"><div class="err" id="err"></div><button id="b">Continuar</button></div>';
    $('b').onclick=()=>enviar('/api/sesion/password',{password:$('w').value},$('b'));return}
  if(s.fase==='grupo'){
    p.innerHTML='<p>Elige el grupo o canal con el que quieres usar TeleTok.</p><div class="card"><input id="q" placeholder="Buscar…"><div id="lista"><p>Cargando tus grupos…</p></div></div>';
    $('q').oninput=listar;
    fetch('/api/sesion/grupos').then(r=>r.json()).then(d=>{grupos=d.grupos||[];listar()});return}
}
function listar(){
  const q=($('q')||{}).value||'';const t=q.toLowerCase();
  const l=grupos.filter(g=>g.titulo.toLowerCase().includes(t));
  $('lista').innerHTML=l.length?l.map((g,i)=>'<div class="g" data-i="'+i+'"><span>'+esc(g.titulo)+'</span><small>'+g.tipo+'</small></div>').join(''):'<p>No hay grupos con ese nombre.</p>';
  $('lista').querySelectorAll('.g').forEach(el=>el.onclick=async()=>{const g=l[+el.dataset.i];const r=await post('/api/sesion/grupo',{id:g.id});if(r.ok)refrescar();else errorMsg(r.error)});
}
async function refrescar(){
  try{const s=await (await fetch('/api/sesion')).json();pintar(s)}catch(e){}
}
refrescar();setInterval(()=>{if(fase==='iniciando')refrescar()},1200);
</script></body></html>
"""


async def index(request):
    if SESION['fase'] != 'listo':
        return web.Response(text=LOGIN_HTML, content_type='text/html')
    return web.Response(text=HTML_APP, content_type='text/html')


@web.middleware
async def seguridad_mw(request, handler):
    ip = request.remote or 'desconocida'
    local = ip in ('127.0.0.1', '::1') and not os.environ.get('TELETOK_TOKEN_LOCAL')
    if TOKEN_REQUERIDO and not local:
        tok = request.query.get('token') or request.cookies.get('teletok_token') or ''
        if not hmac.compare_digest(tok.encode(), TOKEN.encode()):
            if not _permitir('fallo:' + ip, 20, 600):
                return web.Response(status=429, text='Demasiados intentos. Espera unos minutos.')
            return web.Response(status=401, text='Acceso no autorizado. Abre el enlace con ?token= que aparece en la consola de TeleTok.')
    if not _permitir('gen:' + ip, 2400, 60):
        return web.Response(status=429, text='Demasiadas solicitudes.')
    if request.method == 'POST' and not _permitir('post:' + ip, 240, 60):
        return web.Response(status=429, text='Demasiadas solicitudes.')
    es_admin = request.path.startswith('/api/admin') or request.path in ('/api/respaldo', '/api/restaurar')
    if es_admin and not (local or TOKEN_REQUERIDO):
        return web.json_response({'ok': False, 'error': 'solo desde este equipo'}, status=403)

    sesiones[ip] = {'ultimo': time.time(), 'ua': request.headers.get('User-Agent', '')[:80]}
    t0 = time.perf_counter()
    try:
        resp = await handler(request)
    except web.HTTPException:
        raise
    except (asyncio.CancelledError, ConnectionResetError):
        raise
    except Exception as e:
        registrar_error(request.path, e)
        return web.json_response({'ok': False, 'error': 'interno'}, status=500)
    ms = (time.perf_counter() - t0) * 1000
    cat = 'media' if request.path.startswith(('/media/', '/thumb/', '/avatar/')) else 'api'
    latencias[cat].append(ms)
    if TOKEN_REQUERIDO and not local and request.path == '/' and request.query.get('token'):
        resp.set_cookie('teletok_token', TOKEN, max_age=60 * 60 * 24 * 365, httponly=True, samesite='Lax')
    return resp


async def cabeceras_seguridad(request, response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('Referrer-Policy', 'no-referrer')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    if request.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'


async def tarea_vigilante_conexion():
    """Reconecta con Telegram si se cae y mantiene la cache bajo control."""
    ciclo = 0
    while True:
        await asyncio.sleep(30)
        ciclo += 1
        try:
            if entidad_grupo is not None and not client.is_connected():
                registrar_error('conexion', Exception('Telegram desconectado, reintentando'))
                await asyncio.wait_for(client.connect(), timeout=20)
        except Exception as e:
            registrar_error('conexion', e)
        try:
            recortar_caches_ram()
            if ciclo % 120 == 1:  # al iniciar y luego cada hora
                limpiar_temporales()
                await asyncio.to_thread(limpiar_cache_disco, ajustes.get('cache_max_mb', 1500))
        except Exception as e:
            registrar_error('cache', e)


def silenciar_winerror(loop, context):
    exc = context.get('exception')
    if isinstance(exc, ConnectionResetError):
        return
    if exc is not None:
        registrar_error('asyncio', exc)
    loop.default_exception_handler(context)


async def main():
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(silenciar_winerror)

    app = web.Application(middlewares=[seguridad_mw])
    app.on_response_prepare.append(cabeceras_seguridad)
    app.router.add_get('/', index)
    app.router.add_get('/fondo.mp4', api_fondo)
    app.router.add_get('/api/sesion', api_sesion)
    app.router.add_post('/api/sesion/credenciales', api_sesion_credenciales)
    app.router.add_post('/api/sesion/reintentar', api_sesion_reintentar)
    app.router.add_post('/api/sesion/telefono', api_sesion_telefono)
    app.router.add_post('/api/sesion/codigo', api_sesion_codigo)
    app.router.add_post('/api/sesion/password', api_sesion_password)
    app.router.add_get('/api/sesion/grupos', api_sesion_grupos)
    app.router.add_post('/api/sesion/grupo', api_sesion_grupo)
    app.router.add_post('/api/sesion/cambiar', api_sesion_cambiar)
    app.router.add_post('/api/sesion/salir', api_sesion_salir)
    app.router.add_get('/api/feed', api_feed)
    app.router.add_get('/api/estado_usuario', api_estado_usuario)
    app.router.add_get('/api/mi_id', api_mi_id)
    app.router.add_post('/api/seguir/{uid}', api_seguir)
    app.router.add_get('/api/seguidos', api_seguidos)
    app.router.add_get('/api/notificaciones', api_notificaciones)
    app.router.add_post('/api/notificaciones/leer', api_notif_leer)
    app.router.add_post('/api/notificaciones/borrar', api_notif_borrar)
    app.router.add_get('/api/colecciones', api_colecciones)
    app.router.add_post('/api/colecciones', api_colecciones)
    app.router.add_get('/api/hashtags', api_hashtags)
    app.router.add_post('/api/senal', api_senal)
    app.router.add_get('/api/estadisticas', api_estadisticas)
    app.router.add_get('/api/resumen', api_resumen)
    app.router.add_get('/api/historias', api_historias)
    app.router.add_post('/api/reaccionar/{msg_id}', api_reaccionar)
    app.router.add_post('/api/bloquear/{uid}', api_bloquear)
    app.router.add_post('/api/silenciar/{uid}', api_silenciar)
    app.router.add_get('/api/bloqueados', api_bloqueados)
    app.router.add_get('/api/ajustes', api_ajustes)
    app.router.add_post('/api/ajustes', api_ajustes)
    app.router.add_get('/api/respaldo', api_respaldo)
    app.router.add_post('/api/restaurar', api_restaurar)
    app.router.add_get('/api/admin/diagnostico', api_admin_diagnostico)
    app.router.add_get('/api/admin/errores', api_admin_errores)
    app.router.add_get('/api/admin/reportes', api_admin_reportes)
    app.router.add_post('/api/comentario/{cid}/like', api_comentario_like)
    app.router.add_post('/api/comentario/{cid}/editar', api_comentario_editar)
    app.router.add_post('/api/comentario/{cid}/eliminar', api_comentario_eliminar)
    app.router.add_post('/api/comentario/{cid}/fijar', api_comentario_fijar)
    app.router.add_post('/api/reportar', api_reportar)
    app.router.add_post('/api/favorito/{uid}', api_favorito)
    app.router.add_post('/api/admin/limpiar', api_admin_limpiar)
    app.router.add_post('/api/historial/{msg_id}', api_historial)
    app.router.add_get('/api/perfil/{uid}', api_perfil)
    app.router.add_post('/api/like/{msg_id}', api_like)
    app.router.add_post('/api/guardar/{msg_id}', api_guardar_telegram)
    app.router.add_get('/api/precargar/{msg_id}', api_precargar)
    app.router.add_get('/api/comentarios/{msg_id}', api_comentarios)
    app.router.add_post('/api/comentar/{msg_id}', api_comentar)
    app.router.add_get('/avatar/{uid}', servir_avatar)
    app.router.add_get('/thumb/{msg_id}', servir_thumb)
    app.router.add_get('/media/{msg_id}', servir_media)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, os.environ.get('TELETOK_HOST', '0.0.0.0'), PUERTO)
    await site.start()

    ips = obtener_ips_locales()
    print("=" * 52)
    print(f"En tu PC:      http://127.0.0.1:{PUERTO}")
    sufijo = f"/?token={TOKEN}" if TOKEN_REQUERIDO else ""
    for ip in ips:
        print(f"En tu Celular: http://{ip}:{PUERTO}{sufijo}")
    if TOKEN_REQUERIDO:
        print("Desde otros dispositivos hace falta el enlace con token (la PC no lo necesita).")
    else:
        print("AVISO: TELETOK_SIN_TOKEN=1, cualquiera en tu red puede abrir TeleTok.")
    print("=" * 52)

    asyncio.create_task(tarea_arranque())
    asyncio.create_task(tarea_vigilante_conexion())
    await asyncio.Event().wait()


if __name__ == '__main__':
    asyncio.run(main())
