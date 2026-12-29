# Story Forge

### Every choice opens a new path.

Story Forge is a browser-based choose-your-own-adventure. It builds a clear, evolving story from the genre, character name, and choices the reader makes. Scenes are short, some moments let the narration continue without a choice, and each story works toward an ending.

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/Web-Flask-000000?logo=flask&logoColor=white)](https://flask.palletsprojects.com/)
[![Strands Agents](https://img.shields.io/badge/Agents-Strands-5B5BD6)](https://strandsagents.com/)
[![Amazon Bedrock AgentCore](https://img.shields.io/badge/Runtime-Amazon%20Bedrock%20AgentCore-FF9900?logo=amazonaws&logoColor=white)](https://aws.amazon.com/bedrock/agentcore/)

<p align="center">
  <a href="https://st-9e6d9400d8ca445fab14afb8a9d5447d.ecs.us-east-2.on.aws/">
    <img src="https://img.shields.io/badge/%E2%96%B6%20TRY%20STORY%20FORGE-Live%20app-2d6656?style=for-the-badge" alt="▶ Try Story Forge live">
  </a>
</p>

[What it does](#what-it-does) | [See it in action](#see-it-in-action) | [Why it uses agents](#why-it-uses-agents) | [Architecture](#architecture) | [Quick start](#quick-start) | [AWS deployment](#aws-deployment) | [Security](#security)

## What it does

- Start a **mystery**, **fantasy**, or **sci-fi** story, with an optional character name.
- Read one short scene at a time, with narration direction to help set the voice.
- Make a choice when the moment calls for one. Decision scenes have two to four choices. Quieter transitions can continue with no choice.
- Follow a story with a goal, a central question, clues and items, a running summary, and a planned resolution.
- Start a new story at any time.

Story Forge uses OpenAI through the Strands Agents SDK. Its AgentCore Runtime runs the story backend in AWS, while ECS Express Mode hosts the Flask website and API.

## See it in action

Try the [live Story Forge app](https://st-9e6d9400d8ca445fab14afb8a9d5447d.ecs.us-east-2.on.aws/). Choose a genre, enter a name if you like, and begin. Each choice sends the full story and current state to the backend. The next scene reflects the established events and the choice you made. Some scenes show a **Continue story** action instead of a choice list. To run the browser app locally, use the [Quick start](#quick-start) steps.

The local demo mode follows a small deterministic story path without requiring AWS or an OpenAI key. OpenAI mode generates scenes from the story so far.

## Why it uses agents

Each turn runs through a Strands story generator and a separate Strands reviewer. The generator receives the genre, character, current location, collected clues and items, story premise, goal, central question, arc plan, and ordered scene and choice history. It returns structured output with the scene, choices, narration direction, and proposed state updates.

Application code validates the structure and state updates. The reviewer checks continuity, whether choices fit the scene, cause and effect, clarity, and progress toward the ending. A turn gets up to three generation attempts. If no version passes, Story Forge returns **"Story failed to generate"** and keeps the prior story state.

The story has an eight-chapter limit and a clear finale. The final scene resolves the central question and has no choices.

## Architecture

Story Forge has two useful architecture views. The agent flow explains how one turn is produced and checked. The deployment view shows where the browser app and story backend run in AWS.

### Agent flow

<p align="center">
  <img src="assets/storyforge-agent-flow.svg" alt="Story Forge agent flow: the story workflow supplies story history to a Strands generator, validates the result, sends it to a Strands reviewer, and commits state only after approval. Failed checks loop for up to three attempts." width="100%">
</p>

Each turn starts from the full story state and ordered history. That context carries established facts into the writer prompt. Application validation checks the structured response, and the reviewer checks whether the scene fits the story and moves it toward resolution. The workflow applies state updates only after a candidate passes.

### AWS deployment

<p align="center">
  <img src="assets/storyforge-aws-deployment.svg" alt="Story Forge AWS deployment: CodeBuild builds the web container from GitHub and pushes it to ECR; ECS Express Mode serves the browser app and invokes AgentCore Runtime, which uses AgentCore Memory, AgentCore Identity, and the OpenAI model API." width="100%">
</p>

The browser sends the complete story object with each choice or continue request. ECS runs the Flask website and API. The AgentCore Runtime hosts the story workflow, generator, and reviewer. Runtime sessions are also recorded in AgentCore Memory, and the Runtime obtains the OpenAI key through AgentCore Identity.

### Code map

- `app.py` serves the page and JSON API. It generates locally by default and calls AgentCore Runtime when `AGENTCORE_RUNTIME_ARN` is configured.
- `story_flow.py` validates requests and applies story state updates.
- `story_agent.py` defines the Strands generator and reviewer, structured output models, and demo path.
- `agentcore_runtime.py` is the AgentCore Runtime entry point.
- `templates/` and `static/` contain the responsive browser interface.
- `Dockerfile.web` packages the Flask app for ECS.
- `buildspec.yml` tells CodeBuild to build the web image and push it to ECR.
- `agentcore/` contains the AgentCore CLI configuration and CDK setup for Runtime and Memory.

## Quick start

Requires Python 3.10 or newer. In Windows Command Prompt, from the project folder:

```cmd
python -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install -r requirements.txt
copy .env_example .env
notepad .env
python app.py
```

Open <http://127.0.0.1:8000>.

For the deterministic demo, set this in `.env`:

```dotenv
STORYPATHS_DEMO=1
```

For locally generated stories, use your OpenAI key in `.env`:

```dotenv
STORYPATHS_DEMO=0
OPENAI_API_KEY=your_api_key_here
OPENAI_MODEL_ID=gpt-6.2-sol
```

`OPENAI_MODEL_ID` is optional and defaults to `gpt-6.2-sol`. If `AGENTCORE_RUNTIME_ARN` is set, Flask forwards story requests to AgentCore Runtime instead of generating them locally.

## AWS deployment

Story Forge uses two AWS components. AgentCore Runtime runs the Strands story backend and its Memory resource. ECS Express Mode runs the Flask site and API on Fargate. The browser calls Flask, and Flask invokes the Runtime with its ECS task role.

### Deploy the Runtime

The AgentCore CLI configuration is in `agentcore/`. The Runtime uses CodeZip and points to the existing `agentcore_runtime.py`, `story_flow.py`, and `story_agent.py` files.

Store the OpenAI key in an AgentCore Identity API-key credential provider named `openai`. The Runtime configuration uses `AGENTCORE_OPENAI_CREDENTIAL_PROVIDER=openai`, `OPENAI_MODEL_ID=gpt-6.2-sol`, and `STORYPATHS_DEMO=0`. From the project root, deploy and copy the Runtime ARN from the status output:

```cmd
agentcore build
agentcore deploy
agentcore status --json
```

Use the ARN whose resource type is `runtime` for `AGENTCORE_RUNTIME_ARN` in ECS.

### Build the web image with CodeBuild

The ECR repository for this project is `storypaths-web`. CodeBuild reads the GitHub source, builds `Dockerfile.web`, and pushes `latest` plus a numbered `build-N` tag to ECR. The numbered tag is useful for choosing a specific build in ECS.

1. Push the project files, including `Dockerfile.web` and `buildspec.yml`, to the GitHub branch CodeBuild will use. `.env` is ignored by Git and must not be committed.
2. In the AWS console, select `us-east-2` and create a CodeBuild project using the GitHub repository and branch.
3. Use an x86_64 managed Linux container environment, enable privileged mode, and set the buildspec file to `buildspec.yml`.
4. Give the CodeBuild service role `ecr:GetAuthorizationToken` on `*`, plus `ecr:BatchCheckLayerAvailability`, `ecr:InitiateLayerUpload`, `ecr:UploadLayerPart`, `ecr:CompleteLayerUpload`, and `ecr:PutImage` on the `storypaths-web` ECR repository. Keep the CloudWatch Logs permissions created by the CodeBuild wizard.
5. Start a build. Confirm the logs report a pushed `build-N` image, then use that tag in ECS.

### Run the site with ECS Express Mode

Create or update an ECS Express Mode service using the ECR image. Set the container port to `8080` and health check path to `/health`. Add these environment variables:

```text
AWS_REGION=us-east-2
STORYPATHS_DEMO=0
AGENTCORE_RUNTIME_ARN=<your AgentCore Runtime ARN>
```

The **task execution role** lets ECS pull the ECR image and write logs. The separate **task role** gives the Flask app permission to call AgentCore. Grant `bedrock-agentcore:InvokeAgentRuntime` to the Runtime and its `DEFAULT` endpoint ARN. Let ECS create its infrastructure role if one does not already exist.

## Security

- Keep `.env` local. It is ignored by Git. Never put the OpenAI key in source, the browser, or the web container.
- For AWS, AgentCore Identity retrieves the OpenAI credential at Runtime. The ECS app receives the Runtime ARN and Region, then uses its task role to invoke the Runtime.
- Give CodeBuild, ECS execution, ECS task, and AgentCore Runtime roles only the permissions each one needs.
- The prototype has no login or request rate limit. Add access controls before sharing the public URL broadly.

## Deployment notes

The Runtime and web service are separate deployments. CodeBuild creates the web image in ECR. ECS Express Mode runs that image and provisions the web service resources. No AWS resources are created by this repository’s build instructions.

See the [AgentCore Runtime permissions guide](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-permissions.html), [AgentCore observability guide](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability-service-provided.html), and [ECS Express Mode console guide](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/express-service-first-run.html).
