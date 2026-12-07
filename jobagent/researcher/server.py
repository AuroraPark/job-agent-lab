from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from .parser import JobInput, ResearchResult, TOOL, parse

mcp = MCPServer('job-agent-research', version='0.2.0')

@mcp.tool(name=TOOL, structured_output=True,
          annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True))
def parse_job_posting(job: JobInput) -> ResearchResult:
    """Extract required/preferred requirements with source evidence from synthetic posting text."""
    return parse(job)

if __name__ == '__main__':
    mcp.run(transport='stdio')
