#!/usr/bin/env bash
# enabled apps, then other services installed on this Pi
set -u

if command -v apps >/dev/null; then
  apps status
else
  for u in wifi-fallback telegram ssh; do
    if state=$(systemctl is-active "$u" 2>/dev/null); then
      echo "$u $state"
    else
      echo "$u ${state:-unknown}"
    fi
  done
fi

# Units that belong to enabled apps: already listed above.
app_units() {
  local dir name unit
  [[ -f /etc/apps/dir && -f /etc/apps/enabled ]] || return 0
  dir=$(cat /etc/apps/dir)
  while read -r name; do
    unit=$(sed -n 's/^UNIT=//p' "$dir/$name/app.conf" 2>/dev/null | head -n 1)
    [[ -n $unit ]] && echo "${unit%.service}.service"
  done < <(awk '/^[^#[:space:]]/ {print $1}' /etc/apps/enabled)
}

# "unit state path" for every loaded service of one systemd manager ("$@").
loaded() {
  "$@" show '*.service' --property=Id,ActiveState,FragmentPath 2>/dev/null | awk -F= '
    $1 == "Id" { id = $2 }
    $1 == "ActiveState" { st = $2 }
    $1 == "FragmentPath" { fp = $2 }
    /^$/ { if (id != "") print id, st, fp; id = st = fp = "" }
    END { if (id != "") print id, st, fp }'
}

# Keep what someone installed here: not shipped by the OS, not an app, and up or failed.
others() {
  local owner=$1 unit state path
  shift
  while read -r unit state path; do
    case $state in active | activating | failed) ;; *) continue ;; esac
    case $path in "" | /usr/lib/* | /lib/* | /run/*) continue ;; esac
    grep -qxF "$unit" <<<"$skip" && continue
    echo "  ${unit%.service} $state${owner:+ ($owner)}"
  done < <(loaded "$@") | sort
}

skip=$(app_units)
out=$(others "" systemctl)
# Services of other users (needs root; silently empty otherwise).
while read -r user; do
  [[ -n $user && $user != root ]] || continue
  more=$(others "$user" systemctl --user --machine="$user@.host")
  [[ -n $more ]] && out+=${out:+$'\n'}$more
done < <(loginctl list-users --no-legend 2>/dev/null | awk '{print $2}')

echo "other services:"
[[ -n $out ]] && printf '%s\n' "$out" || echo "  (none)"

failed=$(systemctl list-units --type=service --state=failed --no-legend --plain 2>/dev/null | awk '{print $1}')
while read -r unit; do
  [[ -n $unit ]] || continue
  grep -qF "  ${unit%.service} failed" <<<"$out" && continue
  [[ -n ${header:-} ]] || { echo "failed:"; header=1; }
  echo "  ${unit%.service}"
done <<<"$failed"
exit 0
