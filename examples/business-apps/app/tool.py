"""The functions of the app, through its MCP server: `tool list`, or `tool call NAME '{"argument": "value"}'`.

What goes wrong is printed like a result, with the exit code 1.
"""

import asyncio
import json
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER = StdioServerParameters(command=sys.executable, args=["-I", str(Path(__file__).with_name("server.py"))])


async def ask(command: list[str], log) -> int:
    async with stdio_client(SERVER, errlog=log) as streams, ClientSession(*streams) as app:
        await app.initialize()
        if command[0] == "list":
            for tool in (await app.list_tools()).tools:
                about = tool.model_dump(by_alias=True)
                print(json.dumps({"name": tool.name, "about": tool.description, "arguments": about["inputSchema"]}))
            return 0
        result = (await app.call_tool(command[1], json.loads(command[2]))).model_dump(by_alias=True)
        value = result["structuredContent"]
        print("\n".join(part["text"] for part in result["content"]) if value is None else json.dumps(value, indent=1))
        return int(result["isError"])


def main(command: list[str]) -> int:
    match command:
        case ["list"]:
            pass
        case ["call", _, arguments]:
            try:
                is_object = isinstance(json.loads(arguments), dict)
            except ValueError as error:
                print(f"The arguments are not JSON: {error}")
                return 1
            if not is_object:
                print("""The arguments have to be a JSON object, such as '{"argument": "value"}', or '{}' for none.""")
                return 1
        case _:
            print("""Write `tool list`, or `tool call NAME '{"argument": "value"}'`.""")
            return 1
    with tempfile.TemporaryFile("w+") as log:
        try:
            return asyncio.run(ask(command, log))
        except Exception:
            log.seek(0)
            print(f"The app does not run:\n{log.read()[-3000:]}")
            return 1


sys.exit(main(sys.argv[1:]))
