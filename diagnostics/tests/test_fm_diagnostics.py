import importlib.util
import json
import pathlib
import tempfile
import time
import unittest
import zipfile

MODULE = pathlib.Path(__file__).parents[1] / "fm_diagnostics.py"
spec = importlib.util.spec_from_file_location("fm_diagnostics", MODULE)
d = importlib.util.module_from_spec(spec); spec.loader.exec_module(d)

class DiagnosticsTest(unittest.TestCase):
    def test_canaries_and_export_scope(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td); directory = base / "logs"; out = base / "out"
            logger = d.Logger("extensiones", "1.2", "abcdef0123456", directory)
            canaries = []
            for event, schema in d.EVENTS.items():
                fields = {}
                for name, kind in schema.items():
                    secret = "canary-%s-%s-private" % (event.replace(".", "-"), name)
                    canaries.append(secret)
                    fields[name] = [secret] if kind == "names" else secret
                logger.emit(event, **fields, title="private-title-canary", path="/private/path/canary",
                            error="exception-content-canary")
            canaries.extend(["private-title-canary", "/private/path/canary", "exception-content-canary"])
            logger.flush()
            tampered = {"t": "2026-11-03T00:00:00Z", "c": "extensiones", "e": "relay.preflight",
                        "v": "1.2", "r": "abcdef0123456", "check": "model", "result": "fail",
                        "reason": "tampered-reason-canary"}
            with (directory / "events.jsonl").open("a") as stream:
                stream.write(json.dumps(tampered) + "\n")
            canaries.append("tampered-reason-canary")
            # Export discovers only documented XDG paths; redirect root for a synthetic fixture.
            old = d.root
            d.root = lambda component: directory if component == "extensiones" else base / "outside"
            try:
                (base / "outside").mkdir(); (base / "outside" / "events.jsonl").write_text(canaries[2])
                archive = d.export(["extensiones", "firstmate"], out)
                payload = zipfile.ZipFile(archive).read("events.jsonl").decode()
                self.assertTrue(all(secret not in payload for secret in canaries))
                self.assertIn("t-", payload)
                first_id = next(r["task"] for r in map(json.loads, payload.splitlines()) if "task" in r)
                second_archive = d.export(["extensiones"], base / "out-second")
                second_payload = zipfile.ZipFile(second_archive).read("events.jsonl").decode()
                second_id = next(r["task"] for r in map(json.loads, second_payload.splitlines()) if "task" in r)
                self.assertNotEqual(first_id, second_id)
            finally: d.root = old
            bad = base / "bad.zip"
            with zipfile.ZipFile(bad, "w") as z: z.writestr("events.jsonl", "not json\n")
            self.assertFalse(d._verify_zip(str(bad)))

    def test_export_covers_firstmate_and_deck_schemas(self):
        """Regla 21: the exporter is a superset of fm-diag.sh and the Deck schema."""
        firstmate = {
            "hook.run": {"hook": "pretool-cd", "harness": "claude", "role": "primary", "session": 7, "ms": 12, "rc": 0},
            "session.link": {"task": "live-0123456789abcdef", "harness": "codex", "result": "bound", "reason": "transcript-linked"},
            "context.relay": {"task": "live-0123456789abcdef", "result": "launched", "reason": "safe-point"},
            "session.stage": {"stage": "bootstrap", "ms": 5},
            "session.start": {"ms": 9, "rc": 0, "budget_s": 30, "source": "startup", "harness": "claude", "session": 3},
            "wake.ack": {"kind": "signal", "age_s": 4},
            "work.snapshot": {"caller": "fm_work.py", "ms": 3, "lock_ms": 0, "result": "ok", "tasks": 2},
            "worker.procs": {"task": "live-0123456789abcdef", "harness": "claude", "procs": 3, "zombies": 0, "rss_mb": 40},
        }
        deck = {
            "card.move": {"task": "live-0123456789abcdef", "from_column": "now", "to_column": "paused", "move_cause": "snapshot", "age": 3},
            "request.order": {"task": "live-0123456789abcdef", "cursor": "live-fedcba9876543210", "old_key": 1, "new_key": 2,
                              "old_position": 0, "new_position": 1, "old_group": "none", "new_group": "now",
                              "order_source": "fleet.entity:task.presentation", "age": 1, "old_x": 1, "new_y": 2},
            "card.render": {"duration_ms": 4, "age": 1},
            "anim.start": {"animation": "motion", "duration_ms": 200, "age": 1},
            "anim.end": {"animation": "motion", "duration_ms": 200, "age": 1},
            "anim.cancel": {"animation": "motion", "duration_ms": 20, "age": 1},
            "overlay.show": {"overlay": "focus", "visible_s": 0, "response": "none", "age": 1},
            "overlay.hide": {"overlay": "motion", "visible_s": 2, "response": "sent", "age": 1},
            "layout": {"width": 1440, "height": 900, "dpr": 2, "reduced": "no", "browser": "firefox", "age": 1},
            "reconcile.mismatch": {"task": "live-0123456789abcdef", "from_column": "now", "to_column": "done", "age": 1},
            "snapshot.read": {"tasks": 3, "duration_ms": 8, "underway": 1, "awaiting_closure": 0, "needs_you": 1, "done": 1, "projects_received": 2, "projects_shown": 2},
            "snapshot.error": {"cause": "timeout", "duration_ms": 9, "streak": 2},
            "snapshot.concurrent_difference": {"tasks_before": 1, "tasks_after": 2},
            "state.mismatch": {"worker_missing": 1, "awaiting_closure": 0},
            "board.start": {"cause": "ok"}, "board.stop": {"cause": "signal"}, "board.heartbeat": {},
            "ui.use": {"action": "export", "target": "diagnostics", "age": 1},
        }
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            def write(component, events, extra=()):
                folder = base / "home" / component; folder.mkdir(parents=True)
                lines = [dict(t="2026-11-19T00:00:%02d.000+00:00" % i, c=component, e=e, v="unknown", r="unknown", **f)
                         for i, (e, f) in enumerate(events.items())]
                (folder / "events.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines + list(extra)))
            leak = {"t": "2026-11-19T00:01:00.000+00:00", "c": "firstmate", "e": "session.link", "v": "unknown", "r": "unknown",
                    "task": "live-0123456789abcdef", "reason": "/private/path canary", "transcript": "/private/t.jsonl"}
            write("firstmate", firstmate, [leak]); write("deck", deck)
            old = d.root
            d.root = lambda component: base / "home" / component
            try:
                archive = d.export(["firstmate", "deck"], base / "out")
            finally: d.root = old
            payload = zipfile.ZipFile(archive).read("events.jsonl").decode()
            events = [json.loads(x) for x in payload.splitlines()]
            self.assertEqual({e["e"] for e in events if e["c"] == "firstmate"}, set(firstmate))
            self.assertEqual({e["e"] for e in events if e["c"] == "deck"}, set(deck))
            self.assertEqual(len(events), len(firstmate) + len(deck) + 1)  # leak keeps only its allowed fields
            self.assertNotIn("canary", payload); self.assertNotIn("\"transcript\"", payload); self.assertNotIn("private", payload)
            self.assertNotIn("live-0123456789abcdef", payload)
            self.assertEqual(events, sorted(events, key=lambda e: e["t"]))

    def test_rotation_and_cost(self):
        with tempfile.TemporaryDirectory() as td:
            logger = d.Logger("extensiones", "1", "abcdef0123456", td)
            target = pathlib.Path(td) / "events.jsonl"
            target.write_bytes(b"x" * (d.LIMIT - 100))
            logger.emit("snapshot.read", tasks=2)
            logger.flush()
            self.assertTrue((pathlib.Path(td) / "events.1.jsonl").exists())
            self.assertLessEqual(target.stat().st_size + (pathlib.Path(td) / "events.1.jsonl").stat().st_size, d.LIMIT)
            start = time.monotonic()
            for _ in range(10000): logger.emit("snapshot.read", tasks=3)
            logger.flush()
            elapsed = time.monotonic() - start
            print("10000 anonymized events: %.3fs" % elapsed)
            self.assertLess(elapsed, 10)

if __name__ == "__main__": unittest.main()
