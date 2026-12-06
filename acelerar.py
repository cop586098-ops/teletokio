"""Acelera el cifrado AES-IGE de Telegram.

Sin una libreria nativa, Telethon descifra con Python puro y las descargas van a unos pocos KB/s.
Aqui se reemplaza por una version que usa `cryptography` (AES nativo/OpenSSL) bloque a bloque.
"""
import os


def _crear_ige():
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    desde = int.from_bytes

    def decrypt_ige(cipher_text, key, iv):
        cipher_text = bytes(cipher_text)
        n = len(cipher_text) // 16
        dec = Cipher(algorithms.AES(bytes(key)), modes.ECB()).decryptor().update
        prev_c = desde(iv[:16], "big")
        prev_p = desde(iv[16:32], "big")
        salida = bytearray(n * 16)
        for i in range(n):
            ini = i * 16
            c = desde(cipher_text[ini:ini + 16], "big")
            p = desde(dec((c ^ prev_p).to_bytes(16, "big")), "big") ^ prev_c
            salida[ini:ini + 16] = p.to_bytes(16, "big")
            prev_c, prev_p = c, p
        return bytes(salida)

    def encrypt_ige(plain_text, key, iv):
        plain_text = bytes(plain_text)
        relleno = len(plain_text) % 16
        if relleno:
            plain_text += os.urandom(16 - relleno)
        n = len(plain_text) // 16
        enc = Cipher(algorithms.AES(bytes(key)), modes.ECB()).encryptor().update
        prev_c = desde(iv[:16], "big")
        prev_p = desde(iv[16:32], "big")
        salida = bytearray(n * 16)
        for i in range(n):
            ini = i * 16
            p = desde(plain_text[ini:ini + 16], "big")
            c = desde(enc((p ^ prev_c).to_bytes(16, "big")), "big") ^ prev_p
            salida[ini:ini + 16] = c.to_bytes(16, "big")
            prev_c, prev_p = c, p
        return bytes(salida)

    return encrypt_ige, decrypt_ige


def aplicar():
    """Devuelve un texto con lo que quedo activo (se muestra en el diagnostico)."""
    try:
        import telethon.crypto.aes as aes

        enc, dec = _crear_ige()
        aes.AES.encrypt_ige = staticmethod(enc)
        aes.AES.decrypt_ige = staticmethod(dec)
        return "AES-IGE con cryptography"
    except Exception as e:  # sin cryptography se usa el modo lento de Telethon
        return "AES-IGE lento (pyaes): %s" % e
