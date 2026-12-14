"""Source channels and immutable prefixes are independent of build execution."""
import copy
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "controller"))
import release_contract as contract
import resolve_source


class BuildAttemptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="sai-build-policy-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def identity(self, software="abacus", track="release", **changes):
        values = dict(software=software, track=track, source_ref="v1", source_sha="a" * 40,
                      source_version="v1", recipe_sha256="b" * 64, target="4v100-avx512")
        values.update(changes)
        return contract.make_identity(**values)

    def test_all_software_development_always_builds_and_releases_only_once(self):
        for software in contract.SOFTWARE:
            for track in contract.TRACKS:
                with self.subTest(software=software, track=track):
                    identity = self.identity(software, track)
                    run = software + "-" + track
                    self.assertTrue(contract.claim_build(self.root, [identity], run)["build"])
                    result = contract.claim_build(self.root, [identity], run + "-again")
                    self.assertEqual(result["build"], track == "development")
                    if track != "development":
                        self.assertEqual(result["skipped"][0]["previous_run"], run)
                    self.assertNotIn("artifact", result)
                    self.assertNotIn("verified", result)

    def test_recipe_change_and_failed_attempt_do_not_rebuild_but_explicit_retry_does(self):
        identity = self.identity()
        contract.claim_build(self.root, [identity], "failed")
        receipt = self.root / "runs/failed/input/build-attempt.json"
        original = receipt.read_bytes()
        # There is deliberately no artifact, Slurm success or acceptance proof.
        changed = self.identity(recipe_sha256="c" * 64)
        self.assertFalse(contract.claim_build(self.root, [changed], "new-recipe")["build"])
        self.assertTrue(contract.claim_build(self.root, [changed], "explicit-retry", retry=True)["build"])
        self.assertEqual(receipt.read_bytes(), original)
        with self.assertRaisesRegex(ValueError, "already claimed"):
            contract.claim_build(self.root, [changed], "explicit-retry", retry=True)
        with self.assertRaisesRegex(ValueError, "boolean"):
            contract.claim_build(self.root, [changed], "bad-retry", retry="false")

    def test_new_sha_tag_channel_software_or_partition_is_independent(self):
        contract.claim_build(self.root, [self.identity()], "initial")
        for index, change in enumerate(({"source_sha": "d" * 40}, {"source_ref": "v2"},
                                        {"track": "prerelease"}, {"software": "cp2k"},
                                        {"target": "16v100-avx2"})):
            with self.subTest(change=change):
                self.assertTrue(contract.claim_build(self.root, [self.identity(**change)], "new-" + str(index))["build"])

    def test_existing_requests_count_even_when_failed_without_new_receipts(self):
        identity = self.identity()
        task = self.root / "runs/old-failed"
        task.mkdir(parents=True)
        (task / "request.json").write_text(json.dumps({"identity": identity}))
        result = contract.claim_build(self.root, [identity], "first-new-policy")
        self.assertFalse(result["build"])
        self.assertEqual(result["skipped"][0]["previous_run"], "old-failed")

    def test_other_software_history_does_not_require_registration(self):
        trial = dict(self.identity(), software="trial-solver")
        histories = (
            ("request.json", {"identity": trial}),
            ("request.json", {"delivery": {"identity": trial}}),
            ("request.json", {"delivery": {"identities": {"trial-solver": trial},
                "plan": {"triggers": [{"software": "trial-solver"}]}}}),
            ("input/build-attempt.json", {"schema": 1, "run_id": "trial", "build": True,
                                          "identities": [trial]}),
        )
        for relative, data in histories:
            with self.subTest(history=data), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                history = root / "runs/trial" / relative
                history.parent.mkdir(parents=True)
                history.write_text(json.dumps(data))
                identity = self.identity()
                result = contract.claim_build(root, [identity], "new")
                self.assertEqual(result["identities"], [identity])
                duplicate = contract.claim_build(root, [identity], "duplicate")
                self.assertEqual(duplicate["skipped"], [{"identity": identity, "previous_run": "new"}])
                with self.assertRaisesRegex(ValueError, "unregistered software"):
                    contract.claim_build(root, [trial], "unregistered-request")

    def test_mixed_history_and_batch_keep_deduplication_retry_and_resume(self):
        old = self.identity(layout_schema=1)
        current = self.identity("qe")
        trial = dict(self.identity(), software="trial-solver")
        legacy = self.root / "runs/legacy/request.json"
        legacy.parent.mkdir(parents=True)
        legacy.write_text(json.dumps({"delivery": {
            "identities": {"trial-solver": trial, "abacus": old},
            "plan": {"triggers": [{"software": "trial-solver"}, {"software": "abacus"}]}}}))
        receipt = self.root / "runs/mixed/input/build-attempt.json"
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({"schema": 1, "run_id": "mixed", "build": True,
                                       "identities": [trial, current]}))
        # Recipe/layout changes still do not retry an already attempted source.
        requested = [self.identity(recipe_sha256="c" * 64), current,
                     self.identity("cp2k"), self.identity("gpumd", "development")]
        result = contract.claim_build(self.root, requested, "batch")
        self.assertEqual(result["identities"], requested[2:])
        self.assertEqual(result["skipped"], [
            {"identity": requested[0], "previous_run": "legacy"},
            {"identity": current, "previous_run": "mixed"}])
        # A release-only partial claim can reattach to its frozen selection.
        release_only = [*requested[:2], self.identity("cp2k", target="16v100-avx2")]
        frozen = contract.claim_build(self.root, release_only, "frozen")
        self.assertEqual(frozen["identities"], release_only[2:])
        self.assertEqual(contract.claim_build(self.root, release_only, "frozen", resume=True), frozen)
        with self.assertRaisesRegex(ValueError, "frozen request"):
            contract.claim_build(self.root, [current], "frozen", resume=True)
        retry = contract.claim_build(self.root, requested, "retry", retry=True)
        self.assertEqual(retry["identities"], requested)
        self.assertEqual(retry["skipped"], [])
        self.assertEqual(contract.claim_build(self.root, requested, "retry", retry=True, resume=True), retry)

    def test_only_requested_software_history_is_identity_validated(self):
        history = self.root / "runs/other/request.json"
        history.parent.mkdir(parents=True)
        other = dict(self.identity("cp2k"), install_prefix="/external-layout/cp2k")
        history.write_text(json.dumps({"identity": other}))
        self.assertTrue(contract.claim_build(self.root, [self.identity()], "abacus")["build"])
        with self.assertRaisesRegex(ValueError, "canonical delivery contract"):
            contract.claim_build(self.root, [self.identity("cp2k")], "cp2k")
        for malformed in (None, {}, dict(other, software=None)):
            history.write_text(json.dumps({"identity": malformed}))
            with self.subTest(identity=malformed), self.assertRaises(ValueError):
                contract.claim_build(self.root, [self.identity("cp2k")], "malformed")

    def test_md_records_only_primary_not_companion_and_deduplicates_pair(self):
        primary, companion = self.identity("deepmd-kit", "prerelease"), self.identity("lammps")
        task = self.root / "runs/old-md"
        task.mkdir(parents=True)
        (task / "request.json").write_text(json.dumps({"delivery": {
            "identities": {"deepmd-kit": primary, "lammps": companion},
            "plan": {"triggers": [{"software": "deepmd-kit"}]}}}))
        result = contract.claim_build(self.root, [primary, companion], "pair")
        self.assertTrue(result["build"])
        self.assertEqual(result["identities"], [companion])
        self.assertEqual(result["skipped"][0]["identity"], primary)
        self.assertFalse(contract.claim_build(self.root, [primary, companion], "pair-again")["build"])

    def test_concurrent_release_claims_authorize_exactly_one_attempt(self):
        identity = self.identity()
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda index: contract.claim_build(self.root, [identity], "parallel-" + str(index)),
                                    range(6)))
        self.assertEqual(sum(result["build"] for result in results), 1)

    def test_standalone_md_requests_deduplicate_only_the_built_software(self):
        for software, dependency in (("lammps", "deepmd-kit"), ("deepmd-kit", "lammps")):
            with self.subTest(software=software), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                primary, companion = self.identity(software), self.identity(dependency)
                task = root / "runs/standalone"
                task.mkdir(parents=True)
                (task / "request.json").write_text(json.dumps({"delivery": {
                    "identity": primary, "deepmd_dependency": {"identity": companion}}}))
                result = contract.claim_build(root, [primary, companion], "next")
                self.assertEqual(result["identities"], [companion])
                self.assertEqual(result["skipped"][0]["previous_run"], "standalone")

    def test_corrupt_or_symlinked_history_is_not_treated_as_a_new_version(self):
        identity = self.identity()
        contract.claim_build(self.root, [identity], "first")
        receipt = self.root / "runs/first/input/build-attempt.json"
        receipt.write_text("not JSON")
        with self.assertRaises(ValueError):
            contract.claim_build(self.root, [identity], "corrupt")
        receipt.unlink()
        receipt.symlink_to(self.root / "absent")
        with self.assertRaisesRegex(ValueError, "symlinked"):
            contract.claim_build(self.root, [identity], "symlink")

    def test_malformed_receipts_and_existing_temporary_links_fail_without_overwrite(self):
        identity = self.identity()
        original = contract.claim_build(self.root, [identity], "first")
        receipt = self.root / "runs/first/input/build-attempt.json"
        for change in ({"schema": 99}, {"run_id": "wrong"}, {"identities": []}):
            receipt.write_text(json.dumps(dict(original, **change)))
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "invalid build attempt"):
                contract.claim_build(self.root, [identity], "bad")
        destination = self.root / "keep"
        destination.write_text("user contents")
        directory = self.root / "runs/temp/input"
        directory.mkdir(parents=True)
        (directory / "build-attempt.tmp").symlink_to(destination)
        with self.assertRaises(FileExistsError):
            contract.claim_build(self.root, [identity], "temp", retry=True)
        self.assertEqual(destination.read_text(), "user contents")


class IdentityTests(unittest.TestCase):
    def identity(self, **changes):
        values = dict(software="abacus", track="release", source_ref="v3.10.0",
                      source_sha="a" * 40, source_version="v3.10.0",
                      recipe_sha256="b" * 64, target="dsprhbm")
        values.update(changes)
        return contract.make_identity(**values)

    def test_manual_openmm_delivery_does_not_enter_daily_builds(self):
        import daily_plan
        import native_module
        self.assertNotIn('openmm', contract.SOFTWARE)
        self.assertNotIn('openmm', daily_plan.plan('all', 'release', '16v100-avx2'))
        with self.assertRaises(ValueError):
            daily_plan.plan('openmm')
        resolver = Mock()
        with self.assertRaises(ValueError):
            contract.resolve_tracks('openmm', resolver=resolver)
        resolver.assert_not_called()
        with self.assertRaises(ValueError):
            self.identity(software='openmm', target='16v100-avx2', track='development')
        selectors = set()
        for target in contract.GPU_TARGETS:
            identity = self.identity(software='openmm', target=target)
            self.assertEqual(contract.validate_identity(identity), identity)
            selectors.add(native_module.render_native_selector(identity))
        self.assertEqual(len(selectors), 1)
        for target in ('dsprhbm', 'a100'):
            with self.assertRaises(ValueError):
                self.identity(software='openmm', target=target)

    def test_all_software_have_exact_tracks_targets_and_real_partitions(self):
        profile = json.loads((ROOT / "profiles/software-tracking.json").read_text())
        self.assertEqual(profile["schema"], 1)
        self.assertEqual(profile["tracks"], list(contract.TRACKS))
        self.assertEqual(profile["partitions"], contract.PARTITIONS)
        self.assertEqual(set(profile["software"]), set(contract.SOFTWARE))
        for software, settings in contract.SOFTWARE.items():
            declared = profile["software"][software]
            self.assertEqual(declared["tracks"], list(contract.TRACKS))
            self.assertEqual(declared["targets"], list(settings["targets"]))
            for name in ("repository", "development_ref"):
                self.assertEqual(declared[name], settings[name])
            self.assertEqual(contract.allowed_partitions(software),
                             tuple(contract.PARTITIONS[t] for t in settings["targets"]))
            for target in settings["targets"]:
                identity = self.identity(software=software, target=target)
                self.assertEqual(identity["partition"], contract.PARTITIONS[target])
                self.assertTrue(identity["install_prefix"].endswith("/" + identity["partition"]))
                self.assertEqual(contract.validate_identity(identity), identity)
            if "dsprhbm" not in settings["targets"]:
                with self.assertRaises(ValueError):
                    self.identity(software=software)
        with self.assertRaises(ValueError):
            contract.allowed_partitions("unregistered")

    def test_prefix_separates_recipe_source_partition_and_all_three_tracks(self):
        base = self.identity()
        self.assertEqual(base["build_id"], "v3.10.0-g" + "a" * 12 + "-r" + "b" * 12)
        self.assertEqual(base["install_prefix"], "/opt/apps/abacus/abacus-release-" + base["build_id"] + "/DSPRHBM")
        variants = [base, self.identity(source_sha="c" * 40), self.identity(recipe_sha256="d" * 64),
                    self.identity(target="4v100-avx512"), self.identity(track="development"),
                    self.identity(track="prerelease")]
        self.assertEqual(len({item["install_prefix"] for item in variants}), len(variants))
        skylake = self.identity(target="8v100v0-avx512")
        self.assertEqual(skylake["cpu_arch"], "skylake-avx512")
        self.assertEqual(skylake["dependency_isa"], "avx2")
        self.assertEqual(skylake["cuda_arch"], "70")
        self.assertEqual(base["gpus"], 0)

    def test_normalization_truncation_and_literal_suffix_cannot_alias(self):
        first = self.identity(source_version="v/1")
        second = self.identity(source_version="v?1")
        third = self.identity(source_version=first["version_label"])
        self.assertEqual(len({entry["install_prefix"] for entry in (first, second, third)}), 3)
        for raw in ("../../v1;$(echo bad)", "v" * 1000, " ._v 1_.. "):
            identity = self.identity(source_version=raw)
            self.assertLessEqual(len(identity["version_label"]), 64)
            self.assertLessEqual(len(identity["build_id"]), contract.MAX_BUILD_ID)
            self.assertRegex(identity["version_label"], r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
            self.assertEqual(identity, self.identity(source_version=raw))
            self.assertEqual(len(Path(identity["install_prefix"]).parts), 6)
        self.assertNotEqual(self.identity(source_version="v" * 100 + "a")["install_prefix"],
                            self.identity(source_version="v" * 100 + "b")["install_prefix"])

    def test_invalid_names_hashes_and_target_aliases_are_rejected(self):
        cases = [dict(software="../abacus"), dict(track="latest-release"), dict(track="../release"),
                 dict(target="DSPRHBM"), dict(target="a100"), dict(target="4V100"),
                 dict(target="../4v100-avx512"), dict(source_sha="A" * 40),
                 dict(source_sha="a" * 39), dict(source_sha=None), dict(recipe_sha256="b" * 63),
                 dict(recipe_sha256="b" * 64 + "/tmp"), dict(source_ref="../develop"),
                 dict(source_ref="$(echo bad)"), dict(source_ref="refs//heads/master"),
                 dict(source_version="..."), dict(source_version="v1\ncommand"),
                 dict(source_version="v" * 1025)]
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.identity(**changes)

    def test_every_derived_identity_field_is_recomputed(self):
        original = self.identity()
        alterations = {
            "schema": (1, 3, True, 2.0), "install_prefix": ("/opt/software/abacus/release/forged/4V100",),
            "build_id": ("different",), "version_label": ("different",),
            "repository": ("attacker/repo",), "partition": ("4V100",),
            "cpu_arch": ("generic",), "dependency_isa": ("avx2",),
            "gpus": (1, False, 0.0), "cuda_arch": ("70",), "target": ("4v100-avx512",),
            "source_sha": ("c" * 40,), "recipe_sha256": ("d" * 64,),
            "track": ("prerelease",), "stack_digest": ("a" * 64,),
        }
        for name, values in alterations.items():
            for value in values:
                changed = dict(original, **{name: value})
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    contract.validate_identity(changed)
        for changed in ({}, dict(original, unknown="ignored"), None):
            with self.assertRaises(ValueError):
                contract.validate_identity(changed)
        self.assertIsNot(contract.validate_identity(original), original)

    def test_paired_stack_locks_both_sources_and_order_does_not_change_digest(self):
        pair = {"deepmd-kit": "a" * 40, "lammps": "c" * 40}
        common = dict(target="16v100-avx2", stack_sources=pair)
        deepmd = self.identity(software="deepmd-kit", **common)
        lammps = self.identity(software="lammps", source_sha="c" * 40, **common)
        self.assertEqual(deepmd["stack_digest"], lammps["stack_digest"])
        self.assertTrue(deepmd["build_id"].endswith("-s" + deepmd["stack_digest"][:12]))
        reversed_pair = dict(reversed(list(pair.items())))
        self.assertEqual(deepmd, self.identity(software="deepmd-kit", target="16v100-avx2",
                                              stack_sources=reversed_pair))
        new_pair = dict(pair, lammps="d" * 40)
        updated = self.identity(software="deepmd-kit", target="16v100-avx2", stack_sources=new_pair)
        self.assertNotEqual(deepmd["install_prefix"], updated["install_prefix"])
        self.assertEqual(deepmd["source_sha"], updated["source_sha"])
        self.assertEqual(contract.validate_identity(deepmd), deepmd)
        for bad in ({"deepmd-kit": "a" * 40}, dict(pair, gpumd="e" * 40),
                    dict(pair, lammps="short"), dict(pair, **{"deepmd-kit": "f" * 40})):
            with self.subTest(pair=bad), self.assertRaises(ValueError):
                self.identity(software="deepmd-kit", target="4v100-avx512", stack_sources=bad)
        with self.assertRaises(ValueError):
            self.identity(stack_sources=pair)
        changed = copy.deepcopy(deepmd)
        changed["stack_sources"]["lammps"] = "d" * 40
        with self.assertRaises(ValueError):
            contract.validate_identity(changed)


class ResolveTrackTests(unittest.TestCase):
    @staticmethod
    def result(sha, ref="v1", version="v1"):
        return {"sha": sha * 40, "ref": ref, "version": version}

    def test_live_branch_date_precedes_sha_in_all_software_build_names(self):
        for software, settings in contract.SOFTWARE.items():
            ref = settings["development_ref"]
            refs = "a" * 40 + "\trefs/heads/" + ref + "\n"
            identities = []
            for _ in range(2):
                with patch.object(resolve_source.subprocess, "check_output",
                                  side_effect=[refs, "2026-09-13T01:02:03Z"]):
                    row, = contract.resolve_tracks(software, ["development"], resolve_source.resolve)
                identity = contract.make_identity(software, row["track"], row["source_ref"],
                    row["source_sha"], row["source_version"], "b" * 64, "4v100-avx512")
                expected = ref + "-2026-09-13-g" + "a" * 12 + "-r" + "b" * 12
                self.assertEqual(identity["build_id"], expected)
                self.assertEqual(identity["install_prefix"],
                                 f"/opt/apps/{software}/{contract.APP_STEMS.get(software, software)}-development-{expected}/4V100")
                self.assertEqual(contract.validate_identity(identity), identity)
                identities.append(identity)
            self.assertEqual(identities[0], identities[1])

    def test_resolves_live_channels_and_preserves_track_when_shas_match(self):
        resolver = Mock(side_effect=[self.result("a", "develop"), self.result("b", "v2-rc1"),
                                     self.result("c", "v1"), self.result("d", "develop")])
        first = contract.resolve_tracks("abacus", contract.TRACKS, resolver)
        second = contract.resolve_tracks("abacus", ["development"], resolver)
        self.assertEqual([call.args for call in resolver.call_args_list], [
            ("deepmodeling/abacus-develop", ref) for ref in
            ("develop", "latest-prerelease", "latest-release", "develop")])
        self.assertEqual([row["track"] for row in first], list(contract.TRACKS))
        self.assertNotEqual(first[0]["source_sha"], second[0]["source_sha"])
        same = contract.resolve_tracks("cp2k", contract.TRACKS,
                                       Mock(return_value=self.result("a", "tag")))
        self.assertEqual(len({row["track"] for row in same}), 3)
        self.assertEqual(same[0]["requested_ref"], "master")

    def test_only_the_exact_obsolete_abacus_checkpoint_is_skipped(self):
        old = dict(ref='DCU', sha='e07f9d7213f51b72a9f77e7f832855d5d6cf9484', version='DCU')
        row, = contract.resolve_tracks('abacus', ['prerelease'], Mock(return_value=old))
        self.assertEqual(row['status'], 'skipped')
        self.assertIn('2022 DCU checkpoint', row['reason'])
        self.assertEqual(row['source_sha'], old['sha'])
        for software, track, source in (
                ('abacus', 'release', old), ('abacus', 'development', old),
                ('gpumd', 'prerelease', old),
                ('abacus', 'prerelease', dict(old, sha='a' * 40)),
                ('abacus', 'prerelease', dict(old, ref='v3.12.0-rc1'))):
            with self.subTest(software=software, track=track, source=source):
                row, = contract.resolve_tracks(software, [track], Mock(return_value=source))
                self.assertEqual(row['status'], 'resolved')

    def test_only_explicit_absence_skips_release_channels(self):
        for track in ("prerelease", "release"):
            message = "no latest-" + track + " available"
            resolver = Mock(side_effect=ValueError(message))
            row = contract.resolve_tracks("gpumd", [track], resolver)[0]
            self.assertEqual(row["status"], "skipped")
            self.assertEqual(row["reason"], message)
            self.assertNotIn("source_sha", row)
            self.assertEqual(resolver.call_count, 1)  # No release fallback for prerelease.
        for error in (subprocess.CalledProcessError(1, ["gh", "api"]), OSError("network down"),
                      ValueError("cannot resolve tag"), ValueError("invalid JSON")):
            with self.subTest(error=error), self.assertRaises(type(error)):
                contract.resolve_tracks("cp2k", ["prerelease"], Mock(side_effect=error))
        with self.assertRaises(ValueError):
            contract.resolve_tracks("cp2k", ["development"],
                                    Mock(side_effect=ValueError("no latest-release available")))

    def test_existing_resolver_chooses_release_kind_and_published_date_not_list_order(self):
        releases = [
            {"draft": False, "prerelease": False, "published_at": "2026-05-01", "tag_name": "v2"},
            {"draft": False, "prerelease": True, "published_at": "2026-08-01", "tag_name": "v3-rc1"},
            {"draft": False, "prerelease": False, "published_at": "2025-01-01", "tag_name": "v1"},
            {"draft": True, "prerelease": False, "published_at": "2027-01-01", "tag_name": "v4"},
        ]
        def output(argv, **kwargs):
            if argv[0] == "gh":
                return json.dumps(releases)
            ref = argv[-2].removeprefix("refs/tags/")
            sha = {"master": "a", "v2": "b", "v3-rc1": "c"}[ref] * 40
            return sha + "\trefs/tags/" + ref + "\n"
        with patch.object(resolve_source.subprocess, "check_output", side_effect=output):
            rows = contract.resolve_tracks("gpumd", contract.TRACKS, resolve_source.resolve)
        self.assertEqual([row["source_ref"] for row in rows], ["master", "v3-rc1", "v2"])
        self.assertEqual([row["source_sha"] for row in rows], [letter * 40 for letter in "acb"])

    def test_invalid_track_requests_and_resolver_results_are_rejected(self):
        resolver = Mock(return_value=self.result("a"))
        for tracks in ([], "release", ["release", "release"], ["latest-release"], None):
            with self.subTest(tracks=tracks), self.assertRaises(ValueError):
                contract.resolve_tracks("cp2k", tracks, resolver)
        self.assertEqual(resolver.call_count, 0)
        for result in ({"sha": "short", "ref": "v1", "version": "v1"}, {}, None):
            with self.subTest(result=result), self.assertRaises(ValueError):
                contract.resolve_tracks("lammps", ["release"], Mock(return_value=result))


if __name__ == "__main__":
    unittest.main()
