#!/usr/bin/env bash
# hostname, load, memory, disks, wifi, net, clock, power, temp
set -u
host=$(hostname -s 2>/dev/null || hostname)
load=$(awk '{print $1, $2, $3}' /proc/loadavg)
mem=$(free -m | awk '/^Mem:/{printf "%s/%s MB", $3, $2}')
disk=$(df -h / | awk 'NR==2{printf "%s used of %s (%s)", $3, $2, $5}')
up=$(awk '{
  s=int($1); d=int(s/86400); s%=86400
  h=int(s/3600); s%=3600; m=int(s/60)
  if (d) printf "%dd %dh", d, h
  else if (h) printf "%dh %dm", h, m
  else printf "%dm", m
}' /proc/uptime)
rev=
for d in /home/*/spaguetti-nomad-pi; do
  [[ -d $d/.git ]] || continue
  rev=$(git -C "$d" rev-parse --short HEAD 2>/dev/null) && break
done
echo "${host}${rev:+  $rev}"
echo "up $up  load $load"
echo "mem $mem"
echo "disk $disk"

disk_state() {
  local locked=0 mp=
  local rec type fstype mount
  while IFS= read -r rec; do
    eval "$rec"
    type=${TYPE:-} fstype=${FSTYPE:-} mount=${MOUNTPOINT:-}
    [[ $fstype == crypto_LUKS ]] && locked=1
    [[ -n $mount ]] && mp=$mount
  done < <(lsblk -n -P -o TYPE,FSTYPE,MOUNTPOINT "/dev/$1")
  if [[ -n $mp ]]; then
    df -h "$mp" | awk -v mp="$mp" -v luks="$locked" 'NR==2 {
      printf "%s%s %s/%s %s\n", (luks ? "LUKS " : ""), mp, $3, $2, $5
    }'
    return
  fi
  [[ $locked -eq 1 ]] && echo "LUKS locked" || echo "unmounted"
}

if command -v lsblk >/dev/null; then
  while IFS= read -r rec; do
    eval "$rec"
    case ${TRAN:-} in
      usb) echo "usb $NAME $SIZE ${MODEL:-disk}  $(disk_state "$NAME")" ;;
      mmc) echo "sd $NAME $SIZE  $(disk_state "$NAME")" ;;
    esac
  done < <(lsblk -dn -P -o NAME,SIZE,MODEL,TRAN)
fi

if command -v nmcli >/dev/null; then
  wifi_shown=
  while IFS=: read -r _dev type state conn; do
    [[ $type == wifi && $state == connected && -n $conn ]] || continue
    mode=$(nmcli -g 802-11-wireless.mode connection show "$conn" 2>/dev/null || true)
    ssid=$(nmcli -g 802-11-wireless.ssid connection show "$conn" 2>/dev/null || true)
    ssid=${ssid:-$conn}
    if [[ $mode == ap ]]; then
      echo "ap $ssid"
    else
      sig=$(nmcli -t -f IN-USE,SIGNAL device wifi 2>/dev/null | awk -F: '$1=="*"{print $2; exit}')
      echo "wifi $ssid${sig:+ $sig}"
    fi
    wifi_shown=1
    break
  done < <(nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device status 2>/dev/null)
  [[ -n $wifi_shown ]] || echo "wifi down"
fi

if ping -c 1 -W 1 1.1.1.1 >/dev/null 2>&1; then
  net=ok
else
  net=down
fi
clock=stale
[[ $(timedatectl show -p NTPSynchronized --value 2>/dev/null || true) == yes ]] && clock=synced
echo "net $net  clock $clock"

power=
if command -v vcgencmd >/dev/null; then
  raw=$(vcgencmd get_throttled 2>/dev/null || true)
  raw=${raw#throttled=}
  if [[ $raw == 0x* ]]; then
    bits=$((raw))
    if ((bits & 0x1)); then power="power under-voltage"
    elif ((bits & 0x4)); then power="power throttled"
    elif ((bits & 0x2)); then power="power capped"
    elif ((bits & 0x8)); then power="power temp-limit"
    elif ((bits & 0x10000)); then power="power had under-voltage"
    elif ((bits & 0x40000)); then power="power had throttle"
    else power="power ok"
    fi
  fi
fi
temp=
if [[ -r /sys/class/thermal/thermal_zone0/temp ]]; then
  temp=$(awk '{printf "temp %.1f C", $1/1000}' /sys/class/thermal/thermal_zone0/temp)
fi
[[ -n $power || -n $temp ]] && echo "${power}${power:+${temp:+  }}${temp}"
