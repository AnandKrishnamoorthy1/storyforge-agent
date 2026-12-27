# StoryPaths

A small browser-based choose-your-own-adventure prototype. Pick mystery, fantasy, or sci-fi, optionally name your character, then shape each short scene with two to four choices when the scene calls for a decision. Some scenes are narration-only. A Strands story agent generates each scene and a focused Strands reviewer checks continuity, choice fit, cause and effect, story direction, and clarity using an OpenAI model. Each request includes the genre, character name, current choice, tracked state, the stable story arc, and the complete ordered history of scenes and choices.

## Run locally

Requires Python 3.10 or newer.

```cmd
cd /d C:\AI_Agents\storyforge-agent
python -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt
python app.py
```

Before starting the app, open `.env` and add your OpenAI API key. Open <http://127.0.0.1:8000>. To try the deterministic demo, set `STORYPATHS_DEMO=1` in `.env`; it needs no API key. Only OpenAI mode generates new scenes from story inputs and choices.

## Use OpenAI generated stories

The app loads settings from `.env` at startup. The local `.env` file is ignored by Git. If you need to recreate it, copy `.env_example` to `.env`, then replace the placeholder with your key. Keep the key private and never commit `.env`.

```dotenv
STORYPATHS_DEMO=0
OPENAI_API_KEY=your_api_key_here
OPENAI_MODEL_ID=gpt-6.2-sol
```

`OPENAI_MODEL_ID` is optional; it defaults to `gpt-6.2-sol`. In OpenAI mode, a scene must pass both structured validation and a five-part quality review. Each user action gets up to three total scene-generation attempts; the reviewer requires a score of at least 4/5 in every category. If all attempts fail, the API returns `Story failed to generate`, and the current story remains unchanged. The app does not silently replace a failed OpenAI scene with demo content. Set `STORYPATHS_DEMO=1` to choose the deterministic demo explicitly. The quality review adds an extra model call and some latency; the terminal logs attempt details without returning them to the browser.

## Architecture and story state

### Request flow

The story engine is shared. Locally, Flask calls it directly. In AWS, ECS Express Mode runs the Flask website/API on Fargate; Flask invokes AgentCore Runtime, which runs the same story logic and uses AgentCore Memory and Identity.

```mermaid
flowchart LR
    subgraph Local[Local development]
        Browser1[Browser UI<br/>templates + static] --> Flask1[Flask web app<br/>app.py]
        Flask1 --> Flow1[Story flow<br/>story_flow.py]
        Flow1 --> Engine1[Story agent and reviewer<br/>story_agent.py]
    end

    subgraph AWS[AWS deployment - intended]
        Browser2[Browser UI] --> Web[ECS Express Mode<br/>Fargate + Flask app]
        Web -->|IAM authenticated invocation| Runtime[AgentCore Runtime<br/>agentcore_runtime.py]
        Runtime --> Flow2[Story flow<br/>story_flow.py]
        Flow2 --> Engine2[Story agent and reviewer<br/>story_agent.py]
        Runtime -. session history .-> Memory[AgentCore Memory]
        Runtime -. model key .-> Identity[AgentCore Identity]
        Runtime -. built-in telemetry .-> Obs[AgentCore Observability / CloudWatch]
        Engine2 --> Model[OpenAI model API]
    end
```

- `app.py` serves the page and JSON endpoints. It uses local story generation by default and forwards requests to AgentCore Runtime when `AGENTCORE_RUNTIME_ARN` is configured. It does not keep session data in a process-local dictionary; the browser sends the complete story object with each choice/continue request.
- `story_flow.py` validates a start/choice/continue request, updates the structured story state, and returns the current story.
- `story_agent.py` owns the Strands story generator and focused reviewer, OpenAI model provider, Pydantic structured output schemas, state updates, and demo content.
- `agentcore_runtime.py` is the AgentCore Runtime entrypoint. It connects the story flow to AgentCore Memory for session history.
- `templates/index.html` and `static/` provide the responsive browser UI.

The application tracks a stable story premise, protagonist goal, central question, arc plan, location, cumulative clues and items, a short event summary, and every scene/choice event in order. The complete story object travels with each browser request, so Flask instances do not need local session storage. AgentCore Memory also records the Runtime session for continuity and recall; the explicit story object remains the source of truth for plot facts. Decision scenes have two to four distinct choices; occasional narration-only transitions have no choices and a Continue button. Stories have an eight-chapter limit and a clear finale. Each scene includes a narration voice direction.

## Amazon Bedrock AgentCore Runtime

`agentcore_runtime.py` is a separate, stateless Runtime entrypoint. It accepts one JSON invocation with `action` set to `start`, `choice`, or `continue`. For later turns, send the complete `story` object returned by the previous invocation. That object contains the location, clues, items, stable premise, summary, and ordered event history, so continuity does not depend on a warm Runtime instance. A failed generation returns `{"error":"Story failed to generate"}` and does not return a partial story.

The Runtime hosts the story agent; it does not host the Flask browser page. ECS Express Mode hosts Flask and the UI, and Flask invokes the Runtime using its task role. The browser only calls Flask, so it never receives AWS credentials or a model key.

This project currently uses OpenAI through Strands. AgentCore Runtime hosts the code; it does not change the model provider to Bedrock. Locally, put `OPENAI_API_KEY` in `.env`. In AWS, store the OpenAI key in an AgentCore Identity API-key credential provider (for example, named `openai`) and set `AGENTCORE_OPENAI_CREDENTIAL_PROVIDER=openai` in the Runtime environment. Grant the Runtime workload identity access to that provider. The key is retrieved through AgentCore Identity at invocation time; it is never placed in the browser or container image.

AgentCore Runtime supplies built-in session metrics and CloudWatch-backed observability. The AgentCore CLI also configures the Runtime and its Memory resource. This project does not create a separate monitoring server or custom metrics stack. AWS requires a one-time CloudWatch Transaction Search setup to view the full AgentCore dashboard. Some detailed code-level spans require optional OpenTelemetry instrumentation; the baseline AgentCore metrics and logs are service-provided. [AgentCore observability details](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability-service-provided.html)

### Deploy the agent and web app

This repository is prepared for two managed AWS components: AgentCore Runtime for the Strands story agent, and ECS Express Mode (ECS on Fargate) for the Flask website/API. App Runner is not used. ECS Express Mode requires a container image in ECR plus IAM execution and infrastructure roles; it configures the web URL, HTTPS load balancer, scaling, networking, and monitoring. See the [ECS Express Mode overview](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/express-service-overview.html).

Prerequisites are Python 3.12 for the AgentCore Runtime (the Flask app itself supports Python 3.10+), Node.js 20.12+, npm, `uv`, AWS CLI, and AWS credentials with deployment permissions. A local container engine is optional when using CodeBuild. The AgentCore Runtime uses CodeZip and does not need a local container engine. Check the local AWS setup before starting:

```cmd
aws sts get-caller-identity
aws configure get region
node --version
uv --version
```

#### 1. Set up AgentCore Runtime and Memory

Install the AgentCore CLI:

```cmd
npm.cmd install -g @aws/agentcore
agentcore --version
```

The AgentCore CLI project configuration and CDK app are included in this repository under `agentcore/`. The Runtime uses the existing `agentcore_runtime.py`, `story_flow.py`, and `story_agent.py`; there is no second copy of the story logic and no need to run `agentcore create` again. The root `pyproject.toml` declares the Runtime dependencies and entry point, while `agentcore/agentcore.json` declares the CodeZip Runtime and Memory resource. The Runtime uses CodeZip, so the website's `Dockerfile.web` is not mistaken for its own container build.

For a local Runtime smoke run without AWS resources, create `agentcore/.env.local` with:

```dotenv
STORYPATHS_DEMO=1
AWS_REGION=us-east-2
```

Then start the AgentCore local development server from the repository root. This uses the deterministic demo story and skips the not-yet-created Memory resource:

```cmd
cd /d C:\AI_Agents\storyforge-agent
agentcore dev
```

Before deploying, add an AgentCore Identity API-key credential provider named `openai` and store the OpenAI key there. The Runtime configuration sets `AGENTCORE_OPENAI_CREDENTIAL_PROVIDER=openai`, `OPENAI_MODEL_ID=gpt-6.2-sol`, and `STORYPATHS_DEMO=0`; the CDK stack grants the Runtime access to that provider and its backing Secrets Manager secret. Never put the key in `agentcore.json`, source code, or the container image. Then, from the repository root, run:

```cmd
agentcore dev
agentcore build
agentcore deploy
agentcore status --json
```

The CLI reads the AWS identity and Region already configured for your profile; no account ID or credentials are committed to this project. Copy the Runtime ARN from the status output for the ECS task environment variable `AGENTCORE_RUNTIME_ARN`. The ECS task role needs `bedrock-agentcore:InvokeAgentRuntime` permission for that Runtime.

#### 2. Build and deploy the Flask website/API

The [Dockerfile.web](Dockerfile.web) packages Flask plus the templates and static files. This repository includes [buildspec.yml](buildspec.yml), which tells AWS CodeBuild to build that Dockerfile and push two tags (`latest` and `build-N`) to the existing `storypaths-web` ECR repository. The build runs in AWS; Podman or Docker is not required on your computer.

To build the image with CodeBuild:

1. Commit and push the desired StoryPaths files, including `Dockerfile.web` and `buildspec.yml`, to the GitHub branch CodeBuild will use. Do not commit `.env` or credentials. CodeBuild can only build source that is available in the connected repository; uncommitted local edits are not included.
2. In the AWS console, select `us-east-2`, open **CodeBuild**, and create a build project with the GitHub repository as its source. Connect GitHub if prompted, and choose the branch containing the build files.
3. Select a managed Linux build image, use the buildspec file at the repository root, and enable **Privileged** mode in the environment settings. Docker-in-Docker needs privileged mode to build the web image.
4. Use or create a CodeBuild service role. Grant it `ecr:GetAuthorizationToken` on `*`, and `ecr:BatchCheckLayerAvailability`, `ecr:InitiateLayerUpload`, `ecr:UploadLayerPart`, `ecr:CompleteLayerUpload`, and `ecr:PutImage` on `arn:aws:ecr:us-east-2:YOUR_ACCOUNT_ID:repository/storypaths-web`. The role also needs the CloudWatch Logs permissions the CodeBuild wizard normally adds.
5. Start a build. In its logs, confirm the final `Pushed image ...:build-N` message, then in ECR verify that `storypaths-web` contains both `latest` and the numbered build tag. Use the numbered tag for ECS so future builds do not silently change the selected image.

Then create the ECS Express Mode service in the ECS console using the ECR image URI ending in the `build-N` tag. Set the container port to `8080`, health check path to `/health`, and add `AGENTCORE_RUNTIME_ARN` and `AWS_REGION=us-east-2` as environment variables. Attach a task role with permission to invoke the Runtime. The ECS execution role pulls the image; the task role lets Flask call AgentCore. The browser calls Flask and never receives AWS credentials or the model key.

These deployment steps are instructions; they do not create AWS resources automatically. Check the account and Region for resources that already exist before creating anything, so you do not create duplicates. Do not paste AWS credentials or model keys into chat. Review the [AgentCore Runtime permissions](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-permissions.html) and [ECS Express Mode setup](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/express-service-first-run.html) before deployment.
