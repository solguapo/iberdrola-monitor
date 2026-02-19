#!/usr/bin/env python3
"""
Monitor de puntos de carga Iberdrola
Diseñado para correr en GitHub Actions cada 5 minutos

Lee configuración de config.json
Lee token y chat_id de variables de entorno (GitHub Secrets)
Guarda estado anterior en estado.json para detectar cambios
"""

import requests
import json
import os
from datetime import datetime

# ─────────────────────────────────────────
# CONFIGURACIÓN
# ─────────────────────────────────────────

TELEGRAM_TOKEN   = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

ARCHIVO_CONFIG = "config.json"
ARCHIVO_ESTADO = "estado.json"

ENDPOINT = "https://www.iberdrola.es/o/webclipb/iberdrola/puntosrecargacontroller/getDatosPuntoRecarga"

HEADERS = {
    "content-type":     "application/json",
    "accept":           "application/json, text/javascript, */*; q=0.01",
    "accept-language":  "es-ES,es;q=0.9",
    "referer":          "https://www.iberdrola.es/movilidad-electrica/recarga-fuera-casa",
    "origin":           "https://www.iberdrola.es",
    "user-agent":       "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "x-requested-with": "XMLHttpRequest",
}

# ─────────────────────────────────────────
# UTILIDADES
# ─────────────────────────────────────────

def hora():
    return datetime.now().strftime("%H:%M:%S")


def formatear_duracion(segundos):
    segundos = int(segundos)
    horas    = segundos // 3600
    minutos  = (segundos % 3600) // 60
    if horas > 0:
        return f"{horas}h {minutos}min"
    return f"{minutos}min"


# ─────────────────────────────────────────
# CONFIGURACIÓN Y ESTADO
# ─────────────────────────────────────────

def cargar_config():
    with open(ARCHIVO_CONFIG, "r", encoding="utf-8") as f:
        return json.load(f)


def cargar_estado():
    """Carga el estado anterior guardado en la ejecución anterior"""
    if not os.path.exists(ARCHIVO_ESTADO):
        return {}
    try:
        with open(ARCHIVO_ESTADO, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def guardar_estado(estado):
    """Guarda el estado actual para la próxima ejecución"""
    with open(ARCHIVO_ESTADO, "w", encoding="utf-8") as f:
        json.dump(estado, f, ensure_ascii=False, indent=2)


# ─────────────────────────────────────────
# API DE IBERDROLA
# ─────────────────────────────────────────

def consultar_estado(cupr_id):
    body = {"dto": {"cuprId": [cupr_id]}, "language": "es"}
    try:
        r = requests.post(ENDPOINT, headers=HEADERS, json=body, timeout=15)
        r.raise_for_status()
        return r.json()
    except requests.exceptions.RequestException as e:
        print(f"[{hora()}] ERROR consultando {cupr_id}: {e}")
        return None


def extraer_puertos(data):
    puertos = []
    try:
        for punto in data.get("entidad", []):
            nombre = punto.get("locationData", {}).get("cuprName", "Desconocido")
            for socket in punto.get("logicalSocket", []):
                estado = socket.get("status", {}) or {}
                puertos.append({
                    "nombre":    nombre,
                    "socket_id": str(socket.get("logicalSocketId")),
                    "estado":    estado.get("statusCode", "DESCONOCIDO"),
                })
    except Exception as e:
        print(f"[{hora()}] ERROR parseando respuesta: {e}")
    return puertos


# ─────────────────────────────────────────
# TELEGRAM
# ─────────────────────────────────────────

def enviar_telegram(mensaje):
    if not TELEGRAM_TOKEN:
        print(f"TELEGRAM no configurado: {mensaje}")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    try:
        r = requests.post(url, json={
            "chat_id":    TELEGRAM_CHAT_ID,
            "text":       mensaje,
            "parse_mode": "HTML"
        }, timeout=10)
        r.raise_for_status()
        print(f"[{hora()}] Telegram enviado: {mensaje[:50]}...")
    except Exception as e:
        print(f"[{hora()}] ERROR enviando Telegram: {e}")


# ─────────────────────────────────────────
# LÓGICA PRINCIPAL
# ─────────────────────────────────────────

def main():
    print(f"[{hora()}] Iniciando monitor Iberdrola...")

    config = cargar_config()
    puntos = config.get("puntos", [])
    estado_anterior = cargar_estado()
    estado_nuevo = {}

    ahora = datetime.now().isoformat()

    for punto in puntos:
        cupr_id  = punto["cupr_id"]
        nombre   = punto["nombre"]

        data = consultar_estado(cupr_id)
        if not data:
            print(f"[{hora()}] Sin datos para {nombre}, saltando...")
            continue

        puertos = extraer_puertos(data)

        for puerto in puertos:
            clave         = f"{cupr_id}_{puerto['socket_id']}"
            estado_actual = puerto["estado"]
            estado_previo = estado_anterior.get(clave, {})

            estado_previo_codigo  = estado_previo.get("estado")
            ocupado_desde         = estado_previo.get("ocupado_desde")

            print(f"[{hora()}] {nombre} | Puerto {puerto['socket_id']} → {estado_actual} (antes: {estado_previo_codigo})")

            # Guardar estado actual
            estado_nuevo[clave] = {
                "estado":        estado_actual,
                "nombre":        nombre,
                "socket_id":     puerto["socket_id"],
                "ocupado_desde": ocupado_desde,
                "actualizado":   ahora,
            }

            # Primera ejecución — solo registrar sin notificar
            if estado_previo_codigo is None:
                print(f"[{hora()}] Primera lectura, registrando estado inicial.")
                if estado_actual == "OCCUPIED":
                    estado_nuevo[clave]["ocupado_desde"] = ahora
                continue

            # Sin cambio — no hacer nada
            if estado_actual == estado_previo_codigo:
                continue

            # ── HAY CAMBIO ─────────────────────────────

            if estado_actual == "OCCUPIED":
                # Libre → Ocupado
                estado_nuevo[clave]["ocupado_desde"] = ahora
                enviar_telegram(
                    f"🔴 <b>Punto ocupado</b>\n"
                    f"📍 {nombre}\n"
                    f"🔌 Puerto {puerto['socket_id']}\n"
                    f"🕐 {hora()}"
                )

            elif estado_actual == "AVAILABLE":
                # Ocupado → Libre
                if ocupado_desde:
                    desde = datetime.fromisoformat(ocupado_desde)
                    duracion = formatear_duracion((datetime.now() - desde).total_seconds())
                    msg_duracion = f"⏱ Estuvo ocupado {duracion}"
                else:
                    msg_duracion = ""

                estado_nuevo[clave]["ocupado_desde"] = None
                enviar_telegram(
                    f"✅ <b>¡PUNTO LIBRE!</b>\n"
                    f"📍 {nombre}\n"
                    f"🔌 Puerto {puerto['socket_id']}\n"
                    f"{msg_duracion}\n"
                    f"🕐 {hora()}"
                )

            elif any(x in estado_actual for x in ["OOS", "MAINT"]):
                enviar_telegram(
                    f"⚠️ <b>Fuera de servicio</b>\n"
                    f"📍 {nombre}\n"
                    f"🔌 Puerto {puerto['socket_id']}\n"
                    f"🕐 {hora()}"
                )

    guardar_estado(estado_nuevo)
    print(f"[{hora()}] Estado guardado. Fin de ejecución.")


if __name__ == "__main__":
    main()
