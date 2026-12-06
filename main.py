"""Punto de entrada desde Android (MainActivity llama a iniciar())."""
import asyncio
import os
import threading
import traceback

_estado = {"error": "", "crypto": "", "puerto": None, "token": None, "hilo": None}
_cerrojo = threading.Lock()


def iniciar(datos, puerto, token):
    """Arranca el servidor interno una sola vez por proceso. Si la app se cierra y se vuelve a abrir
    mientras Android mantiene el proceso vivo, devuelve el mismo puerto y token en vez de arrancar otro."""
    with _cerrojo:
        hilo = _estado["hilo"]
        if hilo is not None:
            return [int(_estado["puerto"]), str(_estado["token"])]
        _estado.update(puerto=int(puerto), token=str(token), error="")
        os.environ.update({
            "TELETOK_APK": "1",
            "TELETOK_DATOS": str(datos),
            "PORT": str(puerto),
            "TELETOK_HOST": "127.0.0.1",
            "TELETOK_TOKEN": str(token),
            "TELETOK_TOKEN_LOCAL": "1",
        })
        os.makedirs(str(datos), exist_ok=True)
        _estado["hilo"] = threading.Thread(target=_correr, daemon=True)
        _estado["hilo"].start()
        return [int(puerto), str(token)]


def _correr():
    try:
        # Telethon necesita un bucle de eventos ya creado en este hilo cuando se importa el modulo
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        import acelerar
        _estado["crypto"] = acelerar.aplicar()
        import tiktok_tg
        loop.run_until_complete(tiktok_tg.main())
    except BaseException:
        _estado["error"] = traceback.format_exc()


def error():
    return _estado["error"]


def crypto():
    return _estado["crypto"]
