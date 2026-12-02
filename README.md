# Dashboard PLC · Grupo 1 (clasificación por peso)

App local que **lee el PLC sin tocar TIA Portal** y publica los datos en un dashboard
web (GitHub Pages) + base de datos SQLite.

## Cómo lee los datos (sin modificar el proyecto)

La cadena que ya tienes en el PC es:

```
Factory I/O  <->  virtualmakTCP / VmaktoPLCSim  <->  PLCSIM (CPU 1516-3)
                        (escucha en 127.0.0.1:102)
```

`VmaktoPLCSim` deja un **servidor S7 en 127.0.0.1:102**. La app se conecta ahí con
`snap7` y hace **solo lectura** de áreas de memoria (M, I, Q, DB). No se abre TIA,
no se descarga nada, no se cambia ni una línea del programa.

Comprobado en esta máquina: `MD100` (PesoKg), `IW30` (señal cruda), `MB10`
(Emergencia/Auto/Manual/Marcha), `M20.0/M20.1` (pasos S1/S3) y `M30.x` (destinos).

## Instalación

```powershell
pip install python-snap7
```

## Ejecutar

```powershell
cd plc_dashboard
python collector.py          # bucle continuo (300 ms)
python collector.py --once   # una lectura de prueba
```

Genera:

- `data/plc.db` → SQLite con `cajas` (una fila por caja) y `muestras` (1 por segundo)
- `docs/data/latest.json` → snapshot que consume el dashboard
- `docs/data/history.json` → últimas 50 cajas

## Publicar el dashboard en GitHub Pages

1. Crea el repo y sube esta carpeta (o solo `docs/`).
2. Settings → Pages → *Deploy from a branch* → rama `main`, carpeta **`/docs`**.
3. El colector escribe los JSON; un push periódico los publica:

```powershell
# push.ps1  (o una tarea programada cada minuto)
cd C:\ruta\al\repo
git add docs/data
git commit -m "datos $(Get-Date -Format s)" --allow-empty
git push
```

El dashboard refresca solo cada 5 s (`fetch('data/latest.json')`).

## Añadir más señales

En `signals.json`, cada señal es:

```json
"nombre": { "area": "MK|PE|PA|DB", "db": 3, "offset": 100, "type": "bit|byte|int|word|dint|real", "bit": 0 }
```

Faltan por mapear (direcciones en la tabla de tags de TIA):
contadores `ContIzq/Frente/Der`, alarmas `Alm_*` (DB6) y estados de los centros.
En cuanto tengas la dirección, se añade aquí y aparece en el dashboard.

## Notas

- Es **solo lectura**: no escribe en el PLC, no fuerza variables.
- Si el colector se reinicia, los contadores propios vuelven a 0; el histórico
  queda en `plc.db`, así que el dashboard puede leer totales desde la base.
