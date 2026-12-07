"""The small pieces of wifi-fallback: reading `nmcli`, saved networks, modes, and what gets run."""

import os
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import wifi_fallback as wf

AP = "raspberrypi-setup"
Result = subprocess.CompletedProcess[str]


def done(stdout: str = "", returncode: int = 0, stderr: str = "") -> Result:
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class WithConfig(unittest.TestCase):
    """Pins the settings that otherwise come from the hostname and the environment."""

    def setUp(self) -> None:
        patcher = mock.patch.multiple(wf.Config, ssid=AP, connection=AP, iface="wlan0", address="10.42.0.1")
        patcher.start()
        self.addCleanup(patcher.stop)

    def nmcli(self, answer: Any) -> mock.Mock:
        """Replace `nmcli` with one canned result, or with a function of its arguments."""
        if callable(answer):
            fake = mock.Mock(side_effect=answer)
        else:
            fake = mock.Mock(return_value=answer)
        patcher = mock.patch.object(wf, "nmcli", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake


class ParseNmcliLine(unittest.TestCase):
    def test_fields_are_split_on_colons(self) -> None:
        self.assertEqual(wf.parse_nmcli_line("HomeWiFi:70:WPA2", 3), ["HomeWiFi", "70", "WPA2"])

    def test_an_escaped_colon_belongs_to_the_value(self) -> None:
        self.assertEqual(wf.parse_nmcli_line(r"My\:Net:70:WPA2", 3), ["My:Net", "70", "WPA2"])

    def test_an_escaped_backslash_is_one_backslash(self) -> None:
        self.assertEqual(wf.parse_nmcli_line(r"back\\slash:1:", 3), ["back\\slash", "1", ""])

    def test_missing_fields_come_back_empty(self) -> None:
        self.assertEqual(wf.parse_nmcli_line("HomeWiFi", 3), ["HomeWiFi", "", ""])
        self.assertEqual(wf.parse_nmcli_line("", 3), ["", "", ""])

    def test_extra_colons_stay_in_the_last_field(self) -> None:
        self.assertEqual(wf.parse_nmcli_line("a:b:c:d", 3), ["a", "b", "c:d"])


class Scan(WithConfig):
    OUTPUT = "\n".join(
        [
            "HomeWiFi:70:WPA2",
            "Neighbor:90:WPA1 WPA2",
            ":55:WPA2",  # hidden network: no name to show
            "HomeWiFi:40:WPA2",  # second access point of the same network
            "Cafe:60:",
            "OpenNet:30:--",
            f"{AP}:99:WPA2",  # the Pi's own AP
            "Odd:n/a:WPA2",
        ]
    )

    def test_networks_are_named_unique_and_strongest_first(self) -> None:
        self.nmcli(done(self.OUTPUT))
        networks = wf.NM.scan()
        self.assertEqual([net["ssid"] for net in networks], ["Neighbor", "HomeWiFi", "Cafe", "OpenNet", "Odd"])
        self.assertEqual([net["signal"] for net in networks], [90, 70, 60, 30, 0])

    def test_a_network_without_security_is_open(self) -> None:
        self.nmcli(done(self.OUTPUT))
        networks = {net["ssid"]: net for net in wf.NM.scan()}
        self.assertEqual([name for name, net in networks.items() if net["open"]], ["Cafe", "OpenNet"])
        self.assertEqual(networks["Cafe"]["security"], "open")
        self.assertEqual(networks["Neighbor"]["security"], "WPA1 WPA2")

    def test_a_rescan_is_asked_for_only_when_wanted(self) -> None:
        fake = self.nmcli(done(self.OUTPUT))
        wf.NM.scan(rescan=True)
        self.assertEqual(fake.call_args.args[-2:], ("--rescan", "yes"))
        wf.NM.scan(rescan=False)
        self.assertNotIn("--rescan", fake.call_args.args)

    def test_a_failed_scan_is_empty_and_says_why(self) -> None:
        self.nmcli(done(returncode=10, stderr="Error: Scanning not allowed while in AP mode"))
        with self.assertLogs("wifi-fallback", level="WARNING") as logs:
            self.assertEqual(wf.NM.scan(), [])
        self.assertIn("Scanning not allowed", logs.output[0])

    def test_a_scan_that_times_out_is_empty(self) -> None:
        self.nmcli(mock.Mock(side_effect=subprocess.TimeoutExpired("nmcli", 25)))
        with self.assertLogs("wifi-fallback", level="WARNING"):
            self.assertEqual(wf.scan_networks(), [])


class SavedProfiles(WithConfig):
    PROFILES = "\n".join(
        [
            "wifi-home:802-11-wireless:yes",
            "Wired connection 1:802-3-ethernet:yes",
            f"{AP}:802-11-wireless:yes",  # the AP itself, even if someone set it to autoconnect
            "wifi-old:802-11-wireless:no",
            "wifi-office:802-11-wireless:yes",
            "wifi-hidden:802-11-wireless:yes",
            "wifi-broken:802-11-wireless:yes",
            "lo:loopback:no",
        ]
    )
    SSIDS = {
        "wifi-home": "HomeWiFi\nno\n",
        "wifi-office": "OfficeWiFi\nno\n",
        "wifi-hidden": "Secret\nyes\n",
        "wifi-broken": "",
    }

    def answer(self, *args: str, timeout: int = 30) -> Result:
        if "NAME,TYPE,AUTOCONNECT" in args:
            return done(self.PROFILES)
        if "802-11-wireless.ssid,802-11-wireless.hidden" in args:
            return done(self.SSIDS[args[-1]])
        raise AssertionError(f"unexpected nmcli call: {args}")

    def test_only_wifi_profiles_that_autoconnect_count(self) -> None:
        self.nmcli(self.answer)
        self.assertEqual(wf.NM.wifi_client_profiles(), ["wifi-home", "wifi-office", "wifi-hidden", "wifi-broken"])

    def test_the_ssid_of_a_profile(self) -> None:
        fake = self.nmcli(done("HomeWiFi\nno\n"))
        self.assertEqual(wf.NM.profile_ssid("wifi-home"), ("HomeWiFi", False))
        self.assertEqual(fake.call_args.args[:2], ("-e", "no"), "the SSID must come back as it is, not escaped")

    def test_a_colon_in_the_ssid_survives(self) -> None:
        self.nmcli(done("My:Net\nno\n"))
        self.assertEqual(wf.NM.profile_ssid("wifi-My:Net"), ("My:Net", False))

    def test_a_hidden_profile_is_marked(self) -> None:
        self.nmcli(done("Secret\nyes\n"))
        self.assertEqual(wf.NM.profile_ssid("wifi-hidden"), ("Secret", True))

    def test_a_profile_that_is_gone_has_no_ssid(self) -> None:
        self.nmcli(done(returncode=10, stderr="Error: no such connection profile"))
        self.assertEqual(wf.NM.profile_ssid("wifi-gone"), ("", False))

    def test_in_range_means_seen_in_the_scan_or_hidden(self) -> None:
        self.nmcli(self.answer)
        scan = [{"ssid": "Neighbor"}, {"ssid": "OfficeWiFi"}, {"ssid": "HomeWiFi"}]
        # Order is nmcli's, which lists the most recently used first.
        self.assertEqual(wf.NM.saved_in_range(scan), ["wifi-home", "wifi-office", "wifi-hidden"])

    def test_with_nothing_in_the_scan_only_hidden_profiles_are_left(self) -> None:
        self.nmcli(self.answer)
        self.assertEqual(wf.NM.saved_in_range([]), ["wifi-hidden"])


class Links(WithConfig):
    def links(self, active: str, devices: str = "wlan0:wifi:connected\neth0:ethernet:unavailable") -> mock.Mock:
        def answer(*args: str, timeout: int = 30) -> Result:
            if "--active" in args:
                return done(active)
            if args[-2:] == ("device", "status"):
                return done(devices)
            raise AssertionError(f"unexpected nmcli call: {args}")

        return self.nmcli(answer)

    def ping(self, ok: bool) -> mock.Mock:
        fake = mock.Mock(return_value=done(returncode=0 if ok else 1))
        patcher = mock.patch.object(wf, "run", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def test_a_saved_wifi_on_the_radio_is_a_client_link(self) -> None:
        self.links("wifi-home:802-11-wireless:wlan0\nlo:loopback:lo")
        self.assertTrue(wf.NM.wifi_client_active())
        self.assertFalse(wf.NM.ap_active())

    def test_the_ap_is_not_a_client_link(self) -> None:
        self.links(f"{AP}:802-11-wireless:wlan0")
        self.assertFalse(wf.NM.wifi_client_active())
        self.assertTrue(wf.NM.ap_active())

    def test_a_wifi_on_another_radio_does_not_count(self) -> None:
        self.links("wifi-home:802-11-wireless:wlan1")
        self.assertFalse(wf.NM.wifi_client_active())

    def test_a_profile_name_with_a_colon_is_read_whole(self) -> None:
        self.links(r"wifi-My\:Net:802-11-wireless:wlan0")
        self.assertEqual(wf.NM.active_connections(), [("wifi-My:Net", "802-11-wireless", "wlan0")])

    def test_ethernet_is_upstream_without_asking_further(self) -> None:
        self.links("", devices="wlan0:wifi:disconnected\neth0:ethernet:connected")
        ping = self.ping(ok=False)
        self.assertTrue(wf.NM.has_upstream())
        ping.assert_not_called()

    def test_wifi_is_upstream_only_if_the_ping_answers(self) -> None:
        self.links("wifi-home:802-11-wireless:wlan0")
        self.ping(ok=True)
        self.assertTrue(wf.NM.has_upstream())
        self.ping(ok=False)
        self.assertFalse(wf.NM.has_upstream())

    def test_the_ap_is_never_upstream(self) -> None:
        self.links(f"{AP}:802-11-wireless:wlan0")
        ping = self.ping(ok=True)
        self.assertFalse(wf.NM.has_upstream())
        ping.assert_not_called()

    def test_a_link_that_is_up_is_not_touched_when_looking_for_saved_wifi(self) -> None:
        nmcli = self.links("wifi-home:802-11-wireless:wlan0")
        self.assertTrue(wf.connect_saved_wifi())
        for call in nmcli.call_args_list:
            self.assertNotIn("up", call.args, "tried to bring a connection up")
            self.assertNotIn("list", call.args, "scanned, which interrupts the link")


class Modes(unittest.TestCase):
    def setUp(self) -> None:
        self.state = wf.State()

    def test_a_change_is_logged_once(self) -> None:
        with self.assertLogs("wifi-fallback", level="INFO") as logs:
            self.state.set_mode("online")
        self.assertEqual(logs.output, ["INFO:wifi-fallback:mode=online"])
        with self.assertNoLogs("wifi-fallback", level="INFO"):
            self.state.set_mode("online")
            self.state.set_mode("online")

    def test_a_new_error_in_the_same_mode_is_logged(self) -> None:
        self.state.set_mode("offline")
        with self.assertLogs("wifi-fallback", level="INFO") as logs:
            self.state.set_mode("offline", "no radio")
        self.assertEqual(logs.output, ["INFO:wifi-fallback:mode=offline error=no radio"])

    def test_connecting_keeps_the_last_error_and_other_modes_clear_it(self) -> None:
        self.state.set_mode("ap", "wrong password")
        self.state.set_mode("connecting")
        self.assertEqual(self.state.error, "wrong password")
        self.state.set_mode("online")
        self.assertEqual(self.state.error, "")

    def test_a_portal_request_is_taken_once(self) -> None:
        self.state.connect_req = {"ssid": "Venue", "password": ""}
        self.state.rescan_req = True
        self.assertEqual(self.state.take_connect(), {"ssid": "Venue", "password": ""})
        self.assertIsNone(self.state.take_connect())
        self.assertTrue(self.state.take_rescan())
        self.assertFalse(self.state.take_rescan())

    def test_the_snapshot_is_a_copy(self) -> None:
        self.state.networks = [{"ssid": "Venue"}]
        self.state.snapshot()["networks"].clear()
        self.assertEqual(self.state.networks, [{"ssid": "Venue"}])


class Idle(unittest.TestCase):
    """`idle` is the sleep between checks; the portal must be able to cut it short."""

    def setUp(self) -> None:
        self.state = wf.State()
        patcher = mock.patch.object(wf, "STATE", self.state)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_returns_at_once(self) -> None:
        started = time.monotonic()
        wf.idle(30)
        self.assertLess(time.monotonic() - started, 5)

    def test_a_connect_request_wakes_it(self) -> None:
        self.state.connect_req = {"ssid": "Venue", "password": ""}
        self.assert_returns_at_once()

    def test_a_rescan_request_wakes_it(self) -> None:
        self.state.rescan_req = True
        self.assert_returns_at_once()

    def test_stopping_the_service_wakes_it(self) -> None:
        self.state.stop.set()
        self.assert_returns_at_once()


class SaveWifi(WithConfig):
    def calls(self, existing: str = "") -> mock.Mock:
        def answer(*args: str, timeout: int = 30) -> Result:
            return done(existing) if args == ("-g", "NAME", "connection", "show") else done()

        return self.nmcli(answer)

    def test_the_profile_is_named_after_the_network_and_autoconnects(self) -> None:
        fake = self.calls()
        self.assertEqual(wf.NM.save_wifi("Venue", "made-up-password"), "wifi-Venue")
        add = fake.call_args_list[1].args
        self.assertEqual(add[:2], ("connection", "add"))
        self.assertEqual(add[add.index("con-name") + 1], "wifi-Venue")
        self.assertEqual(add[add.index("ssid") + 1], "Venue")
        self.assertEqual(add[add.index("autoconnect") + 1], "yes")
        self.assertEqual(
            fake.call_args_list[2].args[-4:], ("wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", "made-up-password")
        )

    def test_what_the_user_typed_is_always_one_argument(self) -> None:
        ssid, password = 'Café "5G"; reboot', "pass word $(reboot) `id`"
        fake = self.calls()
        wf.NM.save_wifi(ssid, password)
        self.assertIn(ssid, fake.call_args_list[1].args)
        self.assertEqual(fake.call_args_list[2].args[-1], password)

    def test_an_open_network_has_no_key(self) -> None:
        fake = self.calls()
        wf.NM.save_wifi("Cafe", "")
        self.assertEqual(fake.call_args_list[2].args[-2:], ("wifi-sec.key-mgmt", "none"))

    def test_an_existing_profile_of_the_same_network_is_replaced(self) -> None:
        fake = self.calls(existing="wifi-home\nwifi-Venue\n")
        wf.NM.save_wifi("Venue", "made-up-password")
        self.assertEqual(fake.call_args_list[1].args, ("connection", "delete", "wifi-Venue"))

    def test_a_refused_profile_is_an_error_with_the_reason(self) -> None:
        def answer(*args: str, timeout: int = 30) -> Result:
            return done(returncode=2, stderr="Error: invalid SSID") if args[:2] == ("connection", "add") else done()

        self.nmcli(answer)
        with self.assertRaisesRegex(RuntimeError, "invalid SSID"):
            wf.NM.save_wifi("x" * 40, "")

    def test_long_names_are_cut(self) -> None:
        self.assertEqual(len(wf.NM.wifi_con_name("x" * 80)), 44)

    def test_joining_fails_with_the_reason_nmcli_gave(self) -> None:
        self.nmcli(done(returncode=4, stderr="Error: Secrets were required, but not provided."))
        with self.assertRaisesRegex(RuntimeError, "Secrets were required"):
            wf.NM.connect_wifi("wifi-Venue")


class Commands(WithConfig):
    """What actually reaches the system."""

    def setUp(self) -> None:
        super().setUp()
        self.system = mock.Mock(return_value=done())
        patcher = mock.patch.object(subprocess, "run", self.system)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_commands_run_as_argument_lists_never_through_a_shell(self) -> None:
        wf.nmcli("connection", "up", "wifi-home", timeout=35)
        self.system.assert_called_once_with(
            ["nmcli", "connection", "up", "wifi-home"], check=False, capture_output=True, text=True, timeout=35
        )

    def test_the_ap_is_wpa2_and_never_the_default_route(self) -> None:
        wf.NM.ensure_ap_connection()
        modify = self.system.call_args_list[-1].args[0]
        self.assertEqual(modify[:4], ["nmcli", "connection", "modify", AP])
        settings = dict(zip(modify[4::2], modify[5::2], strict=True))
        self.assertEqual(settings["802-11-wireless.mode"], "ap")
        self.assertEqual(settings["wifi-sec.key-mgmt"], "wpa-psk")
        self.assertEqual(settings["802-11-wireless-security.proto"], "rsn")
        self.assertEqual(settings["ipv4.never-default"], "yes")
        self.assertEqual(settings["connection.autoconnect"], "no")
        self.assertEqual(settings["ipv4.addresses"], "10.42.0.1/24")

    def test_the_firewall_only_redirects_http_arriving_on_the_radio(self) -> None:
        wf.Firewall.apply()
        nft = next(call for call in self.system.call_args_list if call.args[0] == ["nft", "-f", "-"])
        rules = nft.kwargs["input"]
        self.assertIn("table ip wifi_fallback", rules)
        self.assertIn('iifname "wlan0" tcp dport 80 dnat to 10.42.0.1:80', rules)
        self.assertEqual(rules.count("dnat"), 1)

    def test_clearing_the_firewall_removes_only_its_own_table(self) -> None:
        wf.Firewall.clear()
        self.system.assert_called_once()
        self.assertEqual(self.system.call_args.args[0], ["nft", "delete", "table", "ip", "wifi_fallback"])


class Settings(unittest.TestCase):
    def test_a_blank_setting_falls_back_to_the_default(self) -> None:
        with mock.patch.dict(os.environ, {"AP_IFACE": "  ", "AP_PREFIX": " 16 "}, clear=True):
            self.assertEqual(wf.env("AP_IFACE", "wlan0"), "wlan0")
            self.assertEqual(wf.env("AP_ADDRESS", "10.42.0.1"), "10.42.0.1")
            self.assertEqual(wf.env("AP_PREFIX", "24"), "16")

    def test_the_env_file_fills_what_is_missing_and_never_overrides(self) -> None:
        text = "# comment\n\nAP_SSID = made-up-setup\nAP_PASSWORD=with=equals\nnot a setting\nCHECK_INTERVAL=20\n"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "wifi-fallback.env"
            path.write_text(text, encoding="utf-8")
            with mock.patch.dict(os.environ, {"CHECK_INTERVAL": "5"}, clear=True):
                wf.load_env_file(path)
                wf.load_env_file(Path(folder) / "missing.env")
                self.assertEqual(
                    dict(os.environ),
                    {"CHECK_INTERVAL": "5", "AP_SSID": "made-up-setup", "AP_PASSWORD": "with=equals"},
                )

    def test_the_ap_is_named_after_the_host(self) -> None:
        with mock.patch.object(socket, "gethostname", return_value="raspberrypi.local"):
            self.assertEqual(wf.default_ssid(), "raspberrypi-setup")


if __name__ == "__main__":
    unittest.main()
