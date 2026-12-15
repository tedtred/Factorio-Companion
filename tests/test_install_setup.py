import tempfile
import unittest
import zipfile
from pathlib import Path

from factorio_companion.bridge import BridgeError, FactorioBridge
from factorio_companion.config import (
    Settings,
    read_env_file,
    write_env_values,
)
from factorio_companion.install import (
    SetupError,
    configure_rcon,
    find_factorio_user_dir,
    find_mod_source,
    install_mod,
    run_setup,
)
from factorio_companion.model_setup import (
    KEY_ACCEPTED,
    KEY_REJECTED,
    KEY_UNVERIFIED,
    ModelSetup,
    ModelSwitch,
)
from factorio_companion.rcon import RconError
from factorio_companion.service import CompanionService

ROOT = Path(__file__).resolve().parents[1]
MOD_ROOT = ROOT / "mods" / "factorio-companion_2.0.0"

STOCK_CONFIG = """; version=12
[path]
read-data=__PATH__executable__/../../data

[other]
; Socket to host RCON on when lauching MP server from the menu.
; local-rcon-socket=0.0.0.0:0

; Password for RCON when launching MP server from the menu.
; local-rcon-password=

[interface]
; show-tips-and-tricks=true
"""


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self.tmp = Path(self._directory.name)


class ConfigFileTests(TempDirCase):
    def test_write_keeps_other_lines_and_updates_in_place(self):
        path = self.tmp / "nested" / "companion.env"
        write_env_values(path, {"A": "1", "B": "2"})
        path.write_text("# note\nA=1\nB=2\nC=3\n", encoding="utf-8")
        write_env_values(path, {"B": "two", "D": "4"})
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            "# note\nA=1\nB=two\nC=3\nD=4\n",
        )
        self.assertEqual(
            read_env_file(path), {"A": "1", "B": "two", "C": "3", "D": "4"}
        )

    def test_missing_file_reads_as_empty(self):
        self.assertEqual(read_env_file(self.tmp / "absent.env"), {})

    def test_load_prefers_file_but_blank_values_do_not_mask_environment(self):
        path = self.tmp / "companion.env"
        path.write_text(
            "FC_REASONER=claude\nANTHROPIC_API_KEY=from-file\nFC_LOG_LEVEL=\n",
            encoding="utf-8",
        )
        settings = Settings.load(path)
        self.assertEqual(settings.reasoner, "claude")
        self.assertEqual(settings.anthropic_api_key, "from-file")
        self.assertEqual(settings.log_level, Settings.from_env().log_level)

    def test_from_env_accepts_an_explicit_mapping(self):
        settings = Settings.from_env(
            {"FACTORIO_RCON_PORT": "4000", "FC_OPENAI_STORE": "yes"}
        )
        self.assertEqual(settings.rcon_port, 4000)
        self.assertTrue(settings.openai_store)
        self.assertEqual(settings.reasoner, "rule_based")


class InstallTests(TempDirCase):
    def user_dir(self, config=STOCK_CONFIG):
        user = self.tmp / "Factorio"
        (user / "config").mkdir(parents=True)
        (user / "mods").mkdir()
        if config is not None:
            (user / "config" / "config.ini").write_text(config, encoding="utf-8")
        return user

    def test_finds_the_windows_and_linux_user_folders(self):
        windows = self.tmp / "Roaming" / "Factorio"
        windows.mkdir(parents=True)
        self.assertEqual(
            find_factorio_user_dir(
                {"APPDATA": str(self.tmp / "Roaming")}, platform="win32"
            ),
            windows,
        )
        home = self.tmp / "home"
        (home / ".factorio").mkdir(parents=True)
        self.assertEqual(
            find_factorio_user_dir({}, platform="linux", home=home),
            home / ".factorio",
        )
        self.assertIsNone(
            find_factorio_user_dir({}, platform="linux", home=self.tmp / "none")
        )

    def test_configure_rcon_enables_the_stock_commented_settings(self):
        user = self.user_dir()
        config = user / "config" / "config.ini"
        rcon = configure_rcon(config)
        text = config.read_text(encoding="utf-8")
        self.assertTrue(rcon.changed)
        self.assertEqual(rcon.port, 27015)
        self.assertEqual(len(rcon.password), 32)
        self.assertIn("\nlocal-rcon-socket=127.0.0.1:27015\n", text)
        self.assertIn(f"\nlocal-rcon-password={rcon.password}\n", text)
        self.assertNotIn("; local-rcon-password", text)
        self.assertIn("; show-tips-and-tricks=true", text)
        self.assertEqual(
            (user / "config" / "config.ini.before-companion").read_text(
                encoding="utf-8"
            ),
            STOCK_CONFIG,
        )

    def test_configure_rcon_keeps_what_the_player_already_set(self):
        user = self.user_dir(
            "[other]\nlocal-rcon-socket=0.0.0.0:25575\n"
            "local-rcon-password=mine\n"
        )
        config = user / "config" / "config.ini"
        rcon = configure_rcon(config)
        self.assertFalse(rcon.changed)
        self.assertEqual((rcon.port, rcon.password), (25575, "mine"))
        self.assertFalse(
            (user / "config" / "config.ini.before-companion").exists()
        )
        again = configure_rcon(config)
        self.assertEqual(again, rcon)

    def test_configure_rcon_adds_missing_settings_under_other(self):
        user = self.user_dir("[path]\nx=1\n[other]\ncheck-updates=false\n")
        config = user / "config" / "config.ini"
        rcon = configure_rcon(config, port=30000)
        lines = config.read_text(encoding="utf-8").splitlines()
        other = lines.index("[other]")
        self.assertIn("local-rcon-socket=127.0.0.1:30000", lines[other:])
        self.assertIn(f"local-rcon-password={rcon.password}", lines[other:])

    def test_configure_rcon_needs_factorio_to_have_run_once(self):
        user = self.user_dir(config=None)
        with self.assertRaisesRegex(SetupError, "Start Factorio once"):
            configure_rcon(user / "config" / "config.ini")

    def test_install_mod_replaces_old_zips_and_leaves_other_mods(self):
        mods = self.user_dir() / "mods"
        (mods / "factorio-companion_1.9.0.zip").write_bytes(b"old")
        (mods / "factorio-companion-test-helper_2.0.0.zip").write_bytes(b"x")
        (mods / "aai-industry_0.6.0.zip").write_bytes(b"x")
        archive, kept = install_mod(find_mod_source(ROOT), mods)
        self.assertIsNone(kept)
        self.assertEqual(archive.name, "factorio-companion_2.0.0.zip")
        self.assertFalse((mods / "factorio-companion_1.9.0.zip").exists())
        self.assertTrue((mods / "factorio-companion-test-helper_2.0.0.zip").exists())
        self.assertTrue((mods / "aai-industry_0.6.0.zip").exists())
        with zipfile.ZipFile(archive) as packed:
            names = set(packed.namelist())
        self.assertIn("factorio-companion_2.0.0/info.json", names)
        self.assertIn("factorio-companion_2.0.0/fc/setup.lua", names)
        self.assertTrue(
            all(name.startswith("factorio-companion_2.0.0/") for name in names)
        )

    def test_install_mod_reports_an_unpacked_copy_instead_of_deleting_it(self):
        mods = self.user_dir() / "mods"
        unpacked = mods / "factorio-companion_2.0.0"
        unpacked.mkdir()
        _, kept = install_mod(find_mod_source(ROOT), mods)
        self.assertEqual(kept, unpacked)
        self.assertTrue(unpacked.is_dir())

    def test_run_setup_writes_a_config_that_matches_factorio(self):
        user = self.user_dir()
        config_path = self.tmp / "service" / "companion.env"
        write_env_values(
            config_path, {"FC_REASONER": "claude", "ANTHROPIC_API_KEY": "k"}
        )
        result = run_setup(user, config_path, mod_source=MOD_ROOT)
        values = read_env_file(config_path)
        self.assertEqual(values["FACTORIO_RCON_HOST"], "127.0.0.1")
        self.assertEqual(values["FACTORIO_RCON_PORT"], "27015")
        self.assertEqual(values["FACTORIO_RCON_PASSWORD"], result.rcon.password)
        self.assertEqual(
            values["FC_STATE_PATH"],
            str(config_path.parent / "factorio-companion.db"),
        )
        # Running setup again must not throw away a key set from the game.
        self.assertEqual(values["FC_REASONER"], "claude")
        self.assertEqual(values["ANTHROPIC_API_KEY"], "k")
        self.assertTrue(result.mod_archive.is_file())

    def test_run_setup_refuses_while_factorio_is_running(self):
        user = self.user_dir()
        (user / ".lock").write_text("", encoding="utf-8")
        config_path = self.tmp / "companion.env"
        with self.assertRaisesRegex(SetupError, "Close Factorio"):
            run_setup(user, config_path, mod_source=MOD_ROOT)
        self.assertFalse(config_path.exists())
        self.assertEqual(
            (user / "config" / "config.ini").read_text(encoding="utf-8"),
            STOCK_CONFIG,
        )
        run_setup(user, config_path, mod_source=MOD_ROOT, ignore_lock=True)
        self.assertTrue(config_path.exists())


class FakeReasoner:
    def __init__(self, settings):
        self.settings = settings

    def decide(self, event, snapshot, active_executions=None):
        return self.settings.reasoner

    def interpret_order(self, event, snapshot):
        return self.settings.reasoner


class FakeSetupBridge:
    def __init__(self, pending=None, error=None):
        self.pending = pending
        self.error = error
        self.requests = []
        self.said = []

    def request(self, operation, payload=None, *, idempotency_key=""):
        self.requests.append((operation, payload))
        if self.error is not None:
            raise self.error
        pending, self.pending = self.pending, None
        response = {"ok": True}
        if pending is not None:
            response["pending"] = pending
        return response

    def say(self, message, player_index=None, idempotency_key="", severity="info"):
        self.said.append((player_index, message))
        return {"ok": True}


class ModelSetupTests(TempDirCase):
    def make(self, pending=None, *, verdict=KEY_ACCEPTED, claude=True, error=None):
        self.bridge = FakeSetupBridge(pending, error)
        self.switch = ModelSwitch().bind(FakeReasoner, Settings())
        self.config_path = self.tmp / "companion.env"
        self.verified = []

        def verify(provider, key):
            self.verified.append((provider, key))
            return verdict

        return ModelSetup(
            self.bridge,
            Settings(),
            self.switch,
            self.config_path,
            verify=verify,
            claude_installed=lambda: claude,
        )

    def test_poll_reports_status_and_does_nothing_without_a_submission(self):
        setup = self.make()
        self.assertFalse(setup.poll())
        self.assertEqual(
            self.bridge.requests,
            [("service_setup", {"status": {"reasoner": "none", "key_configured": False}})],
        )
        self.assertEqual(self.bridge.said, [])
        self.assertFalse(self.config_path.exists())

    def test_accepted_claude_key_is_saved_and_used_at_once(self):
        setup = self.make(
            {"provider": "claude", "api_key": " sk-ant-1 ", "player_index": 3}
        )
        self.assertTrue(setup.poll())
        self.assertEqual(self.verified, [("claude", "sk-ant-1")])
        self.assertEqual(self.switch.decide(None, None), "claude")
        self.assertEqual(setup.settings.anthropic_api_key, "sk-ant-1")
        self.assertEqual(
            read_env_file(self.config_path),
            {"FC_REASONER": "claude", "ANTHROPIC_API_KEY": "sk-ant-1"},
        )
        self.assertEqual(
            setup.status(), {"reasoner": "claude", "key_configured": True}
        )
        self.assertEqual(len(self.bridge.said), 1)
        player, message = self.bridge.said[0]
        self.assertEqual(player, 3)
        self.assertIn("Claude", message)
        self.assertNotIn("sk-ant-1", message)

    def test_rejected_key_changes_nothing(self):
        setup = self.make(
            {"provider": "openai", "api_key": "bad", "player_index": 1},
            verdict=KEY_REJECTED,
        )
        self.assertFalse(setup.poll())
        self.assertEqual(self.switch.decide(None, None), "rule_based")
        self.assertFalse(self.config_path.exists())
        self.assertIn("rejected", self.bridge.said[0][1])

    def test_unverified_key_is_saved_with_a_warning(self):
        setup = self.make(
            {"provider": "openai", "api_key": "sk-1", "player_index": 1},
            verdict=KEY_UNVERIFIED,
        )
        self.assertTrue(setup.poll())
        self.assertEqual(
            read_env_file(self.config_path),
            {"FC_REASONER": "openai", "OPENAI_API_KEY": "sk-1"},
        )
        self.assertIn("could not be checked", self.bridge.said[0][1])

    def test_choosing_no_model_returns_to_the_built_in_rules(self):
        setup = self.make({"provider": "none", "api_key": "", "player_index": 1})
        self.switch.reconfigure(Settings(reasoner="claude"))
        self.assertTrue(setup.poll())
        self.assertEqual(self.switch.decide(None, None), "rule_based")
        self.assertEqual(self.verified, [])
        self.assertEqual(
            read_env_file(self.config_path), {"FC_REASONER": "rule_based"}
        )

    def test_claude_without_its_package_is_refused_before_any_check(self):
        setup = self.make(
            {"provider": "claude", "api_key": "sk-ant-1", "player_index": 1},
            claude=False,
        )
        self.assertFalse(setup.poll())
        self.assertEqual(self.verified, [])
        self.assertIn("not installed", self.bridge.said[0][1])

    def test_unwritable_config_still_applies_and_says_so(self):
        setup = self.make(
            {"provider": "openai", "api_key": "sk-1", "player_index": 1}
        )
        self.config_path.mkdir()
        self.assertTrue(setup.poll())
        self.assertEqual(self.switch.decide(None, None), "openai")
        self.assertIn("until the service restarts", self.bridge.said[0][1])

    def test_an_older_mod_turns_polling_off_instead_of_failing(self):
        setup = self.make(
            error=BridgeError("unknown bridge action: service_setup")
        )
        self.assertFalse(setup.poll())
        self.assertFalse(setup.poll())
        self.assertEqual(len(self.bridge.requests), 1)

    def test_connection_errors_propagate_to_the_service_loop(self):
        setup = self.make(error=BridgeError("connection refused"))
        with self.assertRaises(BridgeError):
            setup.poll()


class StopLoop(Exception):
    pass


class FakeRuntime:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def run_once(self):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def unreachable():
    try:
        raise RconError("connection refused")
    except RconError as exc:
        error = BridgeError(str(exc))
        error.__cause__ = exc
        return error


class ServiceLoopTests(unittest.TestCase):
    def run_loop(self, runtime):
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            if not runtime.outcomes:
                raise StopLoop

        service = CompanionService(runtime)
        with self.assertRaises(StopLoop):
            service.run_forever(2.0, retry_seconds=5.0, sleep=sleep)
        return sleeps

    def test_waits_for_factorio_and_resumes_when_it_appears(self):
        runtime = FakeRuntime([unreachable(), unreachable(), None, None])
        self.assertEqual(self.run_loop(runtime), [5.0, 5.0, 2.0, 2.0])
        self.assertEqual(runtime.calls, 4)

    def test_a_refused_connection_from_the_real_bridge_is_waited_out(self):
        class Refusing:
            def execute(self, command):
                raise ConnectionRefusedError("refused")

        bridge = FactorioBridge(Refusing())
        with self.assertRaises(BridgeError) as raised:
            bridge.ping()
        self.assertIsInstance(raised.exception.__cause__, OSError)
        runtime = FakeRuntime([raised.exception, None])
        self.assertEqual(self.run_loop(runtime), [5.0, 2.0])

    def test_an_error_answered_by_the_mod_still_stops_the_service(self):
        runtime = FakeRuntime([BridgeError("stale plan revision")])
        service = CompanionService(runtime)
        with self.assertRaisesRegex(BridgeError, "stale plan revision"):
            service.run_forever(2.0, sleep=lambda _seconds: None)


class SetupWindowStaticTests(unittest.TestCase):
    def setUp(self):
        self.setup_lua = (MOD_ROOT / "fc" / "setup.lua").read_text(encoding="utf-8")

    def test_setup_module_is_loaded_and_its_operation_registered(self):
        control = (MOD_ROOT / "control.lua").read_text(encoding="utf-8")
        bridge = (MOD_ROOT / "fc" / "bridge.lua").read_text(encoding="utf-8")
        self.assertIn('require("fc.setup")', control)
        self.assertLess(
            control.index('require("fc.setup")'),
            control.index('require("fc.lifecycle")'),
        )
        self.assertRegex(bridge, r'register_bridge_operation\(\s*"service_setup"')

    def test_key_is_masked_admin_only_and_never_put_in_an_event(self):
        self.assertIn("is_password = true", self.setup_lua)
        self.assertIn("if not player.admin then", self.setup_lua)
        self.assertNotIn("add_event", self.setup_lua)

    def test_key_is_not_accepted_while_the_service_is_away(self):
        submit = self.setup_lua[self.setup_lua.index("local function submit_setup"):]
        self.assertLess(
            submit.index("service_recently_seen()"),
            submit.index("record.pending ="),
        )

    def test_collecting_a_submission_clears_it_from_the_save(self):
        handler = self.setup_lua[
            self.setup_lua.index("function bridge_service_setup"):
        ]
        self.assertIn("record.pending = nil", handler)


if __name__ == "__main__":
    unittest.main()
