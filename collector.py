#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Colector de datos del PLC para el proyecto de clasificacion por peso.

Lee por S7 (snap7) a traves del puente virtualmakTCP / VmaktoPLCSim (127.0.0.1:102)
SIN tocar el proyecto de TIA Portal: solo lectura de memoria (M, I, Q, DB).

Escribe:
  - data/plc.db          (SQLite: historico de cajas y muestras)
  - docs/data/latest.json (lo que consume el dashboard de GitHub Pages)

Uso:
  python collector.py             # bucle continuo
  python collector.py --once      # una sola lectura (prueba)
"""
import argparse
import json
import os
import sqlite3
import struct
import sys
import time
import urllib.request
from datetime import datetime, timezone

import snap7
from snap7.type import Areas

BASE = os.path.dirname(os.path.abspath(__file__))
CFG_PATH = os.path.join(BASE, "signals.json")
DB_PATH = os.path.join(BASE, "data", "plc.db")
OUT_DIR = os.path.join(BASE, "docs", "data")
OUT_PATH = os.path.join(OUT_DIR, "latest.json")
HIST_PATH = os.path.join(OUT_DIR, "history.json")

AREA_MAP = {"MK": Areas.MK, "PE": Areas.PE, "PA": Areas.PA, "DB": Areas.DB}


def load_cfg():
    with open(CFG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def read_values(client, cfg):
    """Lee todas las senales y devuelve un dict name -> value."""
    sigs = cfg["signals"]
    # agrupar por (area, db, offset) para leer de una vez
    out = {}
    cache = {}
    for name, s in sigs.items():
        area = AREA_MAP[s["area"]]
        dbnum = s.get("db", 0)
        off = s["offset"]
        size = {"bool": 1, "bit": 1, "byte": 1, "int": 2, "dint": 4, "word": 2, "real": 4}[s["type"]]
        key = (s["area"], dbnum, off, size)
        if key not in cache:
            try:
                cache[key] = client.read_area(area, dbnum, off, size)
            except Exception:
                cache[key] = None
        raw = cache[key]
        if raw is None:
            out[name] = None
            continue
        t = s["type"]
        if t == "bit":
            out[name] = bool(raw[0] & (1 << s.get("bit", 0)))
        elif t in ("byte", "bool"):
            out[name] = raw[0]
        elif t == "int":
            out[name] = struct.unpack(">h", raw)[0]
        elif t == "word":
            out[name] = struct.unpack(">H", raw)[0]
        elif t == "dint":
            out[name] = struct.unpack(">i", raw)[0]
        elif t == "real":
            v = struct.unpack(">f", raw)[0]
            out[name] = None if (v != v or abs(v) > 1e6) else round(v, 3)
    return out


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.execute("""CREATE TABLE IF NOT EXISTS cajas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        peso_kg REAL,
        destino TEXT,
        paso TEXT
    )""")
    con.execute("""CREATE TABLE IF NOT EXISTS muestras (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        peso_kg REAL,
        peso_raw INTEGER,
        marcha INTEGER,
        modo_auto INTEGER,
        modo_manual INTEGER
    )""")
    con.execute("CREATE INDEX IF NOT EXISTS ix_cajas_ts ON cajas(ts)")
    con.commit()
    return con


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def fb_config():
    path = os.path.join(BASE, "firebase.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"databaseUrl": ""}


def fb_put(url, path, obj, timeout=4):
    req = urllib.request.Request(
        f"{url.rstrip('/')}/{path}.json",
        data=json.dumps(obj, ensure_ascii=False).encode("utf-8"),
        method="PUT",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status


def fb_push(url, path, obj, timeout=4):
    req = urllib.request.Request(
        f"{url.rstrip('/')}/{path}.json",
        data=json.dumps(obj, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status


def destino_actual(v):
    if v.get("destino_izq"):
        return "izquierda"
    if v.get("destino_frente"):
        return "centro"
    if v.get("destino_der"):
        return "derecha"
    return "desconocido"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="una sola lectura y salir")
    args = ap.parse_args()

    cfg = load_cfg()
    plc = cfg["plc"]
    poll = cfg.get("poll_ms", 300) / 1000.0

    os.makedirs(OUT_DIR, exist_ok=True)
    con = init_db()

    fb = fb_config()
    fburl = (fb.get("databaseUrl") or "").strip()
    with open(os.path.join(OUT_DIR, "config.json"), "w", encoding="utf-8") as f:
        json.dump({"firebaseUrl": fburl}, f)
    if fburl:
        print(f"Firebase: {fburl}")
    else:
        print("Firebase: sin configurar (solo local)")

    client = snap7.client.Client()
    client.connect(plc["ip"], plc["rack"], plc["slot"], plc.get("port", 102))
    if not client.get_connected():
        print("No se pudo conectar al PLC", file=sys.stderr)
        return 1
    print(f"Conectado a {plc['ip']}:{plc.get('port',102)} (rack {plc['rack']}, slot {plc['slot']})")

    ultimas = []
    prev_pesaje = False
    peso_previo = 0.0
    contadores = {"izquierda": 0, "centro": 0, "derecha": 0}
    t_muestra = 0.0

    fallos = 0
    try:
        while True:
            # reconectar si se cayo la conexion con el PLC
            try:
                vivo = client.get_connected()
            except Exception:
                vivo = False
            if not vivo:
                try:
                    client.disconnect()
                except Exception:
                    pass
                try:
                    client.connect(plc["ip"], plc["rack"], plc["slot"], plc.get("port", 102))
                    print("reconectado al PLC", now_iso())
                    fallos = 0
                except Exception:
                    time.sleep(2)
                    continue

            try:
                v = read_values(client, cfg)
            except Exception as e:
                fallos += 1
                print("error de lectura:", str(e)[:60])
                try:
                    client.disconnect()
                except Exception:
                    pass
                time.sleep(1)
                continue

            # si TODO viene vacio, la conexion esta muerta: reconectar y no publicar
            if v.get("peso_kg") is None and v.get("marcha") is None:
                fallos += 1
                if fallos >= 3:
                    print("conexion sin datos, reconectando...")
                    try:
                        client.disconnect()
                    except Exception:
                        pass
                    fallos = 0
                time.sleep(0.5)
                continue
            fallos = 0

            ts = now_iso()
            peso = v.get("peso_kg") or 0.0

            # contadores reales del PLC (MW110/112/114); si fallan, se usan los internos
            ci, cf, cd = v.get("cont_izq"), v.get("cont_frente"), v.get("cont_der")
            usa_plc = ci is not None and cf is not None and cd is not None
            if usa_plc:
                contadores = {"izquierda": ci, "centro": cf, "derecha": cd}

            # evento: fin del paso de pesaje (flanco de bajada de estado_pesaje)
            pesaje = bool(v.get("estado_pesaje"))
            if prev_pesaje and not pesaje:
                d = destino_actual(v)
                caja = {"ts": ts, "peso": peso_previo, "destino": d}
                ultimas.append(caja)
                ultimas = ultimas[-50:]
                if (not usa_plc) and d in contadores:
                    contadores[d] += 1
                con.execute(
                    "INSERT INTO cajas (ts, peso_kg, destino, paso) VALUES (?,?,?,?)",
                    (ts, peso_previo, d, "fin_pesaje"),
                )
                con.commit()
                if fburl:
                    try:
                        fb_push(fburl, "cajas", caja)
                    except Exception as e:
                        print("firebase caja:", str(e)[:80])
            if pesaje:
                peso_previo = peso
            prev_pesaje = pesaje

            # muestra periodica (1 s)
            if time.time() - t_muestra >= 1.0:
                t_muestra = time.time()
                con.execute(
                    "INSERT INTO muestras (ts, peso_kg, peso_raw, marcha, modo_auto, modo_manual) VALUES (?,?,?,?,?,?)",
                    (ts, peso, v.get("peso_raw"), int(bool(v.get("marcha"))),
                     int(bool(v.get("modo_auto"))), int(bool(v.get("modo_manual")))),
                )
                con.commit()

            total = sum(contadores.values())
            snapshot = {
                "ts": ts,
                "peso_kg": peso,
                "peso_raw": v.get("peso_raw"),
                "ultima_caja": ultimas[-1]["peso"] if ultimas else None,
                "estado": {
                    "marcha": bool(v.get("marcha")),
                    "auto": bool(v.get("modo_auto")),
                    "manual": bool(v.get("modo_manual")),
                    "emergencia": bool(v.get("emergencia")),
                    "paso": "S3 pesaje" if pesaje else ("S1 espera" if v.get("estado_espera") else "-"),
                },
                "destino": destino_actual(v),
                "contadores": contadores,
                "total": total,
                "ultimas": ultimas[-20:],
                "salidas": {
                    "banda_bascula": bool(v.get("banda_bascula")),
                    "enviar_izq": bool(v.get("enviar_izq")),
                    "banda_izq": bool(v.get("banda_izq")),
                    "enviar_frente": bool(v.get("enviar_frente")),
                },
                "sensores": {
                    "sale_bascula": bool(v.get("sale_bascula")),
                },
            }
            with open(OUT_PATH, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, ensure_ascii=False, indent=1)
            if fburl:
                try:
                    fb_put(fburl, "latest", snapshot)
                except Exception as e:
                    print("firebase latest:", str(e)[:80])
            with open(HIST_PATH, "w", encoding="utf-8") as f:
                json.dump({"cajas": ultimas[-50:]}, f, ensure_ascii=False, indent=1)

            if args.once:
                print(json.dumps(snapshot, ensure_ascii=False, indent=1))
                break
            time.sleep(poll)
    finally:
        try:
            client.disconnect()
        except Exception:
            pass
        con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
