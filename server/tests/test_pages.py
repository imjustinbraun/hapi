import json
import tempfile
import unittest
from pathlib import Path

from mfd_server.ha_client import HAStore
from mfd_server.pages import build_page, render_ascii_preview
from mfd_server.protocol import diff_widgets


SAMPLE_STATES = [
    {"entity_id": "sensor.wn1820b_temperature_3", "state": "69.8", "attributes": {"unit_of_measurement": "°F"}},
    {"entity_id": "sensor.wn1820b_humidity_3", "state": "38", "attributes": {"unit_of_measurement": "%"}},
    {"entity_id": "sensor.hvac_target_ale_s_office", "state": "72.5", "attributes": {"unit_of_measurement": "°F"}},
    {"entity_id": "sensor.hvac_house_temperature", "state": "70.1", "attributes": {"unit_of_measurement": "°F"}},
    {"entity_id": "sensor.hvac_outdoor_temperature", "state": "28.4", "attributes": {"unit_of_measurement": "°F"}},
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

    def test_a1_page_structure_and_size(self) -> None:
        store = self._make_store()
        title, widgets = build_page("a1", store, "ale-office", "America/Chicago")
        self.assertEqual(title, "ALE'S OFFICE")
        raw = json.dumps({"widgets": widgets})
        self.assertLess(len(raw), 30000, "page payload must stay under 30 KB budget")
        by_id = {w["id"]: w for w in widgets}
        self.assertEqual(by_id["a1.office.temp"]["value"], "69.8")
        self.assertEqual(by_id["a1.office.temp"]["color"], "amber")
        self.assertEqual(by_id["a1.office.target"]["value"], "72.5")
        self.assertEqual(by_id["a1.office.target"]["color"], "magenta")
        self.assertEqual(by_id["a1.office.rh"]["value"], "38")
        self.assertEqual(by_id["a1.ann.alarm"]["text2"], "ARMED NIGHT")
        self.assertEqual(by_id["a1.ann.doors"]["text2"], "CLOSED")
        self.assertEqual(len(by_id["a1.temp.spark"]["series"]["v"]), 288)
        txt = render_ascii_preview("a1", title, widgets)
        self.assertIn("69.8", txt)

    def test_diff_widgets_produces_minimal_patch(self) -> None:
        store = self._make_store()
        _, w1 = build_page("a1", store, "ale-office", "America/Chicago")
        store.states["sensor.wn1820b_temperature_3"].state = "72.1"
        _, w2 = build_page("a1", store, "ale-office", "America/Chicago")
        ops = diff_widgets(w1, w2)
        self.assertIsNotNone(ops)
        ids = {op["id"] for op in ops}
        self.assertIn("a1.office.temp", ids)


if __name__ == "__main__":
    unittest.main()
