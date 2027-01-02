#!/usr/bin/env bash
# Puts TradeMeUp on the desktop and in the start menu, with open, start, restart
# and stop in the context menu. Run again after moving the repository.
#   scripts/desktop/install.sh           create or update the icon
#   scripts/desktop/install.sh remove    remove it
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LAUNCHER="$ROOT/scripts/desktop/launcher.sh"
APP="$HOME/.local/share/applications/trademeup.desktop"
LINK="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")/trademeup.desktop"
NEMO="$HOME/.local/share/nemo/actions"

ACTIONS=(
    "open|Open the dashboard|web-browser"
    "start|Start in the background|media-playback-start"
    "restart|Restart|view-refresh"
    "stop|Stop|media-playback-stop"
)

rm -f "$NEMO"/trademeup-*.nemo_action
if [ "${1:-}" = remove ]; then
    rm -f "$APP" "$LINK"
    echo "removed"
    exit 0
fi

mkdir -p "$(dirname "$APP")" "$(dirname "$LINK")"
{
    cat <<DESKTOP
[Desktop Entry]
Type=Application
Name=TradeMeUp
Comment=Market predictions from financial news
Exec="$LAUNCHER"
Icon=$ROOT/scripts/desktop/icon.png
Terminal=false
Categories=Office;Finance;
StartupNotify=false
Actions=open;start;restart;stop;
DESKTOP
    for spec in "${ACTIONS[@]}"; do
        IFS='|' read -r action name _ <<<"$spec"
        printf '\n[Desktop Action %s]\nName=%s\nExec="%s" %s\n' "$action" "$name" "$LAUNCHER" "$action"
    done
} >"$APP"
chmod +x "$APP"
cp "$APP" "$LINK"
gio set "$LINK" metadata::trusted true 2>/dev/null || true  # Cinnamon: start without asking
update-desktop-database "$(dirname "$APP")" 2>/dev/null || true

# The Cinnamon desktop ignores the actions above; Nemo has its own, for this icon only
if command -v nemo >/dev/null; then
    mkdir -p "$NEMO"
    for spec in "${ACTIONS[@]}"; do
        IFS='|' read -r action name icon <<<"$spec"
        cat >"$NEMO/trademeup-$action.nemo_action" <<NEMO
[Nemo Action]
Name=TradeMeUp: $name
Comment=TradeMeUp: $name
Exec="$LAUNCHER" $action
Icon-Name=$icon
Selection=s
Extensions=desktop;
Files=$LINK;
NEMO
    done
fi

echo "desktop:    $LINK"
echo "start menu: $APP"
