# EC2 Chat Agent

A chat-based AI agent that creates and terminates Amazon EC2 instances from plain-language requests.

Built for the Cloud Computing course bonus (AWS Academy Learner Lab).

## Features
- Natural-language requests, e.g. "create a small instance called web-test"
- Free LLM with tool calling (Groq)
- Chat interface built with Streamlit
- Returns the instance ID and IP after creation
- Terminate by ID or by asking "terminate it"
- Guardrails enforced in code (not only in the prompt)

## How It Works
```
User  ->  Streamlit chat  ->  LLM (Groq, tool calling)  ->  Python guardrails  ->  boto3  ->  EC2
                                                                   ^
                                                    Confirm / Cancel button
```
1. The LLM turns the request into a tool call (`create_instance`, `terminate_instance`, `list_instances`).
2. The code validates the call against the guardrails.
3. For create/terminate, the action is only **prepared**. The user must press **Confirm** in the UI.
4. Only after confirmation does boto3 touch AWS.

## Guardrails
| Requirement | Implementation |
|---|---|
| micro/small only | `ALLOWED_TYPES` whitelist (`t2.micro`, `t2.small`, `t3.micro`, `t3.small`) checked before any AWS call |
| One instance per request | No count parameter exists; `MinCount=MaxCount=1` |
| Confirmation before create/terminate | The LLM cannot execute actions; a Streamlit button does |
| Tags on every instance | `Name`, `ManagedBy`, `Project`, `Owner` set at launch |

Extra safety: terminate only works on instances carrying the `ManagedBy=ec2-chat-agent` tag, so the agent cannot terminate anything it did not create.

## Requirements
- Python 3.10+
- An AWS Academy Learner Lab (or any AWS account with EC2 permissions)
- A free Groq API key: https://console.groq.com

## Setup

### 1) Clone and install
```
git clone https://github.com/<your-username>/ec2-chat-agent.git
cd ec2-chat-agent
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

### 2) Configure the Groq key
Copy `.env.example` to `.env` and fill in your key:
```
GROQ_API_KEY=gsk_your_key_here
GROQ_MODEL=openai/gpt-oss-20b
```
`GROQ_MODEL` is optional (default: `llama-3.3-70b-versatile`).

### 3) Configure AWS credentials
In the Learner Lab: **Start Lab** > **AWS Details** > **Show** (AWS CLI). Paste the block into `%USERPROFILE%\.aws\credentials`:
```
[default]
aws_access_key_id=...
aws_secret_access_key=...
aws_session_token=...
```
And create `%USERPROFILE%\.aws\config`:
```
[default]
region=us-east-1
```
Both files must have **no** `.txt` extension. Academy credentials expire when the lab stops, so refresh them each session.

### 4) Run
```
streamlit run app.py
```
Open http://localhost:8501. The sidebar should show "AWS credentials OK".

## Example Session
1. `create a small instance called demo` -> click **Confirm** -> get ID and IP
2. `create 3 instances` -> refused, one instance offered
3. `create a large instance` -> rejected (type not allowed)
4. `list my instances` -> shows instances created by the agent
5. `terminate it` -> click **Confirm** -> instance terminated

## Project Structure
```
.
├── app.py              # Streamlit UI, LLM loop, guardrails, boto3 logic
├── requirements.txt
├── .env.example        # template for your Groq key
├── .gitignore          # keeps .env and venv out of Git
└── README.md
```

## Troubleshooting
| Problem | Fix |
|---|---|
| `NoCredentialsError` | Check that the files are named `credentials` and `config` (no `.txt`) |
| `ExpiredToken` / `AuthFailure` | Start Lab again and update the credentials file |
| `UnauthorizedOperation` on SSM | Replace `get_ami_id()` with a fixed AMI ID from the EC2 console |
| Model not found | Check current models in the Groq console and set `GROQ_MODEL` in `.env` |
| `streamlit` not recognized | Activate the venv: `venv\Scripts\activate` |

## Security Notes
- Never commit `.env` or your AWS credentials.
- Stop or terminate test instances when you finish to save Learner Lab credits.
