#!/usr/bin/env bash
# ┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
# ┃  vram-guard.sh — log de VRAM + red de seguridad antes de un cuelgue     ┃
# ┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛
#
# POR QUÉ EXISTE: dos cuelgues de la PC al lanzar WoW Forever, con firmas
# DISTINTAS en el kernel:
#   1º (17/11 12:52) 15x "Flip event timeout on head 0" + nv_flip == NULL
#      → se apagó render.direct_scanout (ver config/variables.lua).
#   2º (17/11 13:20) 5x "Failed to allocate NVKMS video memory for GEM object,
#      trying to fall back to sysmem" + NVRM: intermapRegisterDmaMapping failed
#      + asserts en gpu_vaspace.c → pinta a VRAM agotada (8 GB, calidad 9 a
#      2560x1440). Después: Steam "BMainLoop stalled > 15 seconds" y reset.
#
# Este guard hace DOS cosas:
#   1. MIDE: log continuo (cada 2 s) de VRAM/temperatura/potencia. Si vuelve a
#      colgarse, el log dice si la VRAM estaba llena (⇒ bajar calidad / cerrar
#      apps) o si el cuelgue vino con VRAM de sobra (⇒ bug del driver, no
#      presión de memoria) — es el dato que hoy nos falta.
#   2. PROTEGE: si la VRAM libre se queda debajo de LIMITE_MIB durante
#      MUESTRAS seguidas y hay juego corriendo, le manda SIGTERM al juego.
#      Matar el juego es infinitamente más barato que resetear la PC.
#
# Uso:
#   vram-guard.sh                 → corre en background (autostart)
#   vram-guard.sh --detener       → mata la instancia que esté corriendo
#   vram-guard.sh --log           → muestra el log
#
# Autostart: config/autostart.lua
# Log:       ~/.local/state/vram-guard.log (rota a .1 al pasar 8 MB)
#
# Ajustes por variables de entorno:
#   VRAM_GUARD_LIMITE_MIB   (default 512)   VRAM libre mínima tolerada
#   VRAM_GUARD_MUESTRAS     (default 3)     muestras seguidas bajo el límite
#   VRAM_GUARD_INTERVALO    (default 2)     segundos entre muestras

set -u

ESTADO="${XDG_STATE_HOME:-$HOME/.local/state}"
LOG="$ESTADO/vram-guard.log"
LIMITE_MIB="${VRAM_GUARD_LIMITE_MIB:-512}"
MUESTRAS="${VRAM_GUARD_MUESTRAS:-3}"
INTERVALO="${VRAM_GUARD_INTERVALO:-2}"
MAX_BYTES=$((8 * 1024 * 1024))
SMI=$(command -v nvidia-smi || echo /usr/bin/nvidia-smi)
PIDFILE="$ESTADO/vram-guard.pid"

vivo() { [[ -n "${1:-}" ]] && kill -0 "$1" 2>/dev/null; }

case "${1:-}" in
--detener)
    # Se usa PID file, NO `pkill -f`: el patrón también matchea a cualquier shell
    # cuyo argv mencione el nombre del script (se llevaba puesto al invocador).
    pid=$(cat "$PIDFILE" 2>/dev/null || true)
    if vivo "$pid"; then
        kill "$pid" 2>/dev/null && echo "vram-guard detenido (pid $pid)"
    else
        echo "no estaba corriendo"
    fi
    rm -f "$PIDFILE"
    exit 0
    ;;
--log)
    tail -n "${2:-40}" "$LOG" 2>/dev/null || echo "todavía no hay log"
    exit 0
    ;;
esac

mkdir -p "$ESTADO"

# Una sola instancia: dos guards peleándose por el mismo log no aportan nada.
if vivo "$(cat "$PIDFILE" 2>/dev/null || true)"; then
    echo "ya hay una instancia corriendo (pid $(cat "$PIDFILE"))" >&2
    exit 0
fi
echo $$ >"$PIDFILE"
trap 'rm -f "$PIDFILE"' EXIT

rota() {
    local tam
    tam=$(stat -c %s "$LOG" 2>/dev/null || echo 0)
    if ((tam > MAX_BYTES)); then mv -f "$LOG" "$LOG.1"; fi
}

# PID del cliente. `-x` compara el nombre EXACTO del proceso (comm), que Wine
# toma del .exe. NO se usa `pgrep -f`: el patrón de path también matchea shells,
# editores o al propio invocador que tenga "Wow.exe" en su línea de comandos
# (bug real detectado en la prueba: se llevó puesto al shell que lanzó la prueba).
PROCESO="${VRAM_GUARD_PROCESO:-Wow.exe}"
buscar_juego() {
    local pid
    pid=$(pgrep -x "$PROCESO" 2>/dev/null | head -1)
    # Nunca matar init ni a nosotros mismos, pase lo que pase con el nombre.
    [[ -n "$pid" && "$pid" != "1" && "$pid" != "$$" && "$pid" != "$PPID" ]] || pid=""
    printf '%s' "$pid"
}

echo "=== vram-guard arrancado $(date '+%F %T') · límite=${LIMITE_MIB}MiB · muestras=${MUESTRAS} · cada ${INTERVALO}s ===" >>"$LOG"
bajo=0
juego_prev=""

while :; do
    rota
    # usado, libre, temp, potencia (nounits recorta el " MiB"/" W")
    if ! read -r usado libre temp pot < <("$SMI" --query-gpu=memory.used,memory.free,temperature.gpu,power.draw \
        --format=csv,noheader,nounits 2>/dev/null | tr -d ','); then
        sleep "$INTERVALO"
        continue
    fi

    juego=$(buscar_juego)
    if [[ -n "$juego" ]]; then
        marca="juego=$juego"
        # Aviso en el log cuando arranca o cambia el proceso: hace legible la rampa.
        [[ "$juego" == "$juego_prev" ]] || echo "--- juego detectado: pid $juego ($(date '+%T')) VRAM libre=${libre}MiB ---" >>"$LOG"
        juego_prev="$juego"
    else
        marca="juego=no"
        [[ -z "$juego_prev" ]] || echo "--- juego terminado ($(date '+%T')) VRAM libre=${libre}MiB ---" >>"$LOG"
        juego_prev=""
    fi

    printf '%s usado=%s libre=%s temp=%sC pot=%sW %s\n' \
        "$(date '+%F %T')" "$usado" "$libre" "$temp" "$pot" "$marca" >>"$LOG"

    # Red de seguridad: SOLO con juego corriendo, para no matar apps de trabajo.
    if [[ -n "$juego" && "$libre" -lt "$LIMITE_MIB" ]]; then
        bajo=$((bajo + 1))
        if ((bajo >= MUESTRAS)); then
            echo "!!! ACCION $(date '+%F %T') VRAM libre=${libre}MiB < ${LIMITE_MIB}MiB por ${bajo} muestras → SIGTERM a pid $juego" >>"$LOG"
            kill -TERM "$juego" 2>/dev/null
            sleep 8
            kill -KILL "$juego" 2>/dev/null
            echo "!!! juego terminado por el guard ($(date '+%T'))" >>"$LOG"
            bajo=0
            juego_prev=""
        fi
    else
        bajo=0
    fi

    sleep "$INTERVALO"
done
