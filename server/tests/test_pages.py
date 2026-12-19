import json
import tempfile
import unittest
from pathlib import Path

from mfd_server.calendar_client import CalendarStore
from mfd_server.config import CameraConfig
from mfd_server.ha_client import HAStore
from mfd_server.pages import build_page, render_page_ascii
from mfd_server.protocol import diff_widgets
from mfd_server.trello_client import TrelloStore


SAMPLE_STATES = [
    {"entity_id": "sensor.wn1820b_temperature_3", "state": "69.8", "attributes": {"unit_of_measurement": "°F"}},
    {"entity_id": "sensor.wn1820b_humidity_3", "state": "38", "attributes": {"unit_of_measurement": "%"}},
    {"entity_id": "sensor.wn1820b_temperature_8", "state": "85.8", "attributes": {"unit_of_measurement": "°F"}},
    {"entity_id": "sensor.wn1820b_humidity_8", "state": "24", "attributes": {"unit_of_measurement": "%"}},
    {"entity_id": "sensor.hvac_target_ale_s_office", "state": "72.5", "attributes": {"unit_of_measurement": "°F"}},
    {"entity_id": "sensor.hvac_house_temperature", "state": "70.1", "attributes": {"unit_of_measurement": "°F"}},
    {"entity_id": "sensor.hvac_outdoor_temperature", "state": "30.2", "attributes": {"unit_of_measurement": "°F"}},
    {"entity_id": "sensor.total_power_consumption", "state": "1740.8", "attributes": {"unit_of_measurement": "W"}},
    {"entity_id": "sensor.hvac_power", "state": "929.1", "attributes": {"unit_of_measurement": "W"}},
    {"entity_id": "sensor.hvac_humidity_advice", "state": "Add humidity", "attributes": {}},
    {"entity_id": "lock.kitchen", "state": "locked", "attributes": {}},
    {"entity_id": "climate.living_room", "state": "heat", "attributes": {"temperature": 72}},
    {"entity_id": "alarm_control_panel.gaia_gardens_alarm", "state": "armed_night", "attributes": {}},
    {"entity_id": "binary_sensor.hvac_furnace_heating", "state": "off", "attributes": {}},
    {"entity_id": "binary_sensor.hvac_blower_running", "state": "on", "attributes": {}},
    {"entity_id": "binary_sensor.contact_sensor_b9bc_2", "state": "off", "attributes": {}},
    {"entity_id": "binary_sensor.contact_sensor_be8c_2", "state": "off", "attributes": {}},
    {"entity_id": "binary_sensor.contact_sensor_2663_2", "state": "off", "attributes": {}},
    {"entity_id": "binary_sensor.contact_sensor_25b2_2", "state": "off", "attributes": {}},
]


class TestPages(unittest.TestCase):
    def _make_store(self) -> HAStore:
        store = HAStore(ha_url="http://localhost:8123", ha_token="")
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(SAMPLE_STATES, f)
            p = f.name
        try:
            store.load_replay(p)
        finally:
            Path(p).unlink(missing_ok=True)
        return store

    def test_d1_dense_page(self) -> None:
        store = self._make_store()
        title, widgets = build_page("d1", store, "ale-office", "America/Chicago")
        self.assertEqual(title, "HOUSE SYSTEMS")
        raw = json.dumps({"widgets": widgets})
        self.assertLess(len(raw), 32000)
        by_id = {w["id"]: w for w in widgets}
        self.assertEqual(by_id["rm_0"]["label"], "BASEMENT")
        self.assertEqual(by_id["rm_0"]["val"], "85.8")
        self.assertEqual(by_id["pwr_0"]["label"], "TOTAL PWR")
        self.assertEqual(by_id["st_lock"]["text2"], "LOCKED")
        self.assertEqual(by_id["st_hum"]["text2"], "ADD HUMID")
        txt = render_page_ascii(title, widgets)
        self.assertIn("BASEMENT", txt)

    def test_c1_camera_page(self) -> None:
        store = self._make_store()
        cams = (CameraConfig("driveway", "DRIVEWAY 720P", "rtsp://192.0.2.1:7447/example"),)
        title, widgets = build_page("c1", store, "ale-office", "America/Chicago", cameras=cams)
        self.assertEqual(title, "CAMERAS")
        by_id = {w["id"]: w for w in widgets}
        self.assertEqual(by_id["cam_primary"]["type"], "video")
        self.assertEqual(by_id["cam_primary"]["status"], "live")

    def test_g1_and_t1_unavailable_states(self) -> None:
        store = self._make_store()
        cal = CalendarStore((), "America/Chicago")
        trl = TrelloStore("", "", "")
        t_g, w_g = build_page("g1", store, "ale-office", "America/Chicago", cal=cal, trello=trl)
        t_t, w_t = build_page("t1", store, "ale-office", "America/Chicago", cal=cal, trello=trl)
        self.assertEqual(t_g, "CALENDAR")
        self.assertEqual(t_t, "TRELLO TASKS")
        self.assertTrue(any(w["id"] == "cal_unavail" for w in w_g))
        self.assertTrue(any(w.get("message") == "TRELLO UNAVAILABLE" for w in w_t))

    def test_diff_widgets_produces_minimal_patch(self) -> None:
        store = self._make_store()
        _, w1 = build_page("d1", store, "ale-office", "America/Chicago")
        store.states["sensor.wn1820b_temperature_8"].state = "84.2"
        _, w2 = build_page("d1", store, "ale-office", "America/Chicago")
        ops = diff_widgets(w1, w2)
        self.assertIsNotNone(ops)
        ids = {op["id"] for op in ops}
        self.assertIn("rm_0", ids)


if __name__ == "__main__":
    unittest.main()
