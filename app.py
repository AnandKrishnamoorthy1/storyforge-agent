"""Story Forge web UI and thin API for local or AWS-hosted AgentCore Runtime."""
from __future__ import annotations

import json
import logging
import os
import re
import uuid

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

load_dotenv()

from story_agent import StoryGenerationError
from story_flow import handle_story_action

app = Flask(__name__)
logger = logging.getLogger(__name__)


def _run_story_action(payload: dict) -> dict:
    runtime_arn = os.getenv("AGENTCORE_RUNTIME_ARN")
    if not runtime_arn:
        return handle_story_action(payload)

    # One stable AgentCore session per story. Story IDs are UUIDs, satisfying
    # AgentCore Runtime's session ID length requirement.
    if payload.get("action") == "start":
        payload = {**payload, "story_id": str(uuid.uuid4())}
        session_id = payload["story_id"]
    else:
        story = payload.get("story")
        if not isinstance(story, dict) or not story.get("id"):
            raise ValueError("A complete story is required")
        session_id = str(story["id"])

    response = None
    try:
        import boto3

        client = boto3.client("bedrock-agentcore", region_name=os.getenv("AWS_REGION"))
        response = client.invoke_agent_runtime(
            agentRuntimeArn=runtime_arn,
            runtimeSessionId=session_id,
            contentType="application/json",
            accept="application/json",
            payload=json.dumps(payload).encode("utf-8"),
        )
        body = response["response"].read()
        result = json.loads(body.decode("utf-8"))
    except Exception as exc:
        response = getattr(exc, "response", None)
        response_error = response.get("Error", {}) if isinstance(response, dict) else {}
        error_code = response_error.get("Code", type(exc).__name__)
        error_message = response_error.get("Message", str(exc))
        error_message = re.sub(r"sk-[A-Za-z0-9_-]{8,}", "[REDACTED]", str(error_message))
        error_message = re.sub(r"(?i)bearer\s+\S+", "Bearer [REDACTED]", error_message)
        logger.warning("AgentCore Runtime request failed (%s): %s", error_code, error_message[:300])
        raise StoryGenerationError("Story failed to generate") from exc
    finally:
        if response is not None:
            response_body = response.get("response")
            if response_body is not None:
                response_body.close()
    if not isinstance(result, dict):
        logger.warning("AgentCore Runtime returned a non-JSON-object response")
        raise StoryGenerationError("Story failed to generate")
    if result.get("error") == "Story failed to generate":
        logger.warning(
            "AgentCore Runtime returned a story-generation failure for action=%s, session=%s; "
            "inspect AgentCore Runtime logs for the generation error",
            payload.get("action"), session_id,
        )
        raise StoryGenerationError("Story failed to generate")
    if result.get("error"):
        logger.warning("AgentCore Runtime returned an application error: %s", str(result["error"])[:300])
        raise ValueError(str(result["error"]))
    if not isinstance(result.get("story"), dict):
        logger.warning("AgentCore Runtime response did not include a story object")
        raise StoryGenerationError("Story failed to generate")
    return result


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/health")
def health():
    return jsonify(status="ok")


@app.post("/api/start")
def start_story():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify(error="Request must be a JSON object."), 400
    try:
        return jsonify(_run_story_action({**payload, "action": "start"})["story"])
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except StoryGenerationError:
        return jsonify(error="Story failed to generate"), 503


def _advance(action: str):
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify(error="Request must be a JSON object."), 400
    try:
        return jsonify(_run_story_action({**payload, "action": action})["story"])
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except StoryGenerationError:
        return jsonify(error="Story failed to generate"), 503


@app.post("/api/choice")
def choose():
    return _advance("choice")


@app.post("/api/continue")
def continue_story():
    return _advance("continue")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "8000")), debug=False)
