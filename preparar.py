"""Coloca los archivos sueltos en la estructura de carpetas que necesita Android.
Permite subir todo plano a GitHub (por ejemplo desde el celular) y que el flujo lo ordene solo."""
import os
import re
import shutil

MOVER = {
    "app_build.gradle": "app/build.gradle",
    "AndroidManifest.xml": "app/src/main/AndroidManifest.xml",
    "MainActivity.java": "app/src/main/java/com/teletok/app/MainActivity.java",
    "main.py": "app/src/main/python/main.py",
    "acelerar.py": "app/src/main/python/acelerar.py",
    "tiktok_tg.py": "app/src/main/python/tiktok_tg.py",
}

# Se borra cualquier carpeta "app" que hubiera en el repositorio (restos de otras versiones) y se arma desde cero
shutil.rmtree("app", ignore_errors=True)
faltan = [origen for origen in MOVER if not os.path.exists(origen)]
if faltan:
    raise SystemExit("Faltan estos archivos sueltos en la RAIZ del repositorio: " + ", ".join(faltan))
for origen, destino in MOVER.items():
    os.makedirs(os.path.dirname(destino), exist_ok=True)
    shutil.copyfile(origen, destino)
print("Proyecto listo:", ", ".join(MOVER.values()))

# --- Credenciales de Telegram incluidas en la app (vienen de los "secretos" de GitHub) ---
api_id = os.environ.get("TG_API_ID", "").strip()
api_hash = os.environ.get("TG_API_HASH", "").strip()
if os.environ.get("GITHUB_ACTIONS") and not (api_id and api_hash):
    raise SystemExit(
        "Faltan los secretos TG_API_ID y TG_API_HASH. En GitHub: Settings > Secrets and variables > Actions > "
        "New repository secret (crea los dos) y vuelve a ejecutar la compilacion.")
if api_id or api_hash:
    if not api_id.isdigit() or not re.fullmatch(r"[0-9a-fA-F]{32}", api_hash):
        raise SystemExit("TG_API_ID debe ser solo numeros y TG_API_HASH debe tener 32 caracteres (0-9, a-f).")
    destino = "app/src/main/python/credenciales.py"
    os.makedirs(os.path.dirname(destino), exist_ok=True)
    with open(destino, "w", encoding="utf-8") as f:
        f.write("API_ID = %d\nAPI_HASH = %r\n" % (int(api_id), api_hash))
    print("Credenciales de Telegram incluidas en la app (api_id termina en ...%s)" % api_id[-3:])

# --- Video de fondo del inicio de sesion (opcional: pon tu propio fondo.mp4 junto a este archivo) ---
if os.path.exists("fondo.mp4"):
    import base64
    with open("fondo.mp4", "rb") as f:
        crudo = f.read()
    if len(crudo) > 8 * 1024 * 1024:
        raise SystemExit("fondo.mp4 pesa mas de 8 MB: usa uno mas corto o comprimido.")
    destino = "app/src/main/python/fondo_data.py"
    os.makedirs(os.path.dirname(destino), exist_ok=True)
    with open(destino, "w", encoding="utf-8") as f:
        f.write("DATOS = %r\n" % base64.b64encode(crudo).decode("ascii"))
    print("Video de fondo incluido (%d KB)" % (len(crudo) // 1024))

# --- Estilo "Theme.TeleTok": algunos manifiestos lo piden por nombre; se define aqui para que siempre exista ---
estilo = "app/src/main/res/values/themes.xml"
os.makedirs(os.path.dirname(estilo), exist_ok=True)
with open(estilo, "w", encoding="utf-8") as f:
    f.write('''<?xml version="1.0" encoding="utf-8"?>
<resources>
    <style name="Theme.TeleTok" parent="@android:style/Theme.DeviceDefault.NoActionBar" />
</resources>
''')
print("Estilo Theme.TeleTok definido")
