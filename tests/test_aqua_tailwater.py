import csv
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import aqua_tailwater as at  # noqa: E402

MU = 2000.0 / 3.0


class SlopeTest(unittest.TestCase):
    def test_reproduces_explanatory_note(self):
        # 编制说明：池塘深 3 m，1:1.5 → 0.84；1:1 → 0.89。约 53 m 见方的塘同时复现两数
        self.assertAlmostEqual(at.slope_coefficient(53, 53, 3, 1.5), 0.84, delta=0.005)
        self.assertAlmostEqual(at.slope_coefficient(53, 53, 3, 1.0), 0.89, delta=0.005)

    def test_vertical_wall_is_one(self):
        self.assertAlmostEqual(at.slope_coefficient(40, 20, 2, 0), 1.0)

    def test_bad_geometry(self):
        with self.assertRaises(ValueError):
            at.slope_coefficient(10, 10, 3, 2)


class SizeTest(unittest.TestCase):
    def test_single_species_formulas(self):
        s = 100 * MU  # 100 亩四大家鱼
        r = at.size_site({"general": s}, c1=4, c2=1, h1=0.5, h2=2.0, t=200, a=0.9, b=1.2, e=0.4, h_site=2.0)
        self.assertAlmostEqual(r["s_fac_m2"], s * 0.06)
        q = s * (4 * 0.5 + 1 * 2.0) * 0.9 * 1.2 / 200
        self.assertAlmostEqual(r["q_max"], q)
        self.assertAlmostEqual(r["q_chk"], s * 0.06 * 0.4)
        self.assertAlmostEqual(r["T"], s * 0.06 * 0.9 * 2.0 / q)
        self.assertEqual(r["q_ok"], s * 0.06 * 0.4 >= q)

    def test_weighted(self):
        areas = {"turtle_eel": 30 * MU, "carnivore": 30 * MU, "general": 20 * MU, "shrimp": 20 * MU}
        r = at.size_site(areas, 2, 1, 0.3, 1.5, 180)
        self.assertAlmostEqual(r["s_fac_m2"], MU * (3 + 2.4 + 1.2 + 1.0))
        self.assertFalse(any("占比 < 10%" in w for w in r["warnings"]))

    def test_minor_species_warning(self):
        r = at.size_site({"general": 95 * MU, "turtle_eel": 5 * MU}, 2, 1, 0.3, 1.5, 180)
        self.assertTrue(any("占比 < 10%" in w for w in r["warnings"]))

    def test_crab_ratio_default_and_warning(self):
        r = at.size_site({"crab": 100 * MU}, 2, 1, 0.3, 1.5, 180)
        self.assertAlmostEqual(r["s_fac_m2"], 3 * MU)
        self.assertTrue(any("蟹类" in w for w in r["warnings"]))
        r2 = at.size_site({"crab": 100 * MU}, 2, 1, 0.3, 1.5, 180, crab_ratio=0.04)
        self.assertAlmostEqual(r2["s_fac_m2"], 4 * MU)

    def test_actual_site_too_small(self):
        r = at.size_site({"general": 320 * MU}, 6, 1, 0.5, 2.0, 240, a=0.89, site_area_m2=8000)
        self.assertFalse(r["q_ok"])
        self.assertFalse(r["site_ok"])
        self.assertGreater(r["s_required_m2"], 8000)

    def test_hydraulic_load_can_govern(self):
        # 换水很勤时，式(4) 需要的面积会超过式(1) 的比例面积
        r = at.size_site({"general": 100 * MU}, 20, 1, 0.5, 2.0, 200, e=0.4)
        self.assertGreater(r["need_by_q_m2"], r["s_fac_m2"])
        self.assertAlmostEqual(r["s_required_m2"], r["need_by_q_m2"])

    def test_param_warnings(self):
        r = at.size_site({"general": MU}, 1, 1, 0.3, 1.5, 180, a=0.8, b=1.5, e=0.6, h_site=1.5)
        txt = "\n".join(r["warnings"])
        for k in ("a=0.800", "b=1.50", "e=0.600", "2.0 m"):
            self.assertIn(k, txt)

    def test_allocation_and_dam(self):
        u = at.allocate(10000, 1000, 301 * MU)
        self.assertEqual(u["sedimentation_m2"], (3000, 4500))
        self.assertEqual(u["aeration_m2"], (500, 3000))
        self.assertEqual(u["eco_m2"], (3500, 5000))
        self.assertIn("6 m", u["dam"])
        self.assertIn("4 m", at.allocate(10000, 1000, 300 * MU)["dam"])
        self.assertEqual(u["reflux_m3d"], (700, 1500))

    def test_report_mentions_restored_formula(self):
        r = at.size_site({"general": 100 * MU}, 4, 1, 0.5, 2.0, 200)
        md = at.report_size(r)
        self.assertIn("待原文核对", md)
        self.assertIn("征求意见稿", md)


class CompareTest(unittest.TestCase):
    def test_jiangxi_rounding(self):
        lim = at.get_limits("jx", 1)
        self.assertTrue(at.judge_item("tp", "0.45", lim["tp"], "rounded")[0])   # 0.45 → 0.4（五成双）
        self.assertFalse(at.judge_item("tp", "0.451", lim["tp"], "rounded")[0])  # → 0.5
        self.assertTrue(at.judge_item("tn", "3.04", lim["tn"], "rounded")[0])
        self.assertFalse(at.judge_item("ss", "45.5", lim["ss"], "rounded")[0])   # → 46
        self.assertTrue(at.judge_item("ss", "44.5", lim["ss"], "rounded")[0])    # → 44
        self.assertFalse(at.judge_item("ph", "9.5", lim["ph"], "rounded")[0])    # → 10
        self.assertTrue(at.judge_item("ph", "9.2", lim["ph"], "rounded")[0])

    def test_hubei_full_value(self):
        lim = at.get_limits("hb", 1)
        self.assertFalse(at.judge_item("tp", "0.41", lim["tp"], "full")[0])
        self.assertTrue(at.judge_item("tp", "0.40", lim["tp"], "full")[0])
        self.assertFalse(at.judge_item("ph", "9.2", lim["ph"], "full")[0])

    def test_limits_tables(self):
        self.assertEqual(at.get_limits("jx", 2)["tp"], "0.8")
        self.assertEqual(at.get_limits("hb", 2)["tp"], "1.0")
        self.assertEqual(at.get_limits("gd", 1, "sea")["codmn"], "10")
        self.assertEqual(at.get_limits("gd", 1, "sea")["ph"], ("6.5", "9.0"))
        with self.assertRaises(ValueError):
            at.get_limits("hb", 1, "sea")
        for p in at.STANDARDS:
            for g in (1, 2):
                self.assertEqual(set(at.get_limits(p, g)), set(at.ITEM_ORDER))


class ScopeTest(unittest.TestCase):
    def test_hubei(self):
        r = at.scope("hb", 150, water_class="III")
        self.assertFalse(r["applicable"])
        r = at.scope("hb", 260, water_class="IV")
        self.assertEqual((r["applicable"], r["grade"], r["start"]), (True, 2, "2027-01-01"))
        r = at.scope("hb", 260, water_class="IV", three_lakes=True)
        self.assertEqual(r["start"], "2026-01-01")
        r = at.scope("hb", 260, water_class="V", near_lake_reserve=True)
        self.assertEqual(r["grade"], 1)
        self.assertEqual(at.scope("hb", 260, water_class="IV", existing=False)["start"], "2025-01-01")
        self.assertTrue(at.scope("hb", 5, facility=True, water_class="IV")["applicable"])

    def test_guangdong(self):
        r = at.scope("gd", 25, unknown_function=True)
        self.assertFalse(r["applicable"])
        self.assertEqual(r["grade"], 2)
        self.assertEqual(at.scope("gd", 30, water_class="II")["grade"], 1)
        self.assertEqual(at.scope("gd", 30, water_class="IV")["start"], "2026-05-01")

    def test_jiangxi_thresholds(self):
        # 连片 3.33 hm² ≈ 49.95 亩；单塘 2 hm² = 30 亩
        self.assertTrue(at.scope("jx", 50, water_class="IV")["applicable"])
        self.assertFalse(at.scope("jx", 49, single_max_mu=20, water_class="IV")["applicable"])
        self.assertTrue(at.scope("jx", 45, single_max_mu=30, water_class="IV")["applicable"])
        self.assertTrue(at.scope("jx", 30, connected=False, water_class="IV")["applicable"])
        self.assertEqual(at.scope("jx", 60, water_class="III")["start"], "2026-02-01")

    def test_stricter(self):
        self.assertEqual(at.scope("jx", 60, water_class="IV", stricter_by_gov=True)["grade"], 1)


class IOTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def _csv(self, name, rows):
        p = os.path.join(self.tmp, name)
        with open(p, "w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows(rows)
        return p

    def test_areas_csv_aliases_and_units(self):
        p = self._csv("a.csv", [["品种", "面积", "单位"], ["加州鲈", "10", "亩"], ["鳜", "1", "公顷"], ["虾", "666.67", "m2"]])
        a = at.read_areas_csv(p)
        self.assertAlmostEqual(a["carnivore"], 10 * MU + 10000)
        self.assertAlmostEqual(a["shrimp"], 666.67)

    def test_unknown_species(self):
        with self.assertRaises(ValueError):
            at.species_key("海参")

    def test_quality_csv_headers_with_units(self):
        p = self._csv("q.csv", [["采样点", "日期", "pH", "悬浮物(mg/L)", "化学需氧量（CODMn）", "总氮", "总磷"],
                                ["A", "2026-11-01", "7", "50", "12", "2", "0.3"]])
        rows, pick = at.read_quality_csv(p)
        self.assertEqual(set(pick), set(at.ITEM_ORDER))
        res, lim, mode = at.check_quality(rows, "gd", 1)
        self.assertEqual(res[0]["fails"], ["ss"])

    def test_cli_check_exit_code_and_outputs(self):
        q = os.path.join(ROOT, "examples", "quality.csv")
        md = os.path.join(self.tmp, "r.md")
        cv = os.path.join(self.tmp, "r.csv")
        rc = at.main(["check", q, "--prov", "hb", "--grade", "1", "-o", md, "--csv-out", cv])
        self.assertEqual(rc, 2)
        self.assertIn("DB42/2330", open(md, encoding="utf-8").read())
        self.assertEqual(len(open(cv, encoding="utf-8-sig").read().strip().splitlines()), 5)

    def test_cli_custom_limits(self):
        lim = {"code": "测试标准", "compare": "full", "limits": {"fresh": {"1": {
            "ph": [6, 9], "ss": 30, "codmn": 10, "tn": 2.0, "tp": 0.2}}}}
        lp = os.path.join(self.tmp, "lim.json")
        with open(lp, "w", encoding="utf-8") as f:
            json.dump(lim, f)
        q = self._csv("q.csv", [["采样点", "pH", "ss", "codmn", "tn", "tp"], ["A", "7", "20", "8", "1.5", "0.1"]])
        md = os.path.join(self.tmp, "c.md")
        self.assertEqual(at.main(["check", q, "--limits", lp, "--grade", "1", "-o", md]), 0)
        self.assertIn("测试标准", open(md, encoding="utf-8").read())

    def test_cli_size_json(self):
        out = os.path.join(self.tmp, "s.json")
        at.main(["size", "--area", "四大家鱼=100", "--c1", "4", "--h1", "0.5", "--c2", "1", "--h2", "2",
                 "--t", "200", "--json", "-o", out])
        d = json.load(open(out, encoding="utf-8"))
        self.assertAlmostEqual(d["s_fac_m2"], 100 * MU * 0.06)


if __name__ == "__main__":
    unittest.main()
