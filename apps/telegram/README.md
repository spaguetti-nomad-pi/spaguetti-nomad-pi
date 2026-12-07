# Telegram bot

The Pi has no UI. You talk to it in Telegram. It **polls** Telegram (outbound HTTPS), so it works on any Wi-Fi — no public IP, no webhook, no tunnel.

Commands are shell scripts in `scripts/<category>/<name>.sh`. Drop a new file there: `/name` appears after reinstall. The first `# comment` in the script is the help line. Names must be unique across categories.

```
you --message--> Telegram --getUpdates-- Pi
Pi  --sendMessage--> Telegram --you
```

Same scripts work over SSH: `./scripts/health/status.sh`.

## Setup (once)

1. In Telegram, talk to [@BotFather](https://t.me/BotFather) → `/newbot` → copy the token.
2. Open your new bot and send `/start`.
3. On the Pi:

```bash
cp apps/telegram/telegram.env.example apps/telegram/telegram.env
```

Put the token in `TELEGRAM_BOT_TOKEN`, then:

```bash
sudo apps enable telegram
sudo apps up telegram
journalctl -u telegram -f
```

Send `/start` again. The log prints `set TELEGRAM_CHAT_ID=<id> then restart`. Put that id in `/etc/telegram/telegram.env` and `sudo systemctl restart telegram`.

Only that chat is answered. User text is never passed to the shell. Both are held by tests: [tests/README.md](../../tests/README.md).

## Commands

`/start` and `/help` list whatever is on disk, grouped by category.

**health**

| | |
| --- | --- |
| `/status` | hostname, load, memory, disks, wifi, net, clock, power, temp |
| `/net` | IPv4 addresses and default route |
| `/updates` | pending apt upgrades (cache only, does not install) |
| `/services` | enabled apps (`apps status`), then other services installed on the Pi |

**security**

| | |
| --- | --- |
| `/ports` | listening TCP/UDP ports |
| `/logins` | sessions, recent logins, failed SSH (7d) |

Read-only. No reboot, upgrade, or kill from Telegram.

### `/status`

```
raspberrypi
up 18m  load 0.01 0.02 0.04
mem 322/8062 MB
disk 4.3G used of 235G (2%)
usb sda 465.8G Generic USB HDD  LUKS locked
sd mmcblk0 119.1G  unmounted
wifi HomeWiFi 90
net ok  clock synced
power ok  temp 41.4 C
```

| Line | Meaning |
| --- | --- |
| `raspberrypi` | Short hostname. A git short hash may follow (`raspberrypi  ae5cddc`) when the clone is readable. |
| `up 18m` | Time since boot: `18m`, `2h 10m`, or `3d 4h`. |
| `load 0.01 0.02 0.04` | CPU load average over 1 / 5 / 15 minutes. The Pi has 4 cores: `1.0` ≈ one core busy, `4.0` ≈ all four, `>4` = queued work. Near zero is idle. |
| `mem 322/8062 MB` | RAM used / total. |
| `disk … (2%)` | Root filesystem on the NVMe. |
| `usb sda … LUKS locked` | USB disk: name, size, model, and state (`LUKS locked`, `LUKS /backup 10G/466G 3%`, or `unmounted`). |
| `sd mmcblk0 … unmounted` | SD card, same state rules. Missing line = not plugged in. |
| `wifi … 90` | Client Wi‑Fi: SSID and signal 0–100. Setup AP instead: `ap raspberrypi-setup`. No association: `wifi down`. |
| `net ok` | Ping to `1.1.1.1` (same check as wifi-fallback). `net down` = no upstream. |
| `clock synced` | systemd NTP. `clock stale` = time may be wrong (no RTC until NTP lands). |
| `power ok` | `vcgencmd get_throttled`. Current trouble: `under-voltage`, `throttled`, `capped`, `temp-limit`. `had under-voltage` / `had throttle` = it already happened this boot. |
| `temp 41.4 C` | SoC temperature. |

## Uninstall

```bash
sudo apps disable telegram
sudo ./apps/telegram/uninstall.sh
```
