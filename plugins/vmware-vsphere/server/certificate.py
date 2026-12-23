import asyncio

from mcp.server.fastmcp import Context
from pydantic import BaseModel, Field

from backend import MUTATE, READ_ONLY, endpoint, mcp, worker_tool
from trust import inspect, save_approved


class Decision(BaseModel):
    approve: bool = Field(description="Trust this exact certificate for this host and port", default=False)


@worker_tool(annotations=READ_ONLY)
def certificate_inspect():
    """Inspect the presented leaf certificate without authenticating or approving it."""
    return inspect(endpoint())[0]


@mcp.tool(annotations=MUTATE)
async def certificate_review(ctx: Context):
    """Prompt the human operator to approve this endpoint certificate. A declined or unavailable prompt leaves trust unchanged."""
    url = await asyncio.to_thread(endpoint)
    details, _ = await asyncio.to_thread(inspect, url)
    message = (f"Trust this certificate for {details['host']}:{details['port']}? "
               f"SHA-256 {details['sha256']}. Subject {details['subject']}. Issuer {details['issuer']}. "
               f"Expires {details['expires']}. Compare it with the certificate in your vCenter console.")
    decision = await ctx.elicit(message, Decision)
    if decision.action != "accept" or not decision.data or not decision.data.approve:
        return {"trusted": False, "reason": "Approval declined or cancelled"}
    await asyncio.to_thread(save_approved, url, details["sha256"])
    return {"trusted": True, **details}
