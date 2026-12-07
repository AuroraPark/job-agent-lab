import sys
from pathlib import Path
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from .parser import JobInput, ResearchResult, TOOL

REVISION = '2026-07-28'

def transport():
    return StdioServerParameters(command=sys.executable,args=['-m','jobagent.researcher.server'],
                                 cwd=Path(__file__).resolve().parents[2])

async def research(job: JobInput) -> ResearchResult:
    async with Client(transport(), read_timeout_seconds=15, mode=REVISION) as client:
        if client.protocol_version != REVISION:
            raise ValueError('MCP protocol revision mismatch')
        result = await client.call_tool(TOOL,{'job':job.model_dump(exclude_none=True)})
        if result.is_error or not result.structured_content:
            raise ValueError('MCP did not return a validated job brief')
        return ResearchResult.model_validate(result.structured_content)
