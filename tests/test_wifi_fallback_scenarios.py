"""Whole situations, played against a simulated NetworkManager (see `wifi_sim.py`).

Two rules hold in every one of them:
- a WiFi link that is up is never torn down by the service;
- the setup AP is never a dead end: if a saved network comes back, the Pi returns to it.
"""

import unittest

from tests.wifi_sim import Event, Sim, simulate

SAVED = {"wifi-home": "HomeWiFi", "wifi-office": "OfficeWiFi", "wifi-cafe": "CafeWiFi"}


def gaps(times: list[float]) -> list[int]:
    return [round(later - earlier) for earlier, later in zip(times, times[1:], strict=False)]


def final(sim: Sim) -> tuple[str | None, bool, str, bool]:
    assert sim.final is not None
    return sim.final.active, sim.final.ap_active, sim.final.mode, sim.final.online


class Online(unittest.TestCase):
    def test_a_restart_while_online_leaves_the_link_alone(self) -> None:
        # What every deploy does.
        sim = simulate(180, profiles=SAVED, visible={"HomeWiFi", "Neighbor"}, active="wifi-home")
        self.assertEqual(sim.drops, [], "the link was dropped")
        self.assertEqual(sim.ups, [], "a connection was brought up")
        self.assertEqual(sim.ap_ups, [], "the AP started")
        self.assertEqual(final(sim), ("wifi-home", False, "online", True))

    def test_the_mode_is_logged_only_when_it_changes(self) -> None:
        sim = simulate(180, profiles=SAVED, visible={"HomeWiFi"}, active="wifi-home")
        self.assertEqual([line for _, line in sim.log if line.startswith("mode=")], ["mode=online"])

    def test_an_outage_past_the_router_does_not_touch_the_wifi(self) -> None:
        # The WiFi stays associated; internet goes away for 20 minutes.
        def outage(sim: Sim) -> None:
            sim.at(60, lambda s: setattr(s, "internet", False))
            sim.at(1260, lambda s: setattr(s, "internet", True))

        sim = simulate(1500, outage, profiles=SAVED, visible={"HomeWiFi", "Neighbor"}, active="wifi-home")
        self.assertEqual(sim.drops, [], "the link was dropped")
        self.assertEqual(sim.ap_ups, [], "the AP started")
        self.assertEqual(final(sim), ("wifi-home", False, "online", True))
        self.assertEqual(sum("leaving the link alone" in line for _, line in sim.log), 1, "said once, not every check")

    def test_a_30_second_router_reboot_never_starts_the_ap(self) -> None:
        # NetworkManager reconnects before the grace runs out.
        def blip(sim: Sim) -> None:
            def down(s: Sim) -> None:
                s.visible.discard("HomeWiFi")
                s.active = None

            sim.at(100, down)
            sim.at(130, lambda s: s.visible.add("HomeWiFi"))

        sim = simulate(400, blip, profiles=SAVED, visible={"HomeWiFi"}, active="wifi-home")
        self.assertEqual(sim.ap_ups, [])
        self.assertEqual(final(sim), ("wifi-home", False, "online", True))


class RouterAway(unittest.TestCase):
    """The saved network is gone for a while. Both kinds of radio: one that can scan as an AP, one that cannot."""

    def test_after_a_power_cut_the_pi_returns_when_the_router_does(self) -> None:
        # The Pi boots before the router; the router's WiFi is back at t=400.
        def router_back(sim: Sim) -> None:
            sim.at(400, lambda s: s.visible.add("HomeWiFi"))

        for scan_in_ap in (True, False):
            with self.subTest(scan_in_ap=scan_in_ap):
                sim = simulate(1500, router_back, profiles=SAVED, visible={"Neighbor"}, scan_in_ap=scan_in_ap)
                blind = [up for up in sim.ups if up[0] < 400]
                self.assertEqual(blind, [], "tried to join a network that was not in range")
                self.assertTrue(sim.ap_ups and sim.ap_ups[0] < 400, "no AP while the router was away")
                joined = [t for t, name in sim.ups + sim.auto_joins if name == "wifi-home"]
                self.assertTrue(joined, "never went back to the saved WiFi")
                self.assertLessEqual(min(joined), 1000, "took more than 10 minutes after the router was back")
                self.assertEqual(final(sim), ("wifi-home", False, "online", True))

    def test_a_3_minute_router_reboot_ends_online(self) -> None:
        def reboot(sim: Sim) -> None:
            def down(s: Sim) -> None:
                s.visible.discard("HomeWiFi")
                s.active = None

            sim.at(100, down)
            sim.at(280, lambda s: s.visible.add("HomeWiFi"))

        for scan_in_ap in (True, False):
            with self.subTest(scan_in_ap=scan_in_ap):
                sim = simulate(
                    1200, reboot, profiles=SAVED, visible={"HomeWiFi"}, active="wifi-home", scan_in_ap=scan_in_ap
                )
                self.assertEqual(final(sim), ("wifi-home", False, "online", True))

    def test_with_saved_networks_the_ap_waits_for_the_boot_grace(self) -> None:
        # At boot the router may just be slower than the Pi.
        sim = simulate(300, profiles=SAVED, visible={"Neighbor"})
        self.assertTrue(sim.ap_ups)
        self.assertGreaterEqual(sim.ap_ups[0], 120)
        self.assertLess(sim.ap_ups[0], 180)

    def test_the_log_says_why_the_ap_started(self) -> None:
        sim = simulate(300, profiles=SAVED, visible={"Neighbor"})
        starts = [line for _, line in sim.log if line.startswith("starting AP")]
        self.assertEqual(len(starts), 1)
        self.assertRegex(starts[0], r"offline for \d+s, no saved WiFi to join")


class NewPlace(unittest.TestCase):
    """No saved network ever shows up, so the AP has to stay available."""

    def test_the_ap_stays_up_and_is_not_dropped_while_the_portal_is_in_use(self) -> None:
        # Someone has the portal open from t=300 to t=500.
        def phone(sim: Sim) -> None:
            for second in range(300, 501, 2):
                sim.at(second, lambda s: setattr(s.state, "portal_seen", s.clock))

        for scan_in_ap in (True, False):
            with self.subTest(scan_in_ap=scan_in_ap):
                sim = simulate(3600, phone, profiles=SAVED, visible={"Venue", "Neighbor"}, scan_in_ap=scan_in_ap)
                self.assertTrue(sim.ap_ups, "the AP never started")
                self.assertEqual(sim.ups, [], "tried a saved profile that was not in range")
                self.assertEqual(final(sim), (None, True, "ap", False))
                during = [t for t in sim.ap_downs if 300 <= t <= 620]
                self.assertEqual(during, [], "the AP was dropped while the portal was in use")

    def test_a_radio_that_scans_as_an_ap_never_drops_it(self) -> None:
        sim = simulate(3600, profiles=SAVED, visible={"Venue"}, scan_in_ap=True)
        self.assertEqual(sim.ap_downs, [])

    def test_a_radio_that_cannot_scan_as_an_ap_looks_less_and_less_often(self) -> None:
        sim = simulate(3600, profiles=SAVED, visible={"Venue"}, scan_in_ap=False)
        waits = gaps(sim.ap_downs)
        self.assertGreaterEqual(len(waits), 2, f"AP dropped at {sim.ap_downs}")
        self.assertEqual(waits, sorted(waits), "the waits between looks should only grow")
        self.assertLessEqual(max(waits), 1900, "never wait much longer than 30 minutes")

    def test_without_saved_networks_the_ap_starts_after_the_short_grace(self) -> None:
        sim = simulate(300, profiles={}, visible={"Venue"})
        self.assertTrue(sim.ap_ups)
        self.assertLess(sim.ap_ups[0], 90, "a Pi with nothing saved should not wait for the boot grace")
        self.assertEqual(sim.ap_downs, [], "nothing to go back to")

    def test_an_ap_that_cannot_start_is_tried_again(self) -> None:
        def radio(sim: Sim) -> None:
            sim.ap_broken = True
            sim.at(200, lambda s: setattr(s, "ap_broken", False))

        sim = simulate(400, radio, profiles={}, visible={"Venue"})
        failures = [t for t, line in sim.log if line.startswith("could not start AP")]
        self.assertGreaterEqual(len(failures), 2, "gave up after the first failure")
        self.assertGreaterEqual(sim.ap_ups[0], 200)
        self.assertEqual(final(sim), (None, True, "ap", False))

    def test_a_saved_network_that_cannot_be_joined_still_leaves_the_ap(self) -> None:
        # In range, but the password changed.
        sim = simulate(7200, profiles=SAVED, visible={"HomeWiFi"}, unjoinable={"wifi-home"})
        self.assertEqual(final(sim), (None, True, "ap", False))
        waits = gaps([t for t, _ in sim.ups])
        self.assertGreaterEqual(len(waits), 3, f"tries at {sim.ups}")
        self.assertGreater(waits[-1], waits[0], "tries should back off")
        self.assertLessEqual(max(waits), 1900)


class Portal(unittest.TestCase):
    """What the loop does with the requests the portal queues."""

    @staticmethod
    def ask(ssid: str, password: str = "made-up-password") -> Event:
        def setup(sim: Sim) -> None:
            def post(s: Sim) -> None:
                with s.state.lock:
                    s.state.connect_req = {"ssid": ssid, "password": password}
                    s.state.mode = "connecting"

            sim.at(300, post)

        return setup

    @staticmethod
    def rescan(sim: Sim) -> None:
        sim.at(150, lambda s: s.visible.add("LateNet"))
        sim.at(200, lambda s: setattr(s.state, "rescan_req", True))

    def test_a_rescan_shows_new_networks_without_dropping_the_ap(self) -> None:
        sim = simulate(300, self.rescan, profiles={}, visible={"Venue"}, scan_in_ap=True)
        self.assertEqual([net["ssid"] for net in sim.state.networks], ["LateNet", "Venue"])
        self.assertEqual(sim.ap_downs, [])

    def test_a_rescan_on_a_radio_that_cannot_scan_as_an_ap_brings_the_ap_back(self) -> None:
        sim = simulate(300, self.rescan, profiles={}, visible={"Venue"}, scan_in_ap=False)
        self.assertEqual([net["ssid"] for net in sim.state.networks], ["LateNet", "Venue"])
        self.assertEqual(len(sim.ap_downs), 1)
        self.assertLess(sim.ap_ups[-1] - sim.ap_downs[0], 15, "the AP was away for too long")
        self.assertEqual(final(sim), (None, True, "ap", False))

    def test_a_name_networkmanager_refuses_never_drops_the_ap(self) -> None:
        sim = simulate(400, self.ask("x" * 40), profiles={}, visible={"Venue"})
        self.assertEqual(sim.ap_downs, [], "the phone lost the portal for a request that could not work")
        self.assertEqual(final(sim), (None, True, "ap", False))
        self.assertTrue(any("invalid SSID" in line for _, line in sim.log))

    def test_a_network_without_internet_brings_the_ap_back(self) -> None:
        sim = simulate(400, self.ask("Venue"), profiles={}, visible={"Venue"}, internet=False)
        self.assertEqual(final(sim), (None, True, "ap", False))
        self.assertTrue(any("sin internet" in line for _, line in sim.log))


class LeavingTheAp(unittest.TestCase):
    def test_a_network_picked_in_the_portal_is_joined_and_saved(self) -> None:
        def pick(sim: Sim) -> None:
            def post(s: Sim) -> None:
                with s.state.lock:
                    s.state.connect_req = {"ssid": "Venue", "password": "made-up-password"}
                    s.state.mode = "connecting"

            sim.at(300, post)

        sim = simulate(600, pick, profiles=SAVED, visible={"Venue"})
        self.assertEqual(final(sim), ("wifi-Venue", False, "online", True))
        self.assertEqual(sim.profiles["wifi-Venue"], "Venue")

    @staticmethod
    def wrong_password(sim: Sim) -> None:
        def post(s: Sim) -> None:
            s.unjoinable.add("wifi-Venue")
            with s.state.lock:
                s.state.connect_req = {"ssid": "Venue", "password": "wrong-password"}
                s.state.mode = "connecting"

        sim.at(300, post)

    def test_a_wrong_password_in_the_portal_brings_the_ap_back(self) -> None:
        sim = simulate(600, self.wrong_password, profiles={}, visible={"Venue"})
        self.assertEqual(final(sim), (None, True, "ap", False))
        self.assertTrue(any("connect to Venue failed" in line for _, line in sim.log))

    @unittest.expectedFailure
    def test_after_a_wrong_password_the_portal_says_why(self) -> None:
        # Known gap: the AP comes back, but restarting it wipes the reason the page would show.
        sim = simulate(330, self.wrong_password, profiles={}, visible={"Venue"})
        self.assertIn("Connection activation failed", sim.state.error)

    def test_plugging_ethernet_tears_the_ap_down(self) -> None:
        def cable(sim: Sim) -> None:
            sim.at(400, lambda s: setattr(s, "ethernet", True))

        sim = simulate(600, cable, profiles=SAVED, visible={"Venue"})
        self.assertEqual(final(sim), (None, False, "online", True))


if __name__ == "__main__":
    unittest.main()
