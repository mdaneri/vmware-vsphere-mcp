"""Compare Claude Code and unpacked Desktop discovery without connecting to vCenter."""
import asyncio
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


def check_hints(tools):
    for tool in tools:
        hints = tool.annotations
        assert hints is not None, tool.name
        for key in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
            assert type(getattr(hints, key)) is bool, (tool.name, key)

    def flagged(key):
        return {tool.name for tool in tools if getattr(tool.annotations, key)}

    names = {tool.name for tool in tools}
    reads = set("""
        customization_catalog customization_status certificate_inspect connection_status datastore_info datastore_list guest_file_list
        guest_default_status guest_process_list guest_status host_networks host_placement inventory job_status
        library_list ova_inspect snapshots vm_boot_order vm_console_screenshot vm_devices
        vm_guest_ids vm_info standard_network_evidence vm_installer_state installer_iso_verify
    """.split())
    additions = set("""
        customization_plan customization_deploy guest_default_bind adapter_add disk_add distributed_portgroup_create distributed_switch_create
        library_capture library_deploy library_upload ova_export ova_import
        standard_switch_create vm_clone vm_create installer_iso_stage
    """.split())
    repeatable = set("""
        guest_default_release disk_expand distributed_portgroup_edit distributed_switch_edit job_cancel
        standard_switch_edit vm_boot_order_change vm_reconfigure
    """.split())
    assert flagged("readOnlyHint") == reads
    assert flagged("destructiveHint") == names - reads - additions
    assert flagged("idempotentHint") == reads | repeatable
    assert flagged("openWorldHint") == names - {"job_status"}


async def discover(entry, variable, directory, profile):
    params = StdioServerParameters(
        command=entry["command"],
        args=[arg.replace(variable, str(directory)) for arg in entry["args"]],
        env={"VSPHERE_CONFIG_DIR": str(profile)},
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools
        check_hints(tools)
        return {tool.name: (tool.inputSchema, tool.outputSchema) for tool in tools}


async def main():
    marketplace = json.loads((ROOT / ".claude-plugin/marketplace.json").read_bytes())
    listing = marketplace["plugins"][0]
    plugin = ROOT / listing["source"]
    code = json.loads((plugin / ".claude-plugin/plugin.json").read_bytes())
    codex = json.loads((plugin / "plugin.json").read_bytes())
    assert listing["name"] == code["name"] == codex["name"]
    archive = subprocess.check_output([sys.executable, ROOT / "packaging/build_desktop.py"], text=True).strip()
    with TemporaryDirectory(prefix="Claude MCP ") as tmp:
        desktop = Path(tmp) / "extension"
        profile = Path(tmp) / "empty"
        with ZipFile(archive) as bundle:
            bundle.extractall(desktop)
        manifest = json.loads((desktop / "manifest.json").read_bytes())
        assert manifest["version"] == code["version"] == codex["version"]
        assert manifest["license"] == code["license"] == codex["license"] == "MIT"
        assert (desktop / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()
        assert (desktop / manifest["icon"]).is_file()
        assert (desktop / "server/launch.cjs").read_bytes() == (plugin / "server/launch.cjs").read_bytes()

        assert (desktop / "server/guest_sdk.py").read_bytes() == (plugin / "server/guest_sdk.py").read_bytes()

        def server(filename):
            return json.loads((plugin / filename).read_bytes())["mcpServers"][code["name"]]

        expected = await discover(server("mcp.json"), "${PLUGIN_ROOT}", plugin, profile)
        assert len(expected) == 67
        actual = await discover(server(".mcp.json"), "${CLAUDE_PLUGIN_ROOT}", plugin, profile)
        assert actual == expected
        bundled = await discover(manifest["server"]["mcp_config"], "${__dirname}", desktop, profile)
        assert bundled == expected
        print(f"Codex, Claude Code and Claude Desktop matched all {len(expected)} tool schemas and hints")


if __name__ == "__main__":
    asyncio.run(main())
