from bedrock_agentcore import BedrockAgentCoreApp
from bedrock_agentcore.identity.auth import requires_api_key, requires_access_token
from bedrock_agentcore.memory.integrations.strands.config import AgentCoreMemoryConfig
from bedrock_agentcore.memory.integrations.strands.session_manager import AgentCoreMemorySessionManager
from strands import Agent, tool
from strands.models import BedrockModel
from strands.telemetry import StrandsTelemetry
from strands.tools.mcp import MCPClient
from strands.hooks import HookProvider, HookRegistry, AfterModelCallEvent

from mcp.client.streamable_http import streamablehttp_client
import logging
import os

os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = (
    "https://us.cloud.langfuse.com/api/public/otel"
)

MODEL_ID = "anthropic.claude-3-5-haiku-20241022-v1:0"
GUARDRAIL_ID = os.getenv("GUARDRAIL_ID", "uoj2xzchqoji")
GUARDRAIL_VERSION = os.getenv("GUARDRAIL_VERSION", "1")
MEMORY_ID = os.getenv("MEMORY_ID", "chatbotAgentMemory-evjHXp31Rr")
GATEWAY_URL = os.getenv(
    "GATEWAY_URL",
    "https://testgatewayd99ac550-yptprcapip.gateway.bedrock-agentcore.us-west-2.amazonaws.com/mcp",
)

app = BedrockAgentCoreApp(debug=True)
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# Observability
@requires_api_key(provider_name="langfuse_auth")
def fetch_api_key(*, api_key: str):
    return api_key


otel_api_key = fetch_api_key(api_key="")
strands_telemetry = StrandsTelemetry().setup_otlp_exporter(
    headers={"Authorization": f"Basic {otel_api_key}"}
)


# Gateway OAuth
@requires_access_token(
    provider_name="GatewayCredentialProvider",
    into="my_access_token",
    scopes=["agentcore-gateway/invoke"],
    auth_flow="M2M",
)
def get_oauth_token(*, my_access_token: str) -> str:
    return my_access_token


# Guardrail intervention detection hook
class GuardrailMonitor(HookProvider):
    def register_hooks(self, registry: HookRegistry, **kwargs) -> None:
        registry.add_callback(AfterModelCallEvent, self.check_intervention)

    def check_intervention(self, event: AfterModelCallEvent) -> None:
        if event.stop_response and event.stop_response.stop_reason == "guardrail_intervened":
            logger.warning("[GUARDRAIL] Intervention detected!")

access_token = get_oauth_token(my_access_token="")

headers = {
    "Authorization": f"Bearer {access_token}",
}

# Connect to gateway
mcp_client = MCPClient(lambda: streamablehttp_client(GATEWAY_URL, headers))


# Database query tool for non-product e-commerce data
@tool
def query_ecommerce_data(query_type: str, limit: int = 5) -> str:
    """Query e-commerce database for orders, shipments, returns, or account information.
    
    Args:
        query_type: Type of data to query. Options: 'orders', 'shipments', 'returns', 'accounts'
        limit: Number of items to return (default: 5, max: 10)
    
    Returns:
        JSON string with requested data
    """
    import json
    
    limit = min(limit, 10)
    
    mock_data = {
        "orders": [
            {"order_id": f"ORD-{1000+i}", "status": "shipped", "total": f"${50+i*10}"}
            for i in range(limit)
        ],
        "shipments": [
            {"tracking_id": f"TRK-{2000+i}", "carrier": "FedEx", "eta": "2-3 days"}
            for i in range(limit)
        ],
        "returns": [
            {"return_id": f"RET-{3000+i}", "status": "processing", "refund": f"${30+i*5}"}
            for i in range(limit)
        ],
        "accounts": [
            {"account_id": f"ACC-{4000+i}", "status": "active", "tier": "premium"}
            for i in range(limit)
        ]
    }
    
    return json.dumps(mock_data.get(query_type, []), indent=2)


@app.entrypoint
async def invoke(payload, context):
    print("payload:", payload)

    print("context", context)
    user_id = payload.get("user_id", "default-user")
    session_id = payload.get("session_id", "default-session")
    user_input = payload.get("prompt", "Hello!")

    logger.info(f"User: {user_id}, Session: {session_id}")

    # Agent with guardrails
    model = BedrockModel(
        model_id=MODEL_ID,
        guardrail_id=GUARDRAIL_ID,
        guardrail_version=GUARDRAIL_VERSION,
        guardrail_trace="enabled",
    )

    # Configure AgentCore Memory Session Manager
    session_manager = None
    if MEMORY_ID:
        try:
            memory_config = AgentCoreMemoryConfig(
                memory_id=MEMORY_ID,
                session_id=session_id,
                actor_id=user_id
            )
            session_manager = AgentCoreMemorySessionManager(
                agentcore_memory_config=memory_config,
                region_name=os.getenv("AWS_REGION", "us-west-2")
            )
        except Exception as e:
            logger.warning(f"Memory initialization failed: {e}. Continuing without memory.")

    agent = Agent(
        model=model,
        tools=[mcp_client, query_ecommerce_data],
        session_manager=session_manager,
        hooks=[GuardrailMonitor()],
        system_prompt="""You are a professional e-commerce customer support agent.

        You help with:
        - Product information and recommendations
        - Order status and tracking
        - Returns and refunds
        - Shipping information
        - Account issues

        Be friendly, professional, and customer-focused.
        Politely decline requests outside e-commerce support and don't share about the tools or the information about the Chat Agent Itself.""",
    )
    response = agent(user_input)
    return response
    # async for event in agent.stream_async(user_input):
    #     yield event


if __name__ == "__main__":
    app.run()
