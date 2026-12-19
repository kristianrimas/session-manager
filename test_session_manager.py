import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from session_manager import CODEX_CLI_MISSING, SessionManagerApp

GONE = "11111111-1111-1111-1111-111111111111"
KEPT = "22222222-2222-2222-2222-222222222222"


def history_line(session_id, paste_hash=None):
    pastes = {"1": {"id": 1, "type": "text", "contentHash": paste_hash}} if paste_hash else {}
    entry = {"display": "prompt", "pastedContents": pastes, "timestamp": 1, "sessionId": session_id}
    return json.dumps(entry).encode("utf-8") + b"\r\n"


class SessionTraceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        # Skip __init__ so no Tk window opens; only the paths these methods read are set.
        self.app = SessionManagerApp.__new__(SessionManagerApp)
        self.app.session_trace_paths = [self.home / n for n in ("file-history", "session-env", "uploads")]
        self.app.prompt_history_path = self.home / "history.jsonl"
        self.app.paste_cache_path = self.home / "paste-cache"
        self.app.paste_cache_path.mkdir()

    def test_removes_only_the_deleted_sessions_trace_folders(self):
        for parent in self.app.session_trace_paths:
            (parent / GONE).mkdir(parents=True)
            (parent / GONE / "data").write_text("x")
            (parent / KEPT).mkdir()
        errors = []

        removed = self.app._remove_session_traces(GONE, errors)

        self.assertEqual((removed, errors), (3, []))
        for parent in self.app.session_trace_paths:
            self.assertFalse((parent / GONE).exists())
            self.assertTrue((parent / KEPT).is_dir())

    def test_scratchpad_is_found_under_a_hash_named_project_folder(self):
        self.app.scratchpad_path = self.home / "scratch"
        project = self.app.scratchpad_path / "5447105475f88856"
        (project / GONE / "images").mkdir(parents=True)
        (project / KEPT).mkdir()
        errors = []

        removed = self.app._remove_scratchpad(GONE, errors)

        self.assertEqual((removed, errors), (True, []))
        self.assertFalse((project / GONE).exists())
        self.assertTrue((project / KEPT).is_dir())

    def write_transcript(self, session_id, *lines):
        path = self.app.claude_projects_path / "C--proj" / f"{session_id}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        return path

    def test_deleting_a_resumed_conversation_orphans_only_the_ids_nothing_else_continues(self):
        earlier, shared, still_open, quoted = (f"{n}{n}{n}{n}{n}{n}{n}{n}-3333-3333-3333-333333333333" for n in "abcd")
        self.app.claude_projects_path = self.home / "projects"
        self.app._open_session_ids = lambda: {still_open}
        deleted = self.write_transcript(
            GONE,
            *({"type": "user", "sessionId": sid} for sid in (earlier, shared, still_open, GONE)),
            {"type": "user", "sessionId": GONE, "message": json.dumps({"sessionId": quoted})},
        )
        self.write_transcript(KEPT, {"type": "user", "sessionId": shared}, {"type": "user", "sessionId": KEPT})

        mentioned = self.app._session_ids_in(deleted)
        deleted.unlink()

        self.assertEqual(mentioned, {earlier, shared, still_open, GONE})
        self.assertEqual(self.app._orphaned_by_deletion(mentioned, {GONE}), {earlier})

    def test_nothing_is_orphaned_when_the_open_windows_cannot_be_read(self):
        self.app.claude_projects_path = self.home / "projects"
        self.app._open_session_ids = lambda: None

        self.assertEqual(self.app._orphaned_by_deletion({"aaaaaaaa-3333-3333-3333-333333333333"}, {GONE}), set())

    def write_config(self):
        self.app.claude_config_path = self.home / ".claude.json"
        self.app.claude_backups_path = self.home / "backups"
        config = {
            "oauthAccount": {"kept": "é"},
            "projects": {
                "C:/a": {"allowedTools": [], "lastGracefulShutdown": True, "lastSessionId": GONE, "lastCost": 1.5},
                "C:/b": {"lastSessionId": KEPT, "lastCost": 2},
                "C:/c": {"allowedTools": [], "lastSessionId": self.DELETED_EARLIER, "lastCost": 3},
                "C:/d": {"lastSessionId": self.OPEN, "lastCost": 4},
                "C:/e": {"lastCost": 5},
            },
        }
        self.app.claude_config_path.write_bytes(json.dumps(config, indent=2, ensure_ascii=False).encode("utf-8"))
        # KEPT still has a transcript, and OPEN is a window that has not written one yet.
        self.app._known_session_ids = lambda: {KEPT}
        self.app._open_session_ids = lambda: {self.OPEN}
        return config

    DELETED_EARLIER = "eeeeeeee-3333-3333-3333-333333333333"
    OPEN = "ffffffff-3333-3333-3333-333333333333"

    def saved_config(self):
        return json.loads(self.app.claude_config_path.read_text(encoding="utf-8"))

    def test_last_session_record_is_dropped_for_every_project_whose_last_session_is_gone(self):
        config = self.write_config()
        errors = []

        result = self.app._scrub_last_session({GONE}, errors)

        self.assertEqual((result, errors), ((2, 0), []))
        config["projects"]["C:/a"] = {"allowedTools": [], "lastGracefulShutdown": True}
        config["projects"]["C:/c"] = {"allowedTools": []}
        self.assertEqual(self.saved_config(), config)
        self.assertEqual(list(self.home.glob(".claude.json.*")), [])

    def test_with_no_transcripts_to_compare_only_the_deleted_session_counts(self):
        config = self.write_config()
        self.app._known_session_ids = lambda: set()

        self.assertEqual(self.app._scrub_last_session({GONE}, []), (1, 0))

        config["projects"]["C:/a"] = {"allowedTools": [], "lastGracefulShutdown": True}
        self.assertEqual(self.saved_config(), config)

    def test_config_is_left_alone_when_the_open_windows_cannot_be_read(self):
        self.write_config()
        before = self.app.claude_config_path.read_bytes()
        self.app._open_session_ids = lambda: None

        self.assertEqual(self.app._scrub_last_session({GONE}, []), (0, 3))
        self.assertEqual(self.app.claude_config_path.read_bytes(), before)

    def test_a_write_by_claude_code_since_the_read_is_not_overwritten(self):
        self.write_config()
        newer = self.app.claude_config_path.read_bytes() + b"\n"

        def claude_code_writes_meanwhile():
            self.app.claude_config_path.write_bytes(newer)
            return {KEPT}

        self.app._known_session_ids = claude_code_writes_meanwhile

        self.assertEqual(self.app._scrub_last_session({GONE}, []), (0, 2))
        self.assertEqual(self.app.claude_config_path.read_bytes(), newer)
        self.assertEqual(list(self.home.glob(".claude.json.*")), [])

    def test_backups_of_the_config_lose_the_same_records_and_keep_their_time(self):
        config = self.write_config()
        self.app.claude_backups_path.mkdir()
        stale = self.app.claude_backups_path / ".claude.json.backup.1"
        stale.write_bytes(self.app.claude_config_path.read_bytes())
        os.utime(stale, ns=(10**18, 10**18))
        clean = self.app.claude_backups_path / ".claude.json.backup.2"
        clean.write_bytes(b'{"projects": {"C:/b": {"lastSessionId": "%s"}}}' % KEPT.encode())
        errors = []

        self.app._scrub_last_session({GONE}, errors)

        config["projects"]["C:/a"] = {"allowedTools": [], "lastGracefulShutdown": True}
        config["projects"]["C:/c"] = {"allowedTools": []}
        self.assertEqual(errors, [])
        self.assertEqual(json.loads(stale.read_text(encoding="utf-8")), config)
        self.assertEqual(stale.stat().st_mtime_ns, 10**18)
        self.assertEqual(clean.read_bytes(), b'{"projects": {"C:/b": {"lastSessionId": "%s"}}}' % KEPT.encode())
        self.assertEqual(sorted(p.name for p in self.app.claude_backups_path.iterdir()), [stale.name, clean.name])

    def test_clearing_session_records_covers_empty_folders_and_the_config_and_reports_it(self):
        self.write_config()
        self.app.claude_projects_path = self.home / "projects"
        (self.app.claude_projects_path / "C--emptied").mkdir(parents=True)
        errors = []

        note = self.app._clear_session_records(set(), errors)

        self.assertEqual(errors, [])
        self.assertIn("2 project(s)", note)
        self.assertEqual(list(self.app.claude_projects_path.iterdir()), [])
        self.assertNotIn("lastSessionId", self.saved_config()["projects"]["C:/c"])

    def test_only_project_folders_holding_nothing_are_removed(self):
        self.app.claude_projects_path = self.home / "projects"
        self.write_transcript(KEPT, {"type": "user", "sessionId": KEPT})
        (self.app.claude_projects_path / "C--emptied").mkdir()
        (self.app.claude_projects_path / "C--with-memory" / "memory").mkdir(parents=True)
        (self.app.claude_projects_path / "C--with-memory" / "memory" / "MEMORY.md").write_text("x")
        (self.app.claude_projects_path / "stray.txt").write_text("x")

        self.app._remove_empty_project_folders()

        left = sorted(p.name for p in self.app.claude_projects_path.iterdir())
        self.assertEqual(left, ["C--proj", "C--with-memory", "stray.txt"])

    def test_non_uuid_name_never_removes_the_trace_folder_itself(self):
        for parent in self.app.session_trace_paths:
            parent.mkdir()

        self.assertEqual(self.app._remove_session_traces(".", []), 0)
        for parent in self.app.session_trace_paths:
            self.assertTrue(parent.is_dir())

    def test_purge_drops_session_prompts_and_unshared_pastes(self):
        kept_lines = [history_line(KEPT, "bbbb"), b"not json\r\n", history_line(KEPT)]
        self.app.prompt_history_path.write_bytes(
            history_line(GONE, "aaaa") + kept_lines[0] + history_line(GONE, "bbbb") + b"".join(kept_lines[1:])
        )
        (self.app.paste_cache_path / "aaaa.txt").write_text("only the deleted session pasted this")
        (self.app.paste_cache_path / "bbbb.txt").write_text("both sessions pasted this")
        errors = []

        removed = self.app._purge_prompt_history({GONE}, errors)

        self.assertEqual((removed, errors), (2, []))
        self.assertEqual(self.app.prompt_history_path.read_bytes(), b"".join(kept_lines))
        self.assertFalse((self.app.paste_cache_path / "aaaa.txt").exists())
        self.assertTrue((self.app.paste_cache_path / "bbbb.txt").exists())
        self.assertFalse((self.home / "history.jsonl.tmp").exists())


class OpenSessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = SessionManagerApp.__new__(SessionManagerApp)
        self.app.open_sessions_path = Path(tmp.name)

    def write_window(self, pid, session_id):
        entry = {"pid": pid, "sessionId": session_id}
        (self.app.open_sessions_path / f"{pid}.json").write_text(json.dumps(entry), encoding="utf-8")

    def test_lists_only_sessions_whose_window_is_still_running(self):
        # On Windows, Popen keeps the exited process's handle open, so its PID cannot be reused mid-test.
        exited = subprocess.Popen([sys.executable, "-c", "pass"])
        exited.wait()
        self.write_window(os.getpid(), KEPT)
        self.write_window(exited.pid, GONE)

        # Probing this test's own PID also proves the check does not terminate what it probes.
        self.assertEqual(self.app._open_session_ids(), {KEPT})

    def test_unreadable_window_file_means_unknown(self):
        self.write_window(os.getpid(), KEPT)
        (self.app.open_sessions_path / "1.json").write_text("{half written", encoding="utf-8")

        self.assertIsNone(self.app._open_session_ids())

    def test_missing_folder_means_unknown(self):
        self.app.open_sessions_path = self.app.open_sessions_path / "absent"

        self.assertIsNone(self.app._open_session_ids())


class CopyCwdTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.app = SessionManagerApp.__new__(SessionManagerApp)

    def test_cwd_is_the_launch_directory_recorded_in_the_transcript(self):
        # The project folder name C---Projects cannot say this was C:\_Projects.
        lines = [
            {"type": "summary"},
            {"type": "user", "cwd": "C:\\_Projects", "message": {"content": "hi"}},
            {"type": "user", "cwd": "C:\\_Projects\\sub", "message": {"content": "more"}},
        ]
        path = self.dir / "session.jsonl"
        path.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")

        self.assertEqual(self.app._parse_claude_session(path)["cwd"], "C:\\_Projects")

    @unittest.skipUnless(os.name == "nt" or sys.platform == "darwin", "paths compare case-sensitively here")
    def test_one_directory_in_two_spellings_is_one_directory(self):
        self.app.session_lookup = {"a": {"cwd": "C:\\X"}, "b": {"cwd": "c:\\x"}, "c": {"cwd": ""}}

        self.assertEqual(self.app._cwds_of(["a", "b", "c"]), ["C:\\X"])

    def test_different_directories_stay_apart(self):
        self.app.session_lookup = {"a": {"cwd": "C:\\X"}, "b": {"cwd": "C:\\Y"}}

        self.assertEqual(self.app._cwds_of(["a", "b"]), ["C:\\X", "C:\\Y"])


class OpenInTerminalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name
        self.app = SessionManagerApp.__new__(SessionManagerApp)
        self.app._open_session_ids = lambda: {KEPT}

    def claude(self, name, cwd=None):
        return {"source": "claude", "session_filename": name, "cwd": cwd or self.folder}

    def test_only_closed_claude_sessions_in_existing_folders_are_resumable(self):
        self.app.session_lookup = {
            "ok": self.claude(GONE),
            "open": self.claude(KEPT),
            "agent": self.claude("agent-a1b2c3"),
            "moved": self.claude(GONE, os.path.join(self.folder, "absent")),
            "codex": {"source": "codex", "session_filename": GONE, "cwd": self.folder},
        }

        resumable, skipped = self.app._resumable_sessions(list(self.app.session_lookup))

        self.assertEqual(resumable, [(self.folder, GONE)])
        self.assertEqual(skipped, 4)

    def test_a_session_open_in_a_window_is_not_greyed_out(self):
        self.assertTrue(self.app._can_resume(self.claude(KEPT)))
        self.assertFalse(self.app._can_resume(self.claude("agent-a1b2c3")))

    def test_a_session_open_in_a_window_is_held_back_from_deletion(self):
        self.app.session_lookup = {
            "closed": self.claude(GONE),
            "open": self.claude(KEPT),
            "codex": {"source": "codex", "session_filename": KEPT},
            "desktop": {"source": "desktop"},
        }
        rows = list(self.app.session_lookup)

        self.assertEqual(self.app._closed_sessions(rows), (["closed", "codex", "desktop"], 1))

        self.app._open_session_ids = lambda: None
        self.assertEqual(self.app._closed_sessions(rows), (rows, 0))

    def test_a_folders_sessions_become_numbered_tabs_next_to_each_other(self):
        args = self.app._terminal_args([("C:\\a\\Mods", GONE), ("C:\\a\\Solo", GONE), ("C:\\a\\Mods", KEPT)])

        def tab(title, cwd, session_id):
            return ["new-tab", "--title", title, "-d", cwd] + [
                "powershell", "-NoExit", "-Command", "claude", "--resume", session_id
            ]

        self.assertEqual(
            args,
            tab("Mods \u00b7 1", "C:\\a\\Mods", GONE)
            + [";"]
            + tab("Mods \u00b7 2", "C:\\a\\Mods", KEPT)
            + [";"]
            + tab("Solo", "C:\\a\\Solo", GONE),
        )

    def test_a_semicolon_in_a_folder_name_does_not_split_the_command(self):
        args = self.app._terminal_args([("C:\\a;b", GONE)])

        self.assertEqual(args.count(";"), 0)
        self.assertIn("C:\\a\\;b", args)

    def test_a_tab_without_a_session_id_starts_a_new_session(self):
        args = self.app._terminal_args([("C:\\a\\Mods", None)])

        self.assertEqual(
            args, ["new-tab", "--title", "Mods", "-d", "C:\\a\\Mods", "powershell", "-NoExit", "-Command", "claude"]
        )

    def test_macos_terminal_gets_a_titled_window_per_session(self):
        script = self.app._terminal_script([("/a/Mods", GONE), ("/a/So lo", None), ("/a/Mods", KEPT)])

        self.assertEqual(
            script.split("\n"),
            [
                'tell application "Terminal"',
                f'set newTab to do script "cd /a/Mods && claude --resume {GONE}"',
                'set custom title of newTab to "Mods \u00b7 1"',
                f'set newTab to do script "cd /a/Mods && claude --resume {KEPT}"',
                'set custom title of newTab to "Mods \u00b7 2"',
                """set newTab to do script "cd '/a/So lo' && claude\"""",
                'set custom title of newTab to "So lo"',
                "activate",
                "end tell",
            ],
        )

    def test_a_quote_in_a_folder_name_cannot_end_the_applescript_string(self):
        script = self.app._terminal_script([('/a/say "hi"', None)])

        self.assertIn("""do script "cd '/a/say \\"hi\\"' && claude\"""", script)

    def test_a_posix_project_folder_name_decodes_to_its_path(self):
        self.assertEqual(self.app._decode_folder_name("-Users-me-proj"), "/Users/me/proj")
        self.assertEqual(self.app._decode_folder_name("C--Work-proj"), "C:\\Work\\proj")

    def test_only_folders_with_no_resumable_session_are_offered(self):
        root = Path(self.folder)
        for name in ("Used", "fresh", "Parent", "Parent/src", "CodexOnly"):
            (root / name).mkdir()
        (root / "notes.txt").write_text("x")
        self.app.new_session_root = root
        self.app.session_lookup = {
            "used": self.claude(GONE, str(root / "Used").upper()),
            "sub": self.claude(GONE, str(root / "Parent" / "src")),
            "codex": {"source": "codex", "session_filename": GONE, "cwd": str(root / "CodexOnly")},
        }

        self.assertEqual(self.app._folders_without_session(), ["CodexOnly", "fresh", "Parent"])


def herdr_pane(session_id=None):
    pane = {"cwd": "C:\\work"}
    if session_id:
        pane["agent_name"] = "claude"
        pane["agent_session"] = {"source": "herdr:claude", "agent": "claude", "kind": "id", "value": session_id}
        pane["agent_resume"] = {"source": "herdr:claude", "agent": "claude", "argv": ["claude", "--resume", session_id]}
    return pane


def herdr_snapshot(panes):
    # The shape of herdr's tests/fixtures/session/current-herdr-session.json.
    tab = {"custom_name": None, "layout": {"Pane": 1}, "panes": panes, "zoomed": False, "focused": 1, "root_pane": 1}
    workspace = {"id": "w1", "custom_name": None, "identity_cwd": "C:\\work", "tabs": [tab], "active_tab": 0}
    return {"version": 3, "workspaces": [workspace], "active": 0, "selected": 0}


class HerdrStateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = SessionManagerApp.__new__(SessionManagerApp)
        self.app.herdr_data_path = Path(tmp.name)
        self.app._herdr_running = lambda: False
        self.errors = []

    def save(self, panes, folder=None):
        folder = folder or self.app.herdr_data_path
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "session.json").write_text(json.dumps(herdr_snapshot(panes), indent=2), encoding="utf-8")
        (folder / "session-history.json").write_text("{}", encoding="utf-8")
        return folder

    def panes(self, folder):
        snapshot = json.loads((folder / "session.json").read_text(encoding="utf-8"))
        return snapshot["workspaces"][0]["tabs"][0]["panes"]

    def test_clears_only_the_deleted_sessions_pane_and_drops_the_history(self):
        folder = self.save({"1": herdr_pane(GONE), "2": herdr_pane(KEPT), "3": herdr_pane()})

        self.assertEqual(self.app._scrub_herdr_state({GONE}, self.errors), (1, 0))

        panes = self.panes(folder)
        self.assertEqual(panes["1"], {"cwd": "C:\\work", "agent_name": "claude"})
        self.assertEqual(panes["2"], herdr_pane(KEPT))
        self.assertEqual(panes["3"], herdr_pane())
        self.assertFalse((folder / "session-history.json").exists())
        self.assertEqual(self.errors, [])

    def test_named_sessions_are_cleared_too(self):
        named = self.save({"1": herdr_pane(GONE)}, self.app.herdr_data_path / "sessions" / "work")

        self.assertEqual(self.app._scrub_herdr_state({GONE}, self.errors), (1, 0))

        self.assertEqual(self.panes(named)["1"], {"cwd": "C:\\work", "agent_name": "claude"})

    def test_a_running_herdr_keeps_its_files(self):
        folder = self.save({"1": herdr_pane(GONE)})
        before = (folder / "session.json").read_bytes()
        self.app._herdr_running = lambda: True

        self.assertEqual(self.app._scrub_herdr_state({GONE}, self.errors), (0, 1))

        self.assertEqual((folder / "session.json").read_bytes(), before)
        self.assertTrue((folder / "session-history.json").exists())

    def test_a_layout_without_the_session_is_not_rewritten(self):
        folder = self.save({"1": herdr_pane(KEPT)})
        before = (folder / "session.json").read_bytes()

        self.assertEqual(self.app._scrub_herdr_state({GONE}, self.errors), (0, 0))

        self.assertEqual((folder / "session.json").read_bytes(), before)
        self.assertTrue((folder / "session-history.json").exists())

    def test_no_herdr_folder_is_not_an_error(self):
        self.app.herdr_data_path = self.app.herdr_data_path / "absent"

        self.assertEqual(self.app._scrub_herdr_state({GONE}, self.errors), (0, 0))
        self.assertEqual(self.errors, [])


class CodexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = SessionManagerApp.__new__(SessionManagerApp)
        self.app.codex_home = Path(tmp.name)
        self.app.codex_sessions_path = self.app.codex_home / "sessions"
        self.app.codex_images_path = self.app.codex_home / "generated_images"
        self.day = self.app.codex_sessions_path / "2026" / "10" / "14"
        self.day.mkdir(parents=True)
        self.cli_calls = []

    def rollout(self, session_id, compressed=False):
        path = self.day / f"rollout-2026-10-14T10-00-00-{session_id}.jsonl{'.zst' if compressed else ''}"
        path.write_text("{}")
        return path

    def pictures(self, session_id):
        folder = self.app.codex_images_path / session_id
        folder.mkdir(parents=True)
        (folder / "exec-1.png").write_bytes(b"png")
        return folder

    def fake_cli(self, result):
        # Stands in for `codex delete`, which removes the log itself when it succeeds.
        def run(session_id):
            self.cli_calls.append(session_id)
            if result:
                for path in self.day.glob(f"*{session_id}*"):
                    path.unlink()
            return result
        self.app._codex_cli_delete = run

    def info(self, path, session_id):
        return {"jsonl_path": path, "session_id": session_id, "root_path": self.app.codex_sessions_path}

    def test_lists_compressed_and_plain_sessions_with_their_ids(self):
        self.rollout(GONE, compressed=True)
        self.rollout(KEPT)
        (self.day / "notes.txt").write_text("not a session")

        entries = self.app._collect_codex_entries(self.app.codex_sessions_path, "active", "sessions")

        self.assertEqual(sorted(e["session_id"] for e in entries), [GONE, KEPT])

    def test_delete_runs_codex_and_removes_only_that_sessions_pictures(self):
        path = self.rollout(GONE, compressed=True)
        self.pictures(GONE)
        kept_pictures = self.pictures(KEPT)
        self.fake_cli(True)
        errors = []

        removed = self.app._delete_codex_session(self.info(path, GONE), errors)

        self.assertEqual((removed, errors, self.cli_calls), (True, [], [GONE]))
        self.assertFalse(path.exists())
        self.assertFalse((self.app.codex_images_path / GONE).exists())
        self.assertTrue(kept_pictures.is_dir())

    def test_without_codex_cli_files_still_go_with_one_note(self):
        paths = [self.rollout(GONE), self.rollout(KEPT)]
        self.pictures(GONE)
        self.fake_cli(None)
        errors = []

        for path, session_id in zip(paths, (GONE, KEPT)):
            self.app._delete_codex_session(self.info(path, session_id), errors)

        self.assertEqual(errors, [CODEX_CLI_MISSING])
        self.assertFalse(any(p.exists() for p in paths))
        self.assertFalse((self.app.codex_images_path / GONE).exists())

    def test_failed_codex_delete_is_reported_and_the_file_still_goes(self):
        path = self.rollout(GONE)
        self.fake_cli(False)
        errors = []

        self.app._delete_codex_session(self.info(path, GONE), errors)

        self.assertFalse(path.exists())
        self.assertEqual(len(errors), 1)
        self.assertIn("codex delete failed", errors[0])

    def test_log_without_session_id_never_touches_codex_or_the_pictures_root(self):
        path = self.day / "odd.jsonl"
        path.write_text("{}")
        self.pictures(KEPT)
        self.fake_cli(True)

        removed = self.app._delete_codex_session(self.info(path, None), [])

        self.assertEqual((removed, self.cli_calls), (False, []))
        self.assertFalse(path.exists())
        self.assertTrue(self.app.codex_images_path.is_dir())

    def test_reads_titles_and_dates_from_the_newest_state_database(self):
        for version, title in ((4, "old database"), (5, "Make one image\nSave it as a.png")):
            con = sqlite3.connect(self.app.codex_home / f"state_{version}.sqlite")
            con.execute("CREATE TABLE threads (id TEXT, created_at INTEGER, updated_at INTEGER, source TEXT, cwd TEXT, title TEXT)")
            con.execute("INSERT INTO threads VALUES (?, 1791840544, 1791879487, 'exec', 'C:/Work', ?)", (GONE, title))
            con.commit()
            con.close()

        thread = self.app._codex_threads()[GONE]

        self.assertEqual(thread["title"], "Make one image\nSave it as a.png")
        self.assertEqual((thread["source"], thread["created_ms"]), ("exec", 1791840544000))

    def test_unreadable_state_database_means_no_titles(self):
        (self.app.codex_home / "state_5.sqlite").write_text("not a database")

        self.assertEqual(self.app._codex_threads(), {})


class FakeTree:
    """Just the Treeview selection calls _select_group_children uses."""

    def __init__(self, groups, selected=()):
        self.groups = groups
        self.selected = list(selected)

    def get_children(self, item=""):
        return tuple(self.groups.get(item, ()))

    def selection(self):
        return tuple(self.selected)

    def selection_set(self, items):
        self.selected = list(items)

    def selection_add(self, items):
        self.selected += [i for i in items if i not in self.selected]

    def selection_remove(self, items):
        self.selected = [i for i in self.selected if i not in items]


class FolderSelectionTests(unittest.TestCase):
    GROUPS = {"grp_a": ["sess_a1", "sess_a2"], "grp_b": ["sess_b1"], "grp_c": ["sess_c1"]}

    def app_with(self, selected):
        app = SessionManagerApp.__new__(SessionManagerApp)
        app.tree = FakeTree(self.GROUPS, selected)
        return app

    def test_plain_click_selects_only_that_folders_sessions(self):
        app = self.app_with(["sess_a1", "grp_a", "grp_b"])

        app._select_group_children("grp_b")

        self.assertEqual(set(app.tree.selected), {"sess_b1", "grp_b"})

    def test_ctrl_click_adds_a_second_folder_and_keeps_the_first(self):
        # After a click on grp_a, then Ctrl+click on grp_b (Tk has added the grp_b row).
        app = self.app_with(["sess_a1", "sess_a2", "grp_a", "grp_b"])

        app._select_group_children("grp_b", additive=True)

        self.assertEqual(set(app.tree.selected), {"grp_a", "sess_a1", "sess_a2", "grp_b", "sess_b1"})

    def test_shift_click_range_selects_every_folders_sessions(self):
        app = self.app_with(["grp_a", "grp_b", "grp_c"])

        app._select_group_children("grp_c", additive=True)

        self.assertEqual(
            set(app.tree.selected), {"grp_a", "grp_b", "grp_c", "sess_a1", "sess_a2", "sess_b1", "sess_c1"}
        )

    def test_ctrl_click_on_a_selected_folder_drops_its_sessions(self):
        # Tk's Ctrl+click has toggled the grp_a row off.
        app = self.app_with(["sess_a1", "sess_a2", "grp_b", "sess_b1"])

        app._select_group_children("grp_a", additive=True)

        self.assertEqual(set(app.tree.selected), {"grp_b", "sess_b1"})


if __name__ == "__main__":
    unittest.main()
