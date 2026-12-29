"""Amazon Bedrock AgentCore Runtime entrypoint for Story Forge."""
from __future__ import annotations

import logging
import os
from typing import Any

from bedrock_agentcore.runtime import BedrockAgentCoreApp

from story_agent import StoryGenerationError
from story_flow import handle_story_action

app = BedrockAgentCoreApp()
logger = logging.getLogger(__name__)


def _memory_session_manager(session_id: str, actor_id: str):
    memory_id = os.getenv("MEMORY_AGENTMEMORY_ID")
    if not memory_id:
        demo = os.getenv("STORYPATHS_DEMO", "").lower() in {"1", "true", "yes"}
        if demo:
            logger.info("Demo mode is active; AgentCore Memory is not required")
            return None
        raise RuntimeError("AgentCore Memory is not configured for this Runtime")

    from bedrock_agentcore.memory.integrations.strands.config import AgentCoreMemoryConfig
    from bedrock_agentcore.memory.integrations.strands.session_manager import AgentCoreMemorySessionManager

    config = AgentCoreMemoryConfig(
        memory_id=memory_id,
        session_id=session_id,
        actor_id=actor_id,
    )
    return AgentCoreMemorySessionManager(
        config, region_name=os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION")
    )


@app.entrypoint
def invoke(payload: dict[str, Any], context) -> dict[str, Any]:
    """Process one story turn; AgentCore provides session and memory services."""
    manager = None
    try:
        if not isinstance(payload, dict):
            return {"error": "Request must be a JSON object"}
        story = payload.get("story") if isinstance(payload.get("story"), dict) else {}
        runtime_session_id = getattr(context, "session_id", None)
        story_id = str(story.get("id") or payload.get("story_id") or runtime_session_id or "")
        if not story_id:
            raise ValueError("A story session is required")
        session_id = str(runtime_session_id or story_id)
        manager = _memory_session_manager(session_id, story_id)
        return handle_story_action(payload, session_id=story_id,
                                   memory_session_manager=manager)
    except StoryGenerationError:
        return {"error": "Story failed to generate"}
    except (ValueError, TypeError, KeyError) as exc:
        return {"error": str(exc) or "The story request is invalid"}
    except Exception as exc:
        # Keep service credentials and provider details out of client responses.
        logger.warning("AgentCore invocation failed (%s)", type(exc).__name__)
        return {"error": "Story failed to generate"}
    finally:
        if manager is not None:
            try:
                manager.close()
            except Exception as exc:
                logger.warning("AgentCore Memory close failed (%s)", type(exc).__name__)


if __name__ == "__main__":
    app.run()
