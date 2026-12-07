"""A fake NetworkManager and a fake clock to drive `wifi_fallback.loop()` without a radio.

`simulate()` runs the real loop for a number of simulated seconds. Every command the service
would run (`nmcli`, `ping`, `ip`, `nft`...) is answered by `Sim`, and time only moves when the
service sleeps, so an hour of outage takes milliseconds.
"""

import contextlib
import logging
import subprocess
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from unittest import mock

import wifi_fallback as wf

AP = "raspberrypi-setup"
IFACE = "wlan0"
ADDRESS = "10.42.0.1"

Result = subprocess.CompletedProcess[str]
Event = Callable[["Sim"], None]


@dataclass
class Final:
    """What the Pi looks like when the simulation ends."""

    active: str | None  # the WiFi profile in use
    ap_active: bool
    mode: str
    online: bool


class Sim:
    def __init__(
        self,
        end: float,
        *,
        profiles: Mapping[str, str] | None = None,
        visible: Iterable[str] = (),
        active: str | None = None,
        internet: bool = True,
        scan_in_ap: bool = True,
        unjoinable: Iterable[str] = (),
    ) -> None:
        self.state = wf.State()
        self.clock = 1000.0
        self.t0 = self.clock
        self.end = self.t0 + end
        # Saved profiles, name -> SSID, in the order nmcli would list them.
        self.profiles: dict[str, str] = dict(profiles or {})
        self.visible: set[str] = set(visible)
        self.active = active
        self.internet = internet
        self.ethernet = False
        self.ap_exists = False
        self.ap_active = False
        self.ap_broken = False  # the radio refuses to become an AP
        # Some radios cannot scan while they are an AP.
        self.scan_in_ap = scan_in_ap
        # Visible, but joining fails (the password changed).
        self.unjoinable: set[str] = set(unjoinable)
        self.events: list[tuple[float, Event]] = []
        self.free_since: float | None = None if active else self.clock
        # What the service did, with the second it happened.
        self.ups: list[tuple[float, str]] = []  # `connection up` of a client profile
        self.drops: list[tuple[float, str]] = []  # a client link that was up and got torn down
        self.ap_ups: list[float] = []
        self.ap_downs: list[float] = []
        self.auto_joins: list[tuple[float, str]] = []  # NetworkManager reconnecting on its own
        self.log: list[tuple[float, str]] = []
        self.final: Final | None = None
        self.calls_this_tick = 0

    # ---- time ----
    def rel(self) -> float:
        return self.clock - self.t0

    def at(self, second: float, event: Event) -> None:
        self.events.append((self.t0 + second, event))
        self.events.sort(key=lambda item: item[0])

    def advance(self, seconds: float) -> None:
        remaining = max(float(seconds), 0.0)
        while remaining > 1e-9:
            step = min(1.0, remaining)
            remaining -= step
            self.clock += step
            self.calls_this_tick = 0
            while self.events and self.events[0][0] <= self.clock:
                _, event = self.events.pop(0)
                event(self)
            self._autoconnect()
            if self.clock >= self.end and self.final is None:
                self.final = self.snapshot()
                self.state.stop.set()

    def time(self) -> float:
        return self.clock

    def sleep(self, seconds: float) -> None:
        self.advance(seconds)

    def _autoconnect(self) -> None:
        """NetworkManager joins a saved network by itself when the radio has been free for 5s."""
        if self.active or self.ap_active:
            self.free_since = None
            return
        if self.free_since is None:
            self.free_since = self.clock
        if self.clock - self.free_since < 5:
            return
        for name, ssid in self.profiles.items():
            if ssid in self.visible and name not in self.unjoinable:
                self.active = name
                self.auto_joins.append((self.rel(), name))
                return

    def snapshot(self) -> Final:
        return Final(
            active=self.active,
            ap_active=self.ap_active,
            mode=self.state.mode,
            online=bool(self.active and self.internet) or self.ethernet,
        )

    # ---- fake commands ----
    def _count_call(self) -> None:
        self.calls_this_tick += 1
        if self.calls_this_tick > 5000:
            raise RuntimeError(f"busy loop: 5000 commands without the clock moving (t={self.rel():.0f})")

    def nmcli(self, *args: str, timeout: int = 30) -> Result:
        self._count_call()
        a = list(args)

        def ok(out: str = "") -> Result:
            return subprocess.CompletedProcess(a, 0, out, "")

        def fail(err: str) -> Result:
            return subprocess.CompletedProcess(a, 4, "", err)

        if a == ["general", "status"]:
            return ok("connected")
        if a == ["-g", "NAME", "connection", "show"]:
            names = list(self.profiles) + ([AP] if self.ap_exists else [])
            return ok("\n".join(names) + "\n")
        if a == ["-t", "-f", "NAME,TYPE,DEVICE", "connection", "show", "--active"]:
            rows = []
            if self.active:
                rows.append(f"{self.active}:802-11-wireless:{IFACE}")
            if self.ap_active:
                rows.append(f"{AP}:802-11-wireless:{IFACE}")
            return ok("\n".join(rows) + "\n")
        if a == ["-t", "-f", "DEVICE,TYPE,STATE", "device", "status"]:
            wifi = "connected" if (self.active or self.ap_active) else "disconnected"
            cable = "connected" if self.ethernet else "unavailable"
            return ok(f"{IFACE}:wifi:{wifi}\neth0:ethernet:{cable}\n")
        if a == ["-t", "-f", "NAME,TYPE,AUTOCONNECT", "connection", "show"]:
            # NetworkManager lists the active profile first.
            names = sorted(self.profiles, key=lambda name: name != self.active)
            rows = [f"{name}:802-11-wireless:yes" for name in names]
            if self.ap_exists:
                rows.append(f"{AP}:802-11-wireless:no")
            return ok("\n".join(rows) + "\n")
        if a[:4] == ["-e", "no", "-g", "802-11-wireless.ssid,802-11-wireless.hidden"]:
            if a[-1] in self.profiles:
                return ok(f"{self.profiles[a[-1]]}\nno\n")
            return fail("no such connection")
        if "wifi" in a and "list" in a:
            if "--rescan" in a:
                if self.ap_active and not self.scan_in_ap:
                    return fail("Error: Scanning not allowed while in AP mode")
                self.advance(4)
            if self.ap_active and not self.scan_in_ap:
                return ok("")
            return ok("\n".join(f"{ssid}:70:WPA2" for ssid in sorted(self.visible)) + "\n")
        if a[:2] == ["connection", "add"]:
            name, ssid = a[a.index("con-name") + 1], a[a.index("ssid") + 1]
            if len(ssid.encode()) > 32:
                return fail("Error: invalid SSID")
            if name == AP:
                self.ap_exists = True
            else:
                self.profiles[name] = ssid
            return ok()
        if a[:2] == ["connection", "modify"]:
            return ok()
        if a[:2] == ["connection", "delete"]:
            self.profiles.pop(a[2], None)
            return ok()
        if a[:2] == ["connection", "down"]:
            if a[2] == AP and self.ap_active:
                self.ap_active = False
                if self.final is None:  # the teardown when the service exits does not count
                    self.ap_downs.append(self.rel())
            return ok()
        if "connection" in a and "up" in a:
            return self._connection_up(a[a.index("up") + 1], ok, fail)
        raise AssertionError(f"unexpected nmcli call: {a}")

    def _connection_up(self, name: str, ok: Callable[[], Result], fail: Callable[[str], Result]) -> Result:
        if name == AP and self.ap_broken:
            return fail("Error: Connection activation failed")
        if self.active:
            self.drops.append((self.rel(), self.active))
        self.active = None
        if name == AP:
            self.ap_active = True
            self.ap_ups.append(self.rel())
            return ok()
        self.ups.append((self.rel(), name))
        if self.ap_active:
            self.ap_active = False
            self.ap_downs.append(self.rel())
        if self.profiles.get(name) in self.visible and name not in self.unjoinable:
            self.advance(6)
            self.active = name
            return ok()
        self.advance(25)
        return fail("Error: Connection activation failed")

    def run(self, args: list[str], timeout: int = 30) -> Result:
        self._count_call()
        if args[0] == "ping":
            good = bool(self.active and self.internet) or self.ethernet
            if not good:
                self.advance(2)
            return subprocess.CompletedProcess(args, 0 if good else 1, "", "")
        if args[:2] == ["ip", "-4"]:
            return subprocess.CompletedProcess(args, 0, f"inet {ADDRESS}/24" if self.ap_active else "", "")
        if args[0] in {"rfkill", "nft", "sysctl"}:
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(f"unexpected command: {args}")


class FakePortal:
    """Stands in for the HTTP server, which needs port 80 on the AP address."""

    def __init__(self) -> None:
        self.httpd: object | None = None

    def start(self) -> None:
        self.httpd = object()

    def stop(self) -> None:
        self.httpd = None


class _Capture(logging.Handler):
    def __init__(self, sim: Sim) -> None:
        super().__init__()
        self.sim = sim

    def emit(self, record: logging.LogRecord) -> None:
        self.sim.log.append((self.sim.rel(), record.getMessage()))


def simulate(
    end: float,
    setup: Event | None = None,
    *,
    profiles: Mapping[str, str] | None = None,
    visible: Iterable[str] = (),
    active: str | None = None,
    internet: bool = True,
    scan_in_ap: bool = True,
    unjoinable: Iterable[str] = (),
) -> Sim:
    """Run the service loop for `end` simulated seconds and return what happened."""
    sim = Sim(
        end,
        profiles=profiles,
        visible=visible,
        active=active,
        internet=internet,
        scan_in_ap=scan_in_ap,
        unjoinable=unjoinable,
    )
    if setup:
        setup(sim)
    fake_time = mock.Mock(time=sim.time, sleep=sim.sleep)
    handler = _Capture(sim)
    with contextlib.ExitStack() as stack:
        stack.enter_context(
            mock.patch.multiple(
                wf,
                STATE=sim.state,
                run=sim.run,
                nmcli=sim.nmcli,
                time=fake_time,
                idle=sim.advance,
                Portal=FakePortal,
            )
        )
        stack.enter_context(
            mock.patch.multiple(
                wf.Config,
                ssid=AP,
                connection=AP,
                iface=IFACE,
                address=ADDRESS,
                prefix="24",
                check_interval=15,
                offline_grace=45,
                boot_grace=120,
                connect_timeout=30,
                ap_retry=180,
            )
        )
        stack.enter_context(mock.patch.object(wf.Firewall, "apply"))
        # Anything that is not faked above must fail loudly instead of touching the machine.
        stack.enter_context(mock.patch.object(subprocess, "run", side_effect=AssertionError("real command")))
        stack.enter_context(mock.patch.multiple(wf.log, handlers=[handler], propagate=False, level=logging.INFO))
        wf.loop()
    return sim
