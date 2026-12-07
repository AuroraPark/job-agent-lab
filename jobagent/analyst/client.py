import os
import re
import uuid
import httpx2
from a2a import types as t
from a2a.client import A2ACardResolver
from a2a.client.transports.jsonrpc import JsonRpcTransport
from google.protobuf import json_format
from .analysis import Analysis, AnalysisRequest
from .service import data_part

async def delegate(req: AnalysisRequest, context_id: str):
    origin=os.environ.get('JOB_AGENT_ANALYST_ORIGIN','http://127.0.0.1:19303')
    if not re.fullmatch(r'http://127\.0\.0\.1:[1-9][0-9]{0,4}',origin):
        raise ValueError('analyst must be loopback')
    async with httpx2.AsyncClient(trust_env=False,timeout=17,follow_redirects=False,headers={"A2A-Version":"1.0"}) as http:
        card=await A2ACardResolver(http,origin).get_agent_card()
        if not any(x.url==origin+'/a2a' and x.protocol_version=='1.0' and x.protocol_binding=='JSONRPC'
                   for x in card.supported_interfaces):
            raise ValueError('analyst interface does not match v1 loopback contract')
        req_wire=t.SendMessageRequest(message=t.Message(message_id=str(uuid.uuid4()),context_id=context_id,
            role=t.Role.ROLE_USER,parts=[data_part(req.model_dump(mode='json'))]),
            configuration=t.SendMessageConfiguration(return_immediately=False,accepted_output_modes=['application/json']))
        response=await JsonRpcTransport(http,card,origin+'/a2a',is_shared_httpx=True).send_message(req_wire)
    task=response.task
    if task.status.state!=t.TaskState.TASK_STATE_COMPLETED or not task.id or len(task.artifacts)!=1:
        raise ValueError('analyst did not return a completed task')
    artifact=task.artifacts[0]
    if not artifact.artifact_id or len(artifact.parts)!=1 or not artifact.parts[0].HasField('data'):
        raise ValueError('invalid result artifact')
    return task.id, artifact.artifact_id, Analysis.model_validate(json_format.MessageToDict(artifact.parts[0].data))
