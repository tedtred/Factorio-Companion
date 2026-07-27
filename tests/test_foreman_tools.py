import unittest

from factorio_companion.foreman_tools import (
    ForemanToolRegistry,
    ForemanToolSpec,
    ToolContext,
    ToolPermission,
    reject_geometry_payload,
)
from factorio_companion.state_store import CompanionStateStore


PARAMETERS = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"force": {"type": "string"}},
    "required": ["force"],
}


class ForemanToolTests(unittest.TestCase):
    def test_registry_enforces_permissions_bounds_and_traces(self):
        store = CompanionStateStore(":memory:")
        registry = ForemanToolRegistry(store)
        registry.register(
            ForemanToolSpec(
                "inspect_test",
                "Inspect a test value.",
                PARAMETERS,
                permission=ToolPermission.READ,
                max_result_bytes=1024,
            ),
            lambda arguments, _context: {
                "ok": True,
                "force": arguments["force"],
            },
        )
        context = ToolContext(
            player_index=3,
            force="player",
            allowed_permissions=frozenset({ToolPermission.READ}),
        )

        result = registry.execute("inspect_test", {}, context)

        self.assertEqual(result["force"], "player")
        trace = store.recent_tool_traces(player_index=3)[0]
        self.assertEqual(trace["tool_name"], "inspect_test")
        self.assertEqual(trace["permission"], "read")
        store.close()

    def test_registry_rejects_ungranted_tool_class(self):
        registry = ForemanToolRegistry()
        registry.register(
            ForemanToolSpec(
                "stage_test",
                "Stage a test proposal.",
                PARAMETERS,
                permission=ToolPermission.PROPOSE,
            ),
            lambda _arguments, _context: {"ok": True},
        )
        with self.assertRaises(PermissionError):
            registry.execute(
                "stage_test",
                {"force": "player"},
                ToolContext(
                    allowed_permissions=frozenset({ToolPermission.READ})
                ),
            )

    def test_ai_topology_rejects_geometry_and_commands(self):
        reject_geometry_payload(
            {
                "blocks": [{"id": "science", "recipe": "automation-science-pack"}],
                "flows": [],
            }
        )
        with self.assertRaises(ValueError):
            reject_geometry_payload(
                {"blocks": [{"id": "science", "position": {"x": 1, "y": 2}}]}
            )


if __name__ == "__main__":
    unittest.main()
