"""Tests du générateur de données de démonstration."""

import unittest
from collections import Counter

from app.generator import CAUSES, LINES, STATIONS, generate_rows


class TestGenerator(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = generate_rows()

    def test_volume_credible(self):
        self.assertGreater(len(self.rows), 20000)

    def test_deterministe(self):
        again = generate_rows()
        self.assertEqual(
            [r["circulation_id"] for r in self.rows[:50]],
            [r["circulation_id"] for r in again[:50]],
        )
        self.assertEqual(len(self.rows), len(again))

    def test_toutes_les_lignes_presentes(self):
        codes = Counter(r["line_code"] for r in self.rows)
        self.assertEqual(set(codes), {line.code for line in LINES})

    def test_referentiels_coherents(self):
        station_codes = {s.code for s in STATIONS}
        for row in self.rows[:500]:
            self.assertIn(row["origin_code"], station_codes)
            self.assertIn(row["destination_code"], station_codes)

    def test_supprimees_sans_arrivee_reelle(self):
        for row in self.rows:
            if row["cancelled"]:
                self.assertEqual(row["actual_arrival"], "")
                self.assertEqual(row["passengers"], 0)

    def test_retards_plafonnes(self):
        delays = [r["delay_minutes"] for r in self.rows
                  if isinstance(r["delay_minutes"], int) and r["delay_minutes"] > 0]
        self.assertLessEqual(max(delays), 150)

    def test_causes_du_referentiel_ou_defaut_volontaire(self):
        known = {code for code, _l, _f, _w in CAUSES}
        unknown = [r for r in self.rows if r["cause_code"] and r["cause_code"] not in known]
        self.assertLess(len(unknown), 20)  # défauts injectés, en petit nombre


if __name__ == "__main__":
    unittest.main()
