#!/usr/bin/env bash
# hostname, load, memory, disk, USB, SD, SoC temp
set -u
host=$(hostname -s 2>/dev/null || hostname)
load=$(awk '{print $1, $2, $3}' /proc/loadavg)
mins=$(awk '{printf "%d", $1/60}' /proc/uptime)
mem=$(free -m | awk '/^Mem:/{printf "%s/%s MB", $3, $2}')
disk=$(df -h / | awk 'NR==2{printf "%s used of %s (%s)", $3, $2, $5}')
echo "$host"
echo "up ${mins} min  load $load"
echo "mem $mem"
echo "disk $disk"

disk_state() {
  local locked=0 mp=
  local rec type fstype mount
  while IFS= read -r rec; do
    eval "$rec"
    type=$TYPE fstype=${FSTYPE:-} mount=${MOUNTPOINT:-}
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

if [[ -r /sys/class/thermal/thermal_zone0/temp ]]; then
  awk '{printf "temp %.1f C\n", $1/1000}' /sys/class/thermal/thermal_zone0/temp
fi
