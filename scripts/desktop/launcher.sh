#!/usr/bin/env bash
# Starts, restarts and stops the stack from the desktop icon.
#   launcher.sh            dialog with the state and the actions that fit it
#   launcher.sh open       open the dashboard; starts the stack first if it is down
#   launcher.sh start|restart|stop
#   launcher.sh save       save the data for the other computer now
#   launcher.sh takeover   start here although another computer is active, see scripts/sync.py
# The work is done by run.sh, in a terminal: it asks for the sudo password where
# Docker needs one, and updating the images can take minutes.
set -uo pipefail

SELF="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
ROOT="$(cd "$(dirname "$SELF")/../.." && pwd)"
ICON="$ROOT/scripts/desktop/icon.png"
PORT="${GUI_PORT:-8050}"  # published by the proxy service in docker-compose.yml
URL="https://localhost:$PORT"

# Asks the port, not Docker, which would need the password just for the dialog
running() { (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; }

open_browser() { setsid -f xdg-open "$URL" >/dev/null 2>&1 9>&-; }

in_terminal() {
    if command -v gnome-terminal >/dev/null; then
        exec gnome-terminal --title="TradeMeUp: $1" -- "$SELF" --run "$1"
    fi
    exec x-terminal-emulator -e "$SELF" --run "$1"
}

# Inside the terminal. "open" is a start that ends in the browser.
run_action() {
    local action="$1" code=0 sudo=()
    case "$action" in open|start|restart|stop|save|takeover) ;; *) echo "unknown action: $action" >&2; exit 2 ;; esac

    exec 9<"$SELF"
    if ! flock -n 9; then
        echo "Another start, restart or stop is still running."
        read -rp "Press Enter to close. "
        exit 1
    fi

    # sudo and not pkexec: run.sh builds the images for the user in SUDO_UID
    [ -w /var/run/docker.sock ] || sudo=(sudo)
    local command=("${action/open/start}")
    case "$action" in
        takeover) command=(sync takeover) ;;
        save)     command=(sync push) ;;
    esac
    "${sudo[@]}" "$ROOT/run.sh" "${command[@]}" || code=$?
    exec 9<&-

    if [ "$code" -ne 0 ]; then
        printf '\n%s failed (exit code %s).\n' "$action" "$code"
    elif [ "$action" = open ]; then
        open_browser
    fi
    read -rp "Press Enter to close. "
    exit "$code"
}

choose() {
    local state rows shared=""
    if [ -f "$ROOT/data/sync/config.json" ]; then
        shared="$(timeout 8 python3 "$ROOT/scripts/sync.py" status --short 2>/dev/null)" \
            || shared="The sync repository cannot be reached"
    fi
    if running; then
        state="● Running – $URL"
        rows=(open "Open the dashboard" restart "Restart (after updates)" stop "Stop")
        [ -z "$shared" ] || rows+=(save "Save now for the other computer")
    else
        state="○ Not running"
        rows=(open "Start and open the dashboard" start "Start in the background only")
        case "$shared" in
            ""|"Active: none"*|*"(this computer)"*) ;;
            "Active: "*)
                shared+=$'\nStop TradeMeUp there first, then open this window again.'
                rows=(takeover "Take over, if it cannot be stopped there")
                ;;
        esac
    fi
    zenity --list --title="TradeMeUp" --window-icon="$ICON" --text="<b>$state</b>${shared:+\n$shared}" \
        --width=420 --height=320 --column=id --column=Action \
        --hide-column=1 --print-column=1 --hide-header "${rows[@]}" 2>/dev/null
}

action="${1:-}"
[ "$action" = --run ] && run_action "${2:-}"
[ -n "$action" ] || action="$(choose)" || exit 0

case "$action" in
    open)               if running; then open_browser; else in_terminal open; fi ;;
    start|restart|stop|save|takeover) in_terminal "$action" ;;
    "")                 ;;  # dialog closed without a choice
    *)                  sed -n '2,9p' "$SELF" | sed 's/^# \{0,1\}//' >&2; exit 2 ;;
esac
