"""Atlas's tools for other people's agents, over the Model Context Protocol (lesson 8.2).

    atlas mcp --repo pytorch/ignite

An MCP client (Claude Code, an editor) starts this command and talks to it over its standard
input and output. It gets the same tools as Atlas's own agent, through the same ToolBox.
"""

import anyio
from anyio import to_thread
from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server

from atlas.agent.toolbox import ToolBox
from atlas.llm import ToolCall


def make_server(toolbox: ToolBox) -> Server:
    async def list_tools(
        context: ServerRequestContext, params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name=spec.name,
                    description=spec.description,
                    input_schema=spec.arguments.model_json_schema(),
                )
                for spec in toolbox.specs
            ]
        )

    async def call_tool(
        context: ServerRequestContext, params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        call = ToolCall("mcp", params.name, params.arguments or {})
        # The tools wait for a database and a model: on a thread, so the protocol goes on.
        answer = await to_thread.run_sync(toolbox.run, call)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=answer.content)],
            is_error=answer.is_error,
        )

    return Server("atlas", on_list_tools=list_tools, on_call_tool=call_tool)


def serve(toolbox: ToolBox) -> None:
    async def over_stdio() -> None:
        server = make_server(toolbox)
        async with stdio_server() as (requests, answers):
            await server.run(requests, answers, server.create_initialization_options())

    anyio.run(over_stdio)
