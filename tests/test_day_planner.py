"""Single-day changes must not rewrite other dates or turn a report into a forecast."""
from copy import deepcopy
from unittest import TestCase

from planner import minutes, plan_trip
from schemas import ChatInput, Trip


def hangzhou(**changes):
    return {"date": "2026-12-12", "days": 3, "city": "hangzhou", "hotel": "hz_longxiang",
            "people": 2, "budget": 1200, "transportPreference": "taxi", **changes}


def visits(day):
    return [s for s in day["stops"] if s["kind"] == "visit"]


class DayPlannerTests(TestCase):
    def assert_totals(self, plan):
        ids = [s["id"] for d in plan["days"] for s in visits(d)]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), plan["visitCount"])
        self.assertEqual(sum(d["cost"] for d in plan["days"]), plan["totalCost"])
        self.assertEqual(sum(plan["costBreakdown"].values()), plan["totalCost"])
        self.assertLessEqual(plan["totalCost"], plan["budget"])

    def test_schema_and_ranges(self):
        self.assertEqual(ChatInput(message="这里下雨了").activeDay, 1)
        self.assertEqual(ChatInput(message="这里下雨了", activeDay=30).activeDay, 30)
        with self.assertRaises(ValueError):
            ChatInput(message="改线", activeDay=0)
        for rules in ([{"day": 4}], [{"day": 2}, {"day": 2}], [{"day": 1, "rainStart": 15}],
                      [{"day": 1, "rainEnd": 14}], [{"day": 3, "rainStart": 16, "rainEnd": 15}],
                      [{"day": 3, "rainStart": 12, "rainEnd": 24}]):
            with self.subTest(rules=rules), self.assertRaises(ValueError):
                Trip.model_validate(hangzhou(dayRules=rules))
        with self.assertRaisesRegex(ValueError, "目录"):
            plan_trip(hangzhou(dayRules=[{"day": 2, "avoid": ["bad_place"]}]))

    def test_keep_other_days_and_charge_their_costs_once(self):
        prior = plan_trip(hangzhou())
        original = deepcopy(prior)
        for day in (1, 2, 3):
            with self.subTest(day=day):
                removed = visits(prior["days"][day - 1])[0]["id"]
                rule = {"day": day, "pace": "easy", "avoid": [removed]}
                plan = plan_trip(hangzhou(dayRules=[rule], priorPlan=prior), {"focusDay": day})
                self.assertEqual(len(plan["days"]), 3)
                for i, changed in enumerate(plan["days"], 1):
                    if i != day:
                        self.assertEqual(changed, original["days"][i - 1])
                        continue
                    self.assertLessEqual(len(visits(changed)), 3)
                    self.assertNotIn(removed, [v["id"] for v in visits(changed)])
                    self.assertTrue(changed["returnConfirmed"])
                    self.assertLessEqual(changed["returnTime"], "19:00")
                self.assertEqual(prior, original)
                self.assert_totals(plan)

    def test_reserved_budget_and_dates_are_checked(self):
        prior = plan_trip(hangzhou())
        other = prior["totalCost"] - prior["days"][1]["cost"]
        plan = plan_trip(hangzhou(priorPlan=prior, budget=other + 60), {"focusDay": 2})
        self.assertLessEqual(plan["days"][1]["cost"], 60)
        self.assert_totals(plan)
        with self.assertRaisesRegex(ValueError, "预算"):
            plan_trip(hangzhou(priorPlan=prior, budget=other - 1), {"focusDay": 2})
        with self.assertRaisesRegex(ValueError, "日期"):
            plan_trip(hangzhou(priorPlan=prior, date="2026-12-13"), {"focusDay": 2})
        with self.assertRaisesRegex(ValueError, "人数"):
            plan_trip(hangzhou(priorPlan=prior, people=3), {"focusDay": 2})
        with self.assertRaisesRegex(ValueError, "移除"):
            plan_trip(hangzhou(priorPlan=prior), {"focusDay": 2, "avoid": [visits(prior["days"][0])[0]["id"]]})
        with self.assertRaisesRegex(ValueError, "午餐"):
            lunch = {"day": 1, "time": "12:00", "place": "hz_longxiang", "minutes": 50}
            plan_trip(hangzhou(priorPlan=prior, lunch=lunch), {"focusDay": 2})

    def test_report_keeps_morning_plan_and_does_not_claim_completion(self):
        trip = hangzhou(days=2, transportPreference="bike")
        prior = plan_trip(trip)
        old = deepcopy(prior)
        before = [s for s in prior["days"][0]["stops"] if s["end"] <= "13:00"]
        rule = {"day": 1, "rainStart": 13, "rainEnd": 18}
        weather = {"2026-12-12": [{"hour": 13, "rain": 0, "uv": 2}]}
        ctx = {"focusDay": 1, "keepBeforeHour": 13, "weather": deepcopy(weather)}
        plan = plan_trip({**trip, "priorPlan": prior, "dayRules": [rule]}, ctx)
        rows = plan["days"][0]["stops"]
        self.assertEqual(rows[:len(before)], before)
        self.assertFalse(any(row.get("completed") for row in rows))
        self.assertTrue(any(s["kind"] == "visit" and not s["indoor"] for s in before))
        for s in rows[len(before):]:
            self.assertGreaterEqual(minutes(s["start"]), 13 * 60)
            self.assertNotEqual(s["transport"]["mode"], "bike")
            if s["kind"] == "visit":
                self.assertTrue(s["indoor"])
        self.assertEqual(ctx["weather"], weather)
        self.assertNotIn("降雨演示", str(plan))
        self.assertEqual(plan["days"][1], old["days"][1])
        self.assertEqual(prior, old)
        self.assert_totals(plan)

    def test_day_rules_without_saved_plan_do_not_affect_the_next_day(self):
        req = hangzhou(days=2, transportPreference="bike",
                       dayRules=[{"day": 1, "pace": "easy", "rainStart": 0, "rainEnd": 23}])
        first, second = plan_trip(req)["days"]
        self.assertTrue(visits(first))
        self.assertTrue(all(s["indoor"] for s in visits(first)))
        self.assertTrue(all((s.get("transport") or {}).get("mode") != "bike" for s in first["stops"]))
        self.assertTrue(any(not s["indoor"] for s in visits(second)))
        self.assertTrue(any((s.get("transport") or {}).get("mode") == "bike" for s in second["stops"]))

    def test_thirtieth_day_can_be_changed_without_replanning_earlier_days(self):
        trip = hangzhou(days=30, budget=5000, nightHotels=["hz_longxiang"] * 29)
        prior = plan_trip(trip)
        req = {**trip, "priorPlan": prior, "dayRules": [{"day": 30, "pace": "easy"}]}
        plan = plan_trip(req, {"focusDay": 30})
        self.assertEqual(plan["days"][:29], prior["days"][:29])
        self.assertEqual(plan["days"][29]["date"], "2027-01-10")
        self.assertTrue(plan["days"][29]["returnConfirmed"])
        self.assert_totals(plan)

    def test_plan_prefix_keeps_an_ongoing_fixed_lunch(self):
        lunch = {"day": 1, "time": "12:30", "place": "hz_longxiang", "minutes": 60}
        trip = hangzhou(lunch=lunch)
        prior = plan_trip(trip)
        req = {**trip, "priorPlan": prior, "dayRules": [{"day": 1, "rainStart": 13, "rainEnd": 18}]}
        plan = plan_trip(req, {"focusDay": 1, "keepBeforeHour": 13})
        meals = [s for s in plan["days"][0]["stops"] if s["kind"] == "lunch"]
        self.assertEqual([(s["start"], s["end"]) for s in meals], [("12:30", "13:30")])
        self.assertFalse(meals[0].get("completed"))
        self.assert_totals(plan)

    def test_explicit_progress_wins_and_fixed_lunch_is_kept(self):
        lunch = {"day": 2, "time": "12:00", "place": "hz_longxiang", "minutes": 60}
        trip = hangzhou(lunch=lunch)
        prior = plan_trip(trip)
        first = visits(prior["days"][1])[0]
        req = {**trip, "priorPlan": prior, "dayRules": [{"day": 2, "pace": "easy"}],
               "replan": {"day": 2, "at": first["id"], "time": first["end"], "completed": [first["id"]]}}
        with self.assertRaisesRegex(ValueError, "已结束"):
            plan_trip(req, {"focusDay": 1})
        plan = plan_trip(req, {"focusDay": 2, "keepBeforeHour": 17})
        self.assertEqual(plan["days"][0], prior["days"][0])
        self.assertEqual(plan["days"][2], prior["days"][2])
        day = plan["days"][1]
        self.assertTrue(visits(day)[0]["completed"])
        self.assertEqual([s["start"] for s in day["stops"] if s["kind"] == "lunch"], ["12:00"])
        self.assertTrue(day["returnConfirmed"])
        self.assert_totals(plan)
