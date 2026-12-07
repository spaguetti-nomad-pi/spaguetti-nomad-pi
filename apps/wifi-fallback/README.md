# WiFi fallback

If the Pi has no internet, it raises a WPA2 AP and a captive portal so you can pick a venue network. It is an app: `apps/wifi-fallback`. First Pi: [FLASH.md](../../docs/FLASH.md) then `setup.sh` at the repo root (`wifi-fallback` is enabled by default).

| | |
| --- | --- |
| SSID | `{hostname}-setup` |
| Password | `raspi-setup` |
| Portal | `http://10.42.0.1` |

1. Ethernet and saved WiFi come first.
2. No link for ~45s (or ~120s after boot if a saved client network exists): saved networks **in range** are tried, then the AP comes up.
3. Join from your phone. If the portal does not open, go to `http://10.42.0.1`.
4. Submit SSID + password. The AP goes down; that network is saved in NetworkManager (`autoconnect`).

Ethernet with a working link: the AP does **not** start (SSH still works).

Two rules keep it out of the way:

- **A WiFi link that is up is never touched**, even without internet. That is an outage past the router (or a network that blocks ping), and NetworkManager owns the link. No AP, no reconnects; SSH on the LAN keeps working.
- **The AP is not a one-way door.** Every `AP_RETRY` seconds (180) it looks for a saved network and goes back to it. A power cut, or a router that boots slower than the Pi, fixes itself. It waits while someone is using the portal.

Some radios cannot scan while they are an AP. Then a look means dropping the AP for a few seconds, and looks are spaced out, up to 30 minutes apart. `AP_RETRY=0` turns the looking off.

The log prints the mode only when it changes, and says why the AP started:

```
starting AP raspberrypi-setup: offline for 47s, no saved WiFi to join
```

```bash
apps status
sudo apps logs wifi-fallback
# journalctl -u wifi-fallback -f
```

Live config is `/etc/wifi-fallback/wifi-fallback.env` (not overwritten on `apps up`). Optional gitignored copy: `wifi-fallback.env` next to this README.

## Test

The decisions are covered by automated tests that play these situations, and worse ones, against a simulated NetworkManager: [tests/README.md](../../tests/README.md). What only a real radio can show is checked by hand:

1. With Ethernet: the AP must not appear.
2. Unplug Ethernet and forget/disable known WiFi: after the grace, `{hostname}-setup` appears.
3. Submit a network in the portal and SSH on the LAN again.
4. Router off for five minutes, Pi on: the AP appears, and the Pi returns to the saved WiFi by itself once the router is back.
5. Router on, no internet (unplug its WAN cable): the Pi keeps its WiFi, no AP, SSH on the LAN keeps working.

## Uninstall

```bash
sudo apps disable wifi-fallback
sudo ./apps/wifi-fallback/uninstall.sh
```

Client WiFi profiles added from the portal stay in NetworkManager.
