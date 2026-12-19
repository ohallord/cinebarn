"""Encoder profiles (nvenc / qsv / vaapi / software): args, probing, selection."""
import json
import os
import shutil
import stat
import tempfile
import unittest
import unittest.mock

from media_manager.transcode import encoders
from media_manager.transcode.ffmpeg_args import build_encode_args
from media_manager.transcode.worker import WorkerConfig, Worker
from tests import test_transcode_worker as tw

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "transcode_nvenc_golden.json")

SHIM = """#!/bin/sh
# Fake ffmpeg: FAKE_LISTED = codecs shown by -encoders, FAKE_WORKING = codecs whose test encode succeeds.
echo "$@" >> "$FAKE_LOG"
case "$*" in
  *-encoders*) for c in $FAKE_LISTED; do echo " V....D $c  fake"; done; exit 0;;
esac
codec=""
prev=""
for a in "$@"; do
  if [ "$prev" = "-c:v" ]; then codec="$a"; fi
  prev="$a"
done
for c in $FAKE_WORKING; do
  if [ "$c" = "$codec" ]; then exit 0; fi
done
echo "${FAKE_ERR:-Cannot load libcuda / no device for $codec}" >&2
exit 1
"""


class FakeFfmpegBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mm_enc_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.ffmpeg = os.path.join(self.tmp, "ffmpeg")
        with open(self.ffmpeg, "w") as fh:
            fh.write(SHIM)
        os.chmod(self.ffmpeg, os.stat(self.ffmpeg).st_mode | stat.S_IEXEC)
        self.log = os.path.join(self.tmp, "calls.log")
        self.set_env(listed="", working="")

    def set_env(self, listed, working, err=None):
        saved = {k: os.environ.get(k) for k in ("FAKE_LISTED", "FAKE_WORKING", "FAKE_LOG", "FAKE_ERR")}
        os.environ.update(FAKE_LISTED=listed, FAKE_WORKING=working, FAKE_LOG=self.log)
        os.environ.pop("FAKE_ERR", None)
        if err:
            os.environ["FAKE_ERR"] = err

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as fh:
            return fh.read().splitlines()

    def detector(self, **kw):
        kw.setdefault("nvidia_check", lambda: False)  # no NVIDIA unless a test says so
        return encoders.EncoderDetector(ffmpeg=self.ffmpeg, **kw)


class TestGoldenNvencUnchanged(unittest.TestCase):
    def test_default_command_matches_pre_change_golden(self):
        with open(FIXTURE) as fh:
            cases = json.load(fh)
        self.assertGreaterEqual(len(cases), 6)
        for case in cases:
            with self.subTest(case["name"]):
                args = build_encode_args(case["probe"], case["plan"], "/in.src", "/out.mkv", **case["kwargs"])
                self.assertEqual(args, case["args"])

    def test_auto_selected_nvenc_builds_golden_command(self):
        with open(FIXTURE) as fh:
            case = json.load(fh)[0]
        profile = encoders.PROFILES["nvenc"]
        args = build_encode_args(case["probe"], case["plan"], "/in.src", "/out.mkv", encoder=profile.codec)
        self.assertEqual(args, case["args"])


class TestSelection(FakeFfmpegBase):
    def test_auto_picks_nvenc_when_listed_and_working(self):
        self.set_env("hevc_nvenc hevc_qsv libx265", "hevc_nvenc hevc_qsv libx265")
        sel = self.detector().select("auto")
        self.assertEqual(sel.profile.name, "nvenc")
        self.assertEqual(sel.profile.codec, "hevc_nvenc")
        self.assertEqual(sel.reason, "")

    def test_auto_falls_to_qsv_then_vaapi(self):
        self.set_env("hevc_nvenc hevc_qsv hevc_vaapi", "hevc_qsv hevc_vaapi")
        self.assertEqual(self.detector().select("auto").profile.name, "qsv")
        self.set_env("hevc_nvenc hevc_qsv hevc_vaapi", "hevc_vaapi")
        self.assertEqual(self.detector().select("auto").profile.name, "vaapi")

    def test_listed_but_test_encode_fails_is_not_chosen(self):
        self.set_env("hevc_nvenc hevc_vaapi", "hevc_vaapi")
        sel = self.detector().select("auto")
        self.assertEqual(sel.profile.name, "vaapi")
        self.assertIn("nvenc", sel.results)
        self.assertFalse(sel.results["nvenc"][0])

    def test_unlisted_encoder_is_never_test_encoded(self):
        self.set_env("hevc_vaapi", "hevc_nvenc hevc_vaapi")
        self.assertEqual(self.detector().select("auto").profile.name, "vaapi")
        self.assertFalse(any("hevc_nvenc" in c for c in self.calls()))

    def test_explicit_unavailable_encoder_skips_with_reason(self):
        self.set_env("hevc_nvenc libx265", "hevc_nvenc libx265")
        sel = self.detector().select("qsv")
        self.assertIsNone(sel.profile)
        self.assertIn("qsv", sel.reason)
        self.assertIn("not available", sel.reason)

    def test_explicit_does_not_fall_back_to_other_hardware(self):
        self.set_env("hevc_nvenc hevc_qsv", "hevc_nvenc")
        sel = self.detector().select("qsv")
        self.assertIsNone(sel.profile)
        self.assertIn("test encode failed", sel.reason)

    def test_software_never_chosen_by_auto(self):
        self.set_env("libx265", "libx265")
        sel = self.detector().select("auto")
        self.assertIsNone(sel.profile)
        self.assertIn("TRANSCODE_ENCODER=software", sel.reason)
        self.assertFalse(any("libx265" in c and "-encoders" not in c for c in self.calls()))

    def test_software_chosen_when_explicit(self):
        self.set_env("libx265", "libx265")
        self.assertEqual(self.detector().select("software").profile.codec, "libx265")

    def test_nothing_works_reports_every_attempt(self):
        sel = self.detector().select("auto")
        self.assertIsNone(sel.profile)
        for name in ("nvenc", "qsv", "vaapi"):
            self.assertIn(name, sel.reason)

    def test_missing_ffmpeg_binary(self):
        sel = encoders.EncoderDetector(ffmpeg=os.path.join(self.tmp, "nope")).select("auto")
        self.assertIsNone(sel.profile)
        self.assertIn("ffmpeg", sel.reason)

    def test_unknown_name_is_rejected(self):
        sel = self.detector().select("bogus")
        self.assertIsNone(sel.profile)
        self.assertIn("Unknown", sel.reason)

    def test_vaapi_test_encode_uses_configured_device(self):
        self.set_env("hevc_vaapi", "hevc_vaapi")
        self.detector(vaapi_device="/dev/dri/renderD129").select("vaapi")
        self.assertTrue(any("/dev/dri/renderD129" in c for c in self.calls()))

    def test_results_are_cached_with_ttl(self):
        self.set_env("hevc_nvenc", "hevc_nvenc")
        now = {"t": 0.0}
        det = self.detector(clock=lambda: now["t"], ok_ttl=600, fail_ttl=60)
        det.select("auto")
        n = len(self.calls())
        det.select("auto")
        self.assertEqual(len(self.calls()), n)
        now["t"] = 601
        det.select("auto")
        self.assertGreater(len(self.calls()), n)

    def test_failures_are_retried_sooner_than_successes(self):
        now = {"t": 0.0}
        det = self.detector(clock=lambda: now["t"], ok_ttl=600, fail_ttl=60)
        self.assertIsNone(det.select("auto").profile)
        self.set_env("hevc_nvenc", "hevc_nvenc")
        now["t"] = 30
        self.assertIsNone(det.select("auto").profile)   # still cached
        now["t"] = 61
        self.assertEqual(det.select("auto").profile.name, "nvenc")

    def test_invalidate_forces_reprobe(self):
        self.set_env("hevc_nvenc", "hevc_nvenc")
        det = self.detector()
        det.select("auto")
        n = len(self.calls())
        det.invalidate()
        det.select("auto")
        self.assertGreater(len(self.calls()), n)


BUSY = "[hevc_nvenc] OpenEncodeSessionEx failed: out of memory (10)"
ALL = "hevc_nvenc hevc_qsv hevc_vaapi"


class TestNvidiaHostNeverDowngrades(FakeFfmpegBase):
    def test_nvenc_probe_failure_on_nvidia_host_waits_instead_of_switching(self):
        self.set_env(ALL, "hevc_qsv hevc_vaapi", err=BUSY)
        sel = self.detector(nvidia_check=lambda: True).select("auto")
        self.assertIsNone(sel.profile)
        self.assertIn("OpenEncodeSessionEx failed", sel.reason)
        self.assertIn("TRANSCODE_ENCODER", sel.reason)
        self.assertFalse(any("hevc_qsv" in c or "hevc_vaapi" in c for c in self.calls() if "-encoders" not in c))

    def test_no_nvidia_falls_through_to_qsv(self):
        self.set_env(ALL, "hevc_qsv hevc_vaapi", err=BUSY)
        self.assertEqual(self.detector().select("auto").profile.name, "qsv")

    def test_explicit_qsv_on_nvidia_host_uses_qsv(self):
        self.set_env(ALL, "hevc_nvenc hevc_qsv")
        sel = self.detector(nvidia_check=lambda: True).select("qsv")
        self.assertEqual(sel.profile.name, "qsv")
        self.assertFalse(any("-c:v hevc_nvenc" in c for c in self.calls()))

    def test_nvidia_detection_by_smi_or_device_node(self):
        det = encoders.EncoderDetector(ffmpeg=self.ffmpeg, nvidia_smi="definitely-not-installed-smi")
        with unittest.mock.patch.object(encoders.glob, "glob", return_value=[]):
            self.assertFalse(det.nvidia_present())
        with unittest.mock.patch.object(encoders.glob, "glob", return_value=["/dev/nvidia0"]):
            self.assertTrue(det.nvidia_present())
        det = encoders.EncoderDetector(ffmpeg=self.ffmpeg, nvidia_smi=self.ffmpeg)  # exists on PATH-less abs path
        self.assertTrue(det.nvidia_present())


class TestNoFlapping(FakeFfmpegBase):
    def run_checks(self, nvidia):
        self.set_env("hevc_qsv hevc_vaapi hevc_nvenc", "hevc_qsv hevc_vaapi")
        now = {"t": 0.0}
        det = self.detector(clock=lambda: now["t"], ok_ttl=600, fail_ttl=60, fail_threshold=3,
                            nvidia_check=lambda: False)
        self.assertEqual(det.select("auto").profile.name, "qsv")
        self.set_env("hevc_qsv hevc_vaapi hevc_nvenc", "hevc_vaapi")  # qsv breaks
        out = []
        for _ in range(3):
            now["t"] += 700
            sel = det.select("auto")
            out.append(sel.profile.name if sel.profile else None)
        return out

    def test_keeps_encoder_until_n_consecutive_failures_then_switches(self):
        self.assertEqual(self.run_checks(False), ["qsv", "qsv", "vaapi"])

    def test_nvidia_host_pauses_instead_of_switching(self):
        self.set_env(ALL, "hevc_nvenc")
        now = {"t": 0.0}
        det = self.detector(clock=lambda: now["t"], fail_threshold=2, nvidia_check=lambda: True)
        self.assertEqual(det.select("auto").profile.name, "nvenc")
        self.set_env(ALL, "hevc_vaapi", err=BUSY)
        out = []
        for _ in range(3):
            now["t"] += 700
            sel = det.select("auto")
            out.append(sel.profile.name if sel.profile else None)
        self.assertEqual(out, ["nvenc", None, None])
        self.set_env(ALL, "hevc_nvenc")
        now["t"] += 700
        self.assertEqual(det.select("auto").profile.name, "nvenc")  # recovers

    def test_selection_changes_are_logged_at_warning(self):
        self.set_env("hevc_qsv", "hevc_qsv")
        det = self.detector()
        with self.assertLogs("media_manager.transcode.encoders", level="WARNING") as logs:
            det.select("auto")
            det.select("auto")
        self.assertEqual(len(logs.output), 1)
        self.assertIn("qsv", logs.output[0])

    def test_probe_time_is_bounded(self):
        self.set_env(ALL, ALL)
        now = {"t": 0.0}

        def clock():
            now["t"] += 50
            return now["t"]
        det = self.detector(clock=clock, budget=60)
        sel = det.select("auto")
        self.assertIsNone(sel.profile)
        self.assertIn("budget", sel.reason)


class TestWorkerWithRealDetector(tw.WorkerTestBase, FakeFfmpegBase):
    def setUp(self):
        FakeFfmpegBase.setUp(self)
        tw.WorkerTestBase.setUp(self)

    def worker(self, client, nvidia, requested="auto", **cfg):
        det = self.detector(nvidia_check=lambda: nvidia)
        return Worker(self.cfg(encoder=requested, ffmpeg=self.ffmpeg, **cfg), client, sleep=lambda s: None,
                      network_check=lambda p: False, encoder_probe=det.select, gpu_health=lambda: None)

    def beats(self, client):
        details = []
        client.heartbeat = lambda detail=None: details.append(detail) or {"pause": False}
        return details

    def test_nvidia_host_with_busy_nvenc_does_not_claim_or_downgrade(self):
        self.set_env(ALL, "hevc_qsv hevc_vaapi", err=BUSY)
        client = tw.FakeClient(claims=[{"job": {"id": "j"}, "settings": {}}])
        details = self.beats(client)
        w = self.worker(client, nvidia=True)
        with self.assertLogs("media_manager.transcode.worker", level="WARNING") as logs:
            self.assertEqual(w.run_forever(once=True), "no_encoder")
        self.assertNotIn(("claim",), client.calls)
        self.assertIsNone(details[-1]["encoder"])
        self.assertIn("OpenEncodeSessionEx", details[-1]["encoder_error"])
        self.assertTrue(any("busy" in m.lower() for m in logs.output))
        self.assertFalse(any("hevc_qsv" in c for c in self.calls() if "-encoders" not in c))

    def test_no_nvidia_uses_qsv(self):
        self.set_env(ALL, "hevc_qsv")
        client = tw.FakeClient()
        details = self.beats(client)
        self.worker(client, nvidia=False).run_forever(once=True)
        self.assertEqual((details[-1]["encoder"], details[-1]["encoder_profile"]), ("hevc_qsv", "qsv"))

    def test_explicit_qsv_on_nvidia_host(self):
        self.set_env(ALL, ALL)
        client = tw.FakeClient()
        details = self.beats(client)
        self.worker(client, nvidia=True, requested="qsv").run_forever(once=True)
        self.assertEqual(details[-1]["encoder_profile"], "qsv")

    def test_unset_env_on_nvidia_host_is_the_old_nvenc_behaviour(self):
        self.set_env(ALL, ALL)
        cfg = WorkerConfig.from_env({"TRANSCODE_API_URL": "http://a", "TRANSCODE_WORKER_TOKEN": "t",
                                     "TRANSCODE_SCRATCH_DIR": self.scratch})
        self.assertEqual(cfg.encoder, "auto")
        client = tw.FakeClient()
        details = self.beats(client)
        w = self.worker(client, nvidia=True)
        self.assertEqual(w.run_forever(once=True), "idle")
        self.assertEqual((details[-1]["encoder"], details[-1]["encoder_profile"]), ("hevc_nvenc", "nvenc"))
        proc = tw.FakeProc(ticks=1)
        with unittest.mock.patch.object(tw.worker_mod.runner, "FfmpegProcess", proc):
            w._run_encode({"id": "j"}, tw.PROBE, tw.PLAN, "/in", "/out", force_sw=False)
        self.assertEqual(proc.args, build_encode_args(tw.PROBE, tw.PLAN, "/in", "/out", ffmpeg=self.ffmpeg))
        self.assertIn("-hwaccel", proc.args)

    def test_no_probe_while_admin_paused_and_first_beat_precedes_probe(self):
        self.set_env(ALL, ALL)
        order = []
        client = tw.FakeClient(pause=True)
        client.heartbeat = lambda detail=None: order.append("beat") or {"pause": True, "reason": "paused"}
        det = self.detector(nvidia_check=lambda: True)

        def probe(requested):
            order.append("probe")
            return det.select(requested)
        w = Worker(self.cfg(encoder="auto", ffmpeg=self.ffmpeg), client, sleep=lambda s: None,
                   network_check=lambda p: False, encoder_probe=probe, gpu_health=lambda: None)
        self.assertEqual(w.run_forever(once=True), "paused")
        self.assertNotIn("probe", order)
        self.assertEqual(self.calls(), [])

    def test_first_heartbeat_comes_before_the_first_probe(self):
        order = []
        client = tw.FakeClient()
        client.heartbeat = lambda detail=None: order.append("beat") or {"pause": False}
        w = self.make_worker(client, encoder_probe=lambda r: order.append("probe") or tw.fake_selection(r))
        w.run_forever(once=True)
        self.assertEqual(order[:2], ["beat", "probe"])

    def test_software_threads_only_when_explicit(self):
        self.set_env("libx265", "libx265")
        w = self.worker(tw.FakeClient(), nvidia=False, requested="software", software_threads=3)
        w.run_forever(once=True)
        proc = tw.FakeProc(ticks=1)
        with unittest.mock.patch.object(tw.worker_mod.runner, "FfmpegProcess", proc):
            w._run_encode({"id": "j"}, tw.PROBE, tw.PLAN, "/in", "/out", force_sw=False)
        i = proc.args.index("-threads")
        self.assertEqual(proc.args[i + 1], "3")
        self.assertEqual(w._threads(), 3)
        w.cfg.software_threads = 0
        self.assertGreaterEqual(w._threads(), 1)
        w.cfg.encoder = "auto"
        self.assertIsNone(w._threads())

    def test_threads_option_in_args_and_env(self):
        args = build_encode_args(PROBE, dict(PLAN, decode="sw"), "/i", "/o", encoder="libx265", threads=2)
        self.assertEqual(after(args, "-threads"), "2")
        self.assertNotIn("-threads", build_encode_args(PROBE, PLAN, "/i", "/o", encoder="hevc_nvenc", threads=2))
        env = {"TRANSCODE_API_URL": "http://a", "TRANSCODE_WORKER_TOKEN": "t", "TRANSCODE_SCRATCH_DIR": "/s",
               "TRANSCODE_SOFTWARE_THREADS": "4"}
        self.assertEqual(WorkerConfig.from_env(env).software_threads, 4)


class TestResolveName(unittest.TestCase):
    def test_aliases(self):
        r = encoders.resolve_name
        self.assertEqual(r("auto"), "auto")
        self.assertEqual(r(""), "auto")
        self.assertEqual(r(None), "auto")
        self.assertEqual(r("NVENC"), "nvenc")
        self.assertEqual(r("hevc_nvenc"), "nvenc")   # the old default value
        self.assertEqual(r("libx265"), "software")   # the old CPU value
        self.assertEqual(r("hevc_qsv"), "qsv")
        self.assertEqual(r("hevc_vaapi"), "vaapi")
        self.assertIsNone(r("bogus"))


PROBE = {"format": {"format_name": "matroska,webm", "duration": "100"},
         "streams": [{"index": 0, "codec_type": "video", "codec_name": "h264"},
                     {"index": 1, "codec_type": "audio", "codec_name": "ac3"}]}
PLAN = {"cq": 23, "preset": "p7", "multipass": "fullres", "ten_bit": True, "scale_width": None,
        "decode": "cuda", "deinterlace": False, "max_video_bps": 8_000_000}


def build(codec, **kw):
    plan = dict(PLAN, **kw.pop("plan", {}))
    return build_encode_args(PROBE, plan, "/in.mkv", "/out.mkv", encoder=codec, **kw)


def after(args, flag):
    return args[args.index(flag) + 1]


class TestProfileArgs(unittest.TestCase):
    def test_qsv_hw_pipeline(self):
        args = build("hevc_qsv")
        self.assertEqual(after(args, "-c:v"), "hevc_qsv")
        self.assertEqual(after(args, "-hwaccel"), "qsv")
        self.assertEqual(after(args, "-hwaccel_output_format"), "qsv")
        self.assertEqual(after(args, "-global_quality"), "23")
        self.assertEqual(after(args, "-profile:v"), "main10")
        self.assertIn("vpp_qsv", after(args, "-vf"))
        self.assertIn("format=p010le", after(args, "-vf"))
        self.assertNotIn("hevc_nvenc", args)
        self.assertNotIn("-cq", args)
        self.assertEqual(after(args, "-maxrate"), "8000000")

    def test_qsv_sw_decode_uploads_frames(self):
        args = build("hevc_qsv", plan={"decode": "sw", "ten_bit": False, "scale_width": 1280, "deinterlace": True})
        self.assertIn("-init_hw_device", args)
        self.assertIn("qsv=hw", args)
        self.assertEqual(after(args, "-filter_hw_device"), "hw")
        vf = after(args, "-vf")
        self.assertIn("bwdif", vf)
        self.assertIn("scale=1280:-2", vf)
        self.assertTrue(vf.endswith("format=nv12,hwupload=extra_hw_frames=64"))
        self.assertEqual(after(args, "-profile:v"), "main")
        self.assertNotIn("-hwaccel", args)

    def test_qsv_force_sw_decode(self):
        args = build("hevc_qsv", force_sw_decode=True)
        self.assertNotIn("-hwaccel", args)
        self.assertIn("hwupload", after(args, "-vf"))

    def test_vaapi_hw_pipeline_uses_device(self):
        args = build("hevc_vaapi", vaapi_device="/dev/dri/renderD129")
        self.assertEqual(after(args, "-c:v"), "hevc_vaapi")
        self.assertEqual(after(args, "-hwaccel"), "vaapi")
        self.assertEqual(after(args, "-hwaccel_device"), "/dev/dri/renderD129")
        self.assertEqual(after(args, "-hwaccel_output_format"), "vaapi")
        self.assertEqual(after(args, "-rc_mode"), "CQP")
        self.assertEqual(after(args, "-qp"), "23")
        self.assertIn("scale_vaapi=format=p010", after(args, "-vf"))
        self.assertEqual(after(args, "-profile:v"), "main10")

    def test_vaapi_hw_scale_and_deinterlace(self):
        vf = after(build("hevc_vaapi", plan={"scale_width": 1920, "deinterlace": True, "ten_bit": False}), "-vf")
        self.assertEqual(vf, "deinterlace_vaapi=rate=frame,scale_vaapi=w=1920:h=-2:format=nv12")

    def test_vaapi_sw_decode_hwuploads(self):
        args = build("hevc_vaapi", plan={"decode": "sw"})
        self.assertEqual(after(args, "-vaapi_device"), encoders.DEFAULT_VAAPI_DEVICE)
        self.assertEqual(encoders.DEFAULT_VAAPI_DEVICE, "/dev/dri/renderD128")
        self.assertTrue(after(args, "-vf").endswith("format=p010le,hwupload"))
        self.assertNotIn("-hwaccel", args)

    def test_software_uses_crf_from_quality(self):
        args = build("libx265")
        self.assertEqual(after(args, "-c:v"), "libx265")
        self.assertEqual(after(args, "-crf"), "23")
        self.assertNotIn("-hwaccel", args)

    def test_audio_subtitle_copy_and_stale_tags_preserved_everywhere(self):
        for codec in ("hevc_nvenc", "hevc_qsv", "hevc_vaapi", "libx265"):
            with self.subTest(codec):
                args = build(codec)
                self.assertEqual(after(args, "-c"), "copy")
                self.assertIn("-map_chapters", args)
                self.assertIn("BPS=", args)
                self.assertEqual(args[-3:], ["-f", "matroska", "/out.mkv"][-3:])

    def test_probe_args_per_profile(self):
        p = encoders.PROFILES
        self.assertIn("hevc_nvenc", p["nvenc"].probe_args("ff", "/dev/x"))
        q = p["qsv"].probe_args("ff", "/dev/x")
        self.assertIn("hevc_qsv", q)
        self.assertIn("hwupload=extra_hw_frames=64", " ".join(q))
        v = p["vaapi"].probe_args("ff", "/dev/dri/renderD130")
        self.assertIn("/dev/dri/renderD130", v)
        self.assertIn("hevc_vaapi", v)
        s = p["software"].probe_args("ff", "/dev/x")
        self.assertIn("libx265", s)
        for name in p:
            self.assertIn("lavfi", p[name].probe_args("ff", "/dev/x"))
            self.assertTrue(any(a.startswith("testsrc") for a in p[name].probe_args("ff", "/dev/x")))


class TestQualityMapping(unittest.TestCase):
    def test_documented_mapping(self):
        self.assertEqual(encoders.quality_value("nvenc", 22), 22)
        self.assertEqual(encoders.quality_value("qsv", 22), 22)
        self.assertEqual(encoders.quality_value("vaapi", 22), 22)
        self.assertEqual(encoders.quality_value("software", 22), 22)
        self.assertEqual(encoders.quality_value("qsv", 99), 51)
        self.assertEqual(encoders.quality_value("qsv", 0), 1)


if __name__ == "__main__":
    unittest.main()
