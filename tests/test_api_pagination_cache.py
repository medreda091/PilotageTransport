"""Tests du durcissement de l'API : pagination, cache, validation."""

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from app.api import paginate_circulations, make_handler
from app.etl import run_pipeline


class TestPaginationCacheApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "test.db"
        run_pipeline(cls.db, Path(cls.tmp.name) / "brutes")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0),
                                         make_handler(cls.db))
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.tmp.cleanup()

    def request(self, path, method="GET", headers=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            method=method, headers=headers or {},
        )
        try:
            with urllib.request.urlopen(req) as response:
                return (response.status, response.headers,
                        response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            return (error.code, error.headers,
                    error.read().decode("utf-8"))

    def get_json(self, path, headers=None):
        status, response_headers, body = self.request(path, headers=headers)
        return status, response_headers, json.loads(body) if body else None

    def test_pagination_pages_disjointes_et_total(self):
        status, _, page1 = self.get_json(
            "/circulations?ligne=L4&retard_min=15&par_page=10&page=1")
        self.assertEqual(status, 200)
        _, _, page2 = self.get_json(
            "/circulations?ligne=L4&retard_min=15&par_page=10&page=2")
        meta = page1["pagination"]
        self.assertEqual(meta["page"], 1)
        self.assertEqual(meta["par_page"], 10)
        self.assertGreater(meta["total"], 10)
        self.assertEqual(meta["pages"], (meta["total"] + 9) // 10)
        self.assertFalse(meta["a_precedente"])
        self.assertTrue(meta["a_suivante"])
        ids1 = {row["circulation_id"] for row in page1["donnees"]}
        ids2 = {row["circulation_id"] for row in page2["donnees"]}
        self.assertEqual(len(ids1), 10)
        self.assertTrue(ids1.isdisjoint(ids2))
        delays = [row["delay_minutes"] for row in page1["donnees"]]
        self.assertEqual(delays, sorted(delays, reverse=True))
        self.assertTrue(all(d >= 15 for d in delays))
        self.assertTrue(all(row["line_code"] == "L4"
                            for row in page1["donnees"]))

    def test_pagination_derniere_page_et_au_dela(self):
        first = paginate_circulations(self.db, line="L4", min_delay=15,
                                      page=1, per_page=10)
        last_page = first["pagination"]["pages"]
        last = paginate_circulations(self.db, line="L4", min_delay=15,
                                     page=last_page, per_page=10)
        self.assertTrue(last["donnees"])
        self.assertFalse(last["pagination"]["a_suivante"])
        beyond = paginate_circulations(self.db, line="L4", min_delay=15,
                                       page=last_page + 5, per_page=10)
        self.assertEqual(beyond["donnees"], [])
        self.assertEqual(beyond["pagination"]["total"],
                         first["pagination"]["total"])

    def test_limite_alias_de_par_page(self):
        status, _, payload = self.get_json("/circulations?limite=5")
        self.assertEqual(status, 200)
        self.assertEqual(payload["pagination"]["par_page"], 5)
        self.assertEqual(len(payload["donnees"]), 5)

    def test_pagination_invalide_400_motive(self):
        for path in ("/circulations?page=0",
                     "/circulations?page=abc",
                     "/circulations?par_page=0",
                     "/circulations?par_page=201",
                     "/circulations?retard_min=-1",
                     "/circulations?retard_min=abc",
                     "/circulations?ligne=L9",
                     "/circulations?par_page=10&limite=20"):
            status, _, payload = self.get_json(path)
            self.assertEqual(status, 400, path)
            self.assertIn("erreur", payload, path)

    def test_ligne_en_minuscules_acceptee(self):
        status, _, payload = self.get_json("/circulations?ligne=l4&limite=3")
        self.assertEqual(status, 200)
        self.assertTrue(all(row["line_code"] == "L4"
                            for row in payload["donnees"]))

    def test_parametre_inconnu_400(self):
        for path in ("/kpi?foo=1", "/circulations?tri=retard",
                     "/health?detail=1"):
            status, _, payload = self.get_json(path)
            self.assertEqual(status, 400, path)
            self.assertIn("paramètre inconnu", payload["erreur"], path)

    def test_methode_non_get_405(self):
        status, headers, payload = self.request("/kpi", method="POST")
        self.assertEqual(status, 405)
        self.assertEqual(headers.get("Allow"), "GET")
        self.assertIn("erreur", json.loads(payload))

    def test_etag_et_if_none_match_304(self):
        status, headers, _ = self.request("/kpi/lignes?mois=3")
        self.assertEqual(status, 200)
        etag = headers.get("ETag")
        self.assertTrue(etag and etag.startswith('"'))
        self.assertIn("max-age=60", headers.get("Cache-Control"))
        status, headers, body = self.request(
            "/kpi/lignes?mois=3", headers={"If-None-Match": etag})
        self.assertEqual(status, 304)
        self.assertEqual(body, "")
        self.assertEqual(headers.get("ETag"), etag)

    def test_cache_memoire_miss_puis_hit(self):
        path = "/kpi/causes?ligne=L2&mois=2"
        _, headers1, body1 = self.request(path)
        _, headers2, body2 = self.request(path)
        self.assertEqual(headers1.get("X-Cache"), "MISS")
        self.assertEqual(headers2.get("X-Cache"), "HIT")
        self.assertEqual(body1, body2)
        self.assertEqual(headers1.get("ETag"), headers2.get("ETag"))

    def test_cache_invalide_quand_la_base_change(self):
        path = "/kpi/gares?ligne=L3&mois=4"
        _, headers1, _ = self.request(path)
        _, headers2, _ = self.request(path)
        self.assertEqual(headers1.get("X-Cache"), "MISS")
        self.assertEqual(headers2.get("X-Cache"), "HIT")
        stat = self.db.stat()
        os.utime(self.db, ns=(stat.st_atime_ns,
                              stat.st_mtime_ns + 1_000_000_000))
        _, headers3, _ = self.request(path)
        self.assertEqual(headers3.get("X-Cache"), "MISS")

    def test_health_jamais_en_cache(self):
        for _ in range(2):
            status, headers, payload = self.get_json("/health")
            self.assertEqual(status, 200)
            self.assertEqual(payload["statut"], "ok")
            self.assertEqual(headers.get("Cache-Control"), "no-store")
            self.assertIsNone(headers.get("X-Cache"))

    def test_erreurs_non_cachees(self):
        for _ in range(2):
            status, headers, _ = self.request("/kpi?ligne=L9")
            self.assertEqual(status, 400)
            self.assertEqual(headers.get("Cache-Control"), "no-store")
            self.assertIsNone(headers.get("X-Cache"))


if __name__ == "__main__":
    unittest.main()
