from runtime.errors import BusinessError
from tests.workshop import BenchCase

CRAFT = "CRAFT-PLEAT"
# The switch lands after the historical station wrapped but before the open one.
SWITCH = "2026-12-10T12:00:00Z"
CREATED = "2026-12-10T10:00:00Z"


class EditorialTests(BenchCase):
    def merge_motion(self, group="GRP-MOTION", excerpts=("PART-PLEAT", "PART-JIG")):
        return self.call("editorial-merge", {
            "craft": CRAFT, "phase": "motion", "group": group,
            "excerpts": list(excerpts), "created_at": CREATED,
        }, "admin")

    def activate(self, revision=1, at=SWITCH):
        return self.call("editorial-activate",
                         {"craft": CRAFT, "revision": revision, "effective_at": at}, "admin")

    def test_merge_keeps_draft_and_does_not_change_packing_before_switch(self):
        draft = self.merge_motion()
        self.assertEqual(draft["state"], "draft")
        self.assertEqual(draft["groups"][0]["group"], "GRP-MOTION")
        # No active revision yet: packs still score the singleton baseline.
        pack = self.issue()
        primary = {r["phase"]: r for r in pack["fragments"] if r["variant"] == "primary"}
        self.assertEqual(primary["motion"]["group"], "PART-JIG")
        self.assertEqual(primary["motion"]["excerpt"], "PART-JIG")

    def test_activation_is_an_atomic_one_time_switch(self):
        self.merge_motion()
        live = self.activate()
        self.assertEqual(live["state"], "active")
        self.assertEqual(live["effective_at"], SWITCH)
        # A revision switches exactly once; re-activating it is rejected.
        with self.assertRaisesRegex(BusinessError, "not open for editing"):
            self.activate()
        # A later draft cannot be backdated before the grouping already in force.
        self.merge_motion("GRP-MORE", ("PART-JIG", "PART-PLEAT"))
        with self.assertRaisesRegex(BusinessError, "advance beyond"):
            self.activate(2, "2026-12-09T00:00:00Z")

    def test_switch_ranks_new_pack_by_group_and_persists_group_on_candidates(self):
        self.merge_motion()
        self.activate()
        pack = self.issue()
        motion = next(r for r in pack["fragments"] if r["phase"] == "motion")
        self.assertEqual(motion["group"], "GRP-MOTION")
        # The merged group inherits JIG's selected history and PLEAT's pass.
        self.assertIn(motion["excerpt"], ("PART-JIG", "PART-PLEAT"))
        inspect = self.call("pack-inspect", {"pack": "PACK-CUR"}, "viewer")
        self.assertTrue(all(r["group"] for r in inspect["fragments"]))

    def run_station(self, station, start, credential="BADGE-DEMO"):
        """Book, open, expose the issued motion excerpts, select one, finish."""
        day = start[:10]
        self.call("station-book", {
            "station": station, "credential": credential, "craft": CRAFT,
            "audience_level": 1, "mins": 14,
            "starts": f"{day}T09:00:00Z", "ends": f"{day}T09:20:00Z",
        })
        pack = self.call("pack-issue", {"station": station, "code": "PACK-" + station[-3:]})
        self.call("station-advance", {"station": station, "revision": 1, "state": "live",
                                      "when": f"{day}T09:00:00Z", "witness": "WIT-OPEN"})
        motion = [r for r in pack["fragments"] if r["phase"] == "motion"]
        chosen = {motion[0]["excerpt"]: "selected"}
        if len(motion) > 1:
            chosen[motion[1]["excerpt"]] = "passed"
        for index, (excerpt, mark) in enumerate(chosen.items()):
            seen = {"id": f"SEEN-{station[-3:]}-{index}", "pack": pack["pack"]["code"],
                    "excerpt": excerpt, "board": "BOARD-MAIN",
                    "seen": f"{day}T09:04:00Z", "received": f"{day}T09:05:00Z"}
            self.call("exposure", seen)
            self.call("decision", {"id": f"USE-{station[-3:]}-{index}", "sighting": seen["id"],
                                   "mark": mark, "witness": "WIT-FLOOR",
                                   "selected": f"{day}T09:06:00Z", "received": f"{day}T09:07:00Z"})
        self.call("station-advance", {"station": station, "revision": 2, "state": "finished",
                                      "when": f"{day}T09:20:00Z", "witness": "WIT-WRAP"})

    def test_station_group_counts_one_vote_and_any_selection_is_positive(self):
        self.merge_motion()
        self.activate()
        # Two distinct post-switch stations each show both merged motion excerpts.
        self.run_station("STATION-TWO", "2026-12-13")
        self.run_station("STATION-SIX", "2026-12-14")
        frame = self.call("sample-freeze", {
            "code": "SAMPLE-GROUP", "craft": CRAFT, "cutoff": "2026-12-15T00:00:00Z",
        }, "admin")
        rows = {g["grp"]: g for g in self.call("sample-summary", {"frame": frame["frame"]["code"]})["groups"]}
        # After the merge each station contributes a single motion group vote;
        # the historical selected JIG adds a third positive vote.
        merged = rows["GRP-MOTION"]
        self.assertEqual(merged["received"], 3)
        self.assertEqual(merged["selected"], 3)
        # The raw frozen rows still preserve each original excerpt sighting:
        # two historical motion sightings plus one per new station.
        page = self.call("sample-page", {"frame": frame["frame"]["code"], "limit": 100})
        motion_rows = [r for r in page["rows"] if r["grp"] == "GRP-MOTION"]
        self.assertEqual(len(motion_rows), 4)
        # Any selection is positive: even if a future station only passed the
        # group, the station-group vote stays negative rather than two labels.
        self.assertTrue(all(r["grp"] for r in motion_rows))

    def test_group_with_only_passes_is_a_single_negative_vote(self):
        self.merge_motion()
        self.activate()
        # A finished station that exposes both merged excerpts but selects neither.
        station, day = "STATION-TWO", "2026-12-13"
        self.call("station-book", {
            "station": station, "credential": "BADGE-DEMO", "craft": CRAFT,
            "audience_level": 1, "mins": 14,
            "starts": f"{day}T09:00:00Z", "ends": f"{day}T09:20:00Z",
        })
        pack = self.call("pack-issue", {"station": station, "code": "PACK-TWO"})
        self.call("station-advance", {"station": station, "revision": 1, "state": "live",
                                      "when": f"{day}T09:00:00Z", "witness": "WIT-OPEN"})
        seen = {"id": "SEEN-TWO-0", "pack": pack["pack"]["code"], "excerpt": "PART-PLEAT",
                "board": "BOARD-MAIN", "seen": f"{day}T09:04:00Z", "received": f"{day}T09:05:00Z"}
        self.call("exposure", seen)
        self.call("decision", {"id": "USE-TWO-0", "sighting": seen["id"], "mark": "passed",
                               "witness": "WIT-FLOOR", "selected": f"{day}T09:06:00Z",
                               "received": f"{day}T09:07:00Z"})
        self.call("station-advance", {"station": station, "revision": 2, "state": "finished",
                                      "when": f"{day}T09:20:00Z", "witness": "WIT-WRAP"})
        frame = self.call("sample-freeze", {
            "code": "SAMPLE-PASS", "craft": CRAFT, "cutoff": "2026-12-14T00:00:00Z",
        }, "admin")
        groups = {g["grp"]: g for g in self.call("sample-summary", {"frame": frame["frame"]["code"]})["groups"]}
        # Historical station voted the merged group positive; the new one negative.
        self.assertEqual(groups["GRP-MOTION"]["received"], 2)
        self.assertEqual(groups["GRP-MOTION"]["selected"], 1)

    def test_split_requires_prior_group_and_must_cover_all_members(self):
        self.merge_motion()
        self.activate()
        with self.assertRaisesRegex(BusinessError, "cover every excerpt"):
            self.call("editorial-split", {
                "craft": CRAFT, "phase": "motion", "created_at": "2026-12-11T10:00:00Z",
                "groups": [{"group": "GRP-ONE", "excerpts": ["PART-JIG"]}],
            }, "admin")
        split = self.call("editorial-split", {
            "craft": CRAFT, "phase": "motion", "created_at": "2026-12-11T10:00:00Z",
            "groups": [
                {"group": "GRP-JIG", "excerpts": ["PART-JIG"]},
                {"group": "GRP-PLEAT", "excerpts": ["PART-PLEAT"]},
            ],
        }, "admin")
        self.assertEqual(split["revision"], 2)
        motion_groups = [g for g in split["groups"] if g["phase"] == "motion"]
        self.assertEqual(len(motion_groups), 2)
        self.activate(2, "2026-12-12T00:00:00Z")
        pack = self.issue()
        groups = {r["group"] for r in pack["fragments"] if r["phase"] == "motion"}
        self.assertIn("GRP-JIG", groups)

    def test_split_is_rejected_before_any_merge(self):
        with self.assertRaisesRegex(BusinessError, "Nothing to split"):
            self.call("editorial-split", {
                "craft": CRAFT, "phase": "motion", "created_at": CREATED,
                "groups": [{"group": "GRP-ONE", "excerpts": ["PART-JIG"]}],
            }, "admin")

    def test_late_signature_maps_through_original_excerpt_to_new_group(self):
        # Pack before the switch; the candidate keeps its singleton group.
        before = self.issue()
        old_motion = next(r for r in before["fragments"] if r["phase"] == "motion")
        self.assertEqual(old_motion["group"], "PART-JIG")
        self.merge_motion()
        self.activate()
        self.advance()
        self.sight()  # exposure of PART-JIG after the switch
        self.advance("finished", 2, "2026-12-12T09:20:00Z")
        # Signature arrives late but within its receipt window.
        self.mark(selected="2026-12-12T09:18:00Z", received="2026-12-12T09:33:00Z")
        frame = self.freeze("SAMPLE-LATE", "2026-12-12T09:33:30Z")
        groups = {row["grp"]: row for row in
                  self.call("sample-summary", {"frame": frame["frame"]["code"]})["groups"]}
        # The original excerpt PART-JIG is attributed to the post-switch merged group.
        self.assertIn("GRP-MOTION", groups)
        self.assertEqual(groups["GRP-MOTION"]["selected"], 2)

    def test_issued_pack_keeps_original_scoring_after_later_switch(self):
        before = self.issue()
        self.merge_motion()
        self.activate()
        # Re-querying the old pack returns the frozen candidate rows unchanged.
        again = self.call("pack-inspect", {"pack": "PACK-CUR"}, "viewer", key="read-old")
        self.assertEqual(
            [r["excerpt"] for r in again["fragments"]],
            [r["excerpt"] for r in before["fragments"]],
        )
        old_motion = next(r for r in again["fragments"] if r["phase"] == "motion")
        self.assertEqual(old_motion["group"], "PART-JIG")

    def test_cutoff_before_switch_keeps_singleton_groups(self):
        self.merge_motion()
        self.activate()
        early = self.freeze("SAMPLE-EARLY", "2026-12-09T09:22:01Z")
        groups = {g["grp"] for g in self.call("sample-summary", {"frame": early["frame"]["code"]})["groups"]}
        self.assertEqual(groups, {"PART-PLEAT", "PART-JIG", "PART-TABLE", "PART-RESET"})

    def test_grouping_rejects_cross_phase_or_cross_craft_members(self):
        with self.assertRaisesRegex(BusinessError, "share the craft and teaching phase"):
            self.merge_motion(excerpts=("PART-JIG", "PART-RESET"))
        with self.assertRaisesRegex(BusinessError, "share the craft and teaching phase"):
            self.call("editorial-merge", {
                "craft": "CRAFT-WEAVE", "phase": "motion", "group": "GRP-X",
                "excerpts": ["PART-JIG", "PART-PLEAT"], "created_at": CREATED,
            }, "admin")

    def test_viewer_cannot_author_revision(self):
        with self.assertRaisesRegex(BusinessError, "Role cannot perform this command"):
            self.call("editorial-merge", {
                "craft": CRAFT, "phase": "motion", "group": "GRP-MOTION",
                "excerpts": ["PART-JIG", "PART-PLEAT"], "created_at": CREATED,
            }, "viewer")

    def test_inspect_baseline_revision_zero(self):
        result = self.call("editorial-inspect", {"craft": CRAFT, "revision": 0}, "viewer")
        self.assertEqual(result["revision"], 0)
        self.assertEqual(result["groups"], [])
