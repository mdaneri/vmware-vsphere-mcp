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


async def discover(entry, variable, directory, profile):
    params = StdioServerParameters(
        command=entry["command"],
        args=[arg.replace(variable, str(directory)) for arg in entry["args"]],
        env={"VSPHERE_CONFIG_DIR": str(profile)},
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools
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
        assert (desktop / manifest["icon"]).is_file()
        assert (desktop / "server/launch.cjs").read_bytes() == (plugin / "server/launch.cjs").read_bytes()

        def server(filename):
            return json.loads((plugin / filename).read_bytes())["mcpServers"][code["name"]]

        expected = await discover(server("mcp.json"), "${PLUGIN_ROOT}", plugin, profile)
        assert len(expected) == 52
        actual = await discover(server(".mcp.json"), "${CLAUDE_PLUGIN_ROOT}", plugin, profile)
        assert actual == expected
        bundled = await discover(manifest["server"]["mcp_config"], "${__dirname}", desktop, profile)
        assert bundled == expected
        print(f"Codex, Claude Code and Claude Desktop matched all {len(expected)} tool schemas")


if __name__ == "__main__":
    asyncio.run(main())
