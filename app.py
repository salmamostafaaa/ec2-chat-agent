"""
EC2 Chat Agent - Cloud Computing bonus
Chat UI (Streamlit) + free LLM with tool calling (Groq) + boto3.

Guardrails enforced IN CODE (not just in the prompt):
  1. micro/small instance types only
  2. exactly one instance per request (no count parameter exists at all)
  3. confirmation before any create / terminate (a real button, not the LLM)
  4. tags on every instance
"""
import getpass
import json
import os
import re

import boto3
import streamlit as st
from botocore.exceptions import ClientError, NoCredentialsError
from dotenv import load_dotenv
from groq import Groq

load_dotenv()  # reads GROQ_API_KEY (and optional settings) from the .env file

# ----------------------------- Config ---------------------------------------
REGION = os.getenv("AWS_DEFAULT_REGION", "us-east-1")
MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")

ALLOWED_TYPES = {"t2.micro", "t2.small", "t3.micro", "t3.small"}   # guardrail 1
DEFAULT_TYPE = "t3.micro"
AMI_PARAM = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
MANAGED_TAG_KEY, MANAGED_TAG_VALUE = "ManagedBy", "ec2-chat-agent"

SYSTEM_PROMPT = f"""You are an assistant that manages Amazon EC2 instances.
Tools: create_instance, terminate_instance, list_instances.
Rules:
- Only micro/small instance types are allowed ({', '.join(sorted(ALLOWED_TYPES))}). Default: {DEFAULT_TYPE}.
- Only ONE instance per request. If the user asks for more, explain and offer one.
- create_instance and terminate_instance do NOT run immediately: they prepare the
  action and the user must press a Confirm button. Never say an instance was created
  or terminated until you receive a message saying the user confirmed.
- If the user wants to terminate but gives no ID, call list_instances first.
- Reply in the same language the user writes in. Keep answers short."""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "create_instance",
            "description": "Prepare creation of exactly ONE EC2 instance (needs user confirmation).",
            "parameters": {
                "type": "object",
                "properties": {
                    "instance_type": {"type": "string", "enum": sorted(ALLOWED_TYPES)},
                    "name": {"type": "string", "description": "Name tag for the instance"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "terminate_instance",
            "description": "Prepare termination of one instance by ID (needs user confirmation).",
            "parameters": {
                "type": "object",
                "properties": {"instance_id": {"type": "string", "description": "e.g. i-0abc123..."}},
                "required": ["instance_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_instances",
            "description": "List instances created by this agent that are not terminated.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


# ----------------------------- AWS helpers ----------------------------------
def ec2():
    return boto3.client("ec2", region_name=REGION)


def get_ami_id():
    ssm = boto3.client("ssm", region_name=REGION)
    return ssm.get_parameter(Name=AMI_PARAM)["Parameter"]["Value"]


def describe_managed(instance_id=None):
    """Return instances carrying our ManagedBy tag (never terminated ones)."""
    filters = [
        {"Name": f"tag:{MANAGED_TAG_KEY}", "Values": [MANAGED_TAG_VALUE]},
        {"Name": "instance-state-name", "Values": ["pending", "running", "stopping", "stopped"]},
    ]
    kwargs = {"Filters": filters}
    if instance_id:
        kwargs["InstanceIds"] = [instance_id]
    out = []
    for r in ec2().describe_instances(**kwargs)["Reservations"]:
        for i in r["Instances"]:
            tags = {t["Key"]: t["Value"] for t in i.get("Tags", [])}
            out.append({
                "id": i["InstanceId"],
                "type": i["InstanceType"],
                "state": i["State"]["Name"],
                "public_ip": i.get("PublicIpAddress", "none"),
                "name": tags.get("Name", ""),
            })
    return out


def do_create(instance_type, name):
    client = ec2()
    res = client.run_instances(
        ImageId=get_ami_id(),
        InstanceType=instance_type,
        MinCount=1,          # guardrail 2: always exactly one
        MaxCount=1,
        TagSpecifications=[{                      # guardrail 4: tags on every instance
            "ResourceType": "instance",
            "Tags": [
                {"Key": "Name", "Value": name},
                {"Key": MANAGED_TAG_KEY, "Value": MANAGED_TAG_VALUE},
                {"Key": "Project", "Value": "CloudComputingBonus"},
                {"Key": "Owner", "Value": getpass.getuser()},
            ],
        }],
    )
    iid = res["Instances"][0]["InstanceId"]
    client.get_waiter("instance_running").wait(InstanceIds=[iid])
    inst = client.describe_instances(InstanceIds=[iid])["Reservations"][0]["Instances"][0]
    return {
        "id": iid,
        "type": inst["InstanceType"],
        "state": inst["State"]["Name"],
        "public_ip": inst.get("PublicIpAddress", "none"),
        "private_ip": inst.get("PrivateIpAddress", "none"),
    }


def do_terminate(instance_id):
    ec2().terminate_instances(InstanceIds=[instance_id])
    return {"id": instance_id, "state": "shutting-down"}


# ----------------------------- Guardrail validation -------------------------
def validate_create(args):
    itype = str(args.get("instance_type") or DEFAULT_TYPE).lower().strip()
    if itype not in ALLOWED_TYPES:
        return None, f"Instance type '{itype}' is not allowed. Allowed: {sorted(ALLOWED_TYPES)}"
    name = re.sub(r"[^A-Za-z0-9 _.\-]", "", str(args.get("name") or "ec2-agent-instance"))[:50].strip()
    return {"instance_type": itype, "name": name or "ec2-agent-instance"}, None


def validate_terminate(args):
    iid = str(args.get("instance_id", "")).strip()
    if not re.fullmatch(r"i-[0-9a-f]{8,17}", iid):
        return None, "Invalid instance ID format."
    try:
        found = describe_managed(iid)
    except ClientError:
        found = []
    if not found:
        return None, "That instance was not created by this agent (or is already terminated). Refusing."
    return {"instance_id": iid}, None


# ----------------------------- Tool dispatcher ------------------------------
def handle_tool(name, args):
    """create/terminate only PREPARE an action; the UI button executes it."""
    try:
        if name == "list_instances":
            return {"instances": describe_managed()}

        if st.session_state.pending:
            return {"error": "Another action is already waiting for confirmation."}

        if name == "create_instance":
            clean, err = validate_create(args)
            if err:
                return {"error": err}
            st.session_state.pending = {"action": "create", **clean}
            return {"status": "waiting_for_user_confirmation", "details": clean}

        if name == "terminate_instance":
            clean, err = validate_terminate(args)
            if err:
                return {"error": err}
            st.session_state.pending = {"action": "terminate", **clean}
            return {"status": "waiting_for_user_confirmation", "details": clean}

        return {"error": f"Unknown tool {name}"}
    except (ClientError, NoCredentialsError) as e:
        return {"error": f"AWS error: {e}"}


# ----------------------------- LLM loop -------------------------------------
def run_agent(client, user_text):
    msgs = st.session_state.llm
    msgs.append({"role": "user", "content": user_text})
    for _ in range(5):
        resp = client.chat.completions.create(
            model=MODEL,
            messages=[{"role": "system", "content": SYSTEM_PROMPT}] + msgs,
            tools=TOOLS,
            tool_choice="auto",
            temperature=0.2,
        )
        m = resp.choices[0].message
        if not m.tool_calls:
            text = m.content or ""
            msgs.append({"role": "assistant", "content": text})
            return text
        msgs.append({
            "role": "assistant",
            "content": m.content or "",
            "tool_calls": [
                {"id": tc.id, "type": "function",
                 "function": {"name": tc.function.name, "arguments": tc.function.arguments or "{}"}}
                for tc in m.tool_calls
            ],
        })
        for tc in m.tool_calls:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            result = handle_tool(tc.function.name, args)
            msgs.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(result)})
    return "Sorry, I couldn't finish that request. Please try again."


# ----------------------------- UI -------------------------------------------
st.set_page_config(page_title="EC2 Chat Agent", page_icon="☁️")
st.title("☁️ EC2 Chat Agent")

for key, default in (("chat", []), ("llm", []), ("pending", None)):
    st.session_state.setdefault(key, default)

with st.sidebar:
    st.header("Setup")
    groq_key = os.getenv("GROQ_API_KEY") or st.text_input("Groq API key", type="password")
    st.caption(f"Region: {REGION} | Allowed types: {', '.join(sorted(ALLOWED_TYPES))}")
    try:
        ident = boto3.client("sts", region_name=REGION).get_caller_identity()
        st.success("AWS credentials OK")
    except Exception:
        st.error("AWS credentials missing/expired. Update ~/.aws/credentials from AWS Academy.")
    if st.button("Clear chat"):
        st.session_state.chat, st.session_state.llm, st.session_state.pending = [], [], None
        st.rerun()

if not groq_key:
    st.info("Enter your Groq API key in the sidebar to start.")
    st.stop()

llm_client = Groq(api_key=groq_key)

for role, text in st.session_state.chat:
    with st.chat_message(role):
        st.markdown(text)

# Confirmation box (guardrail 3) - the real action only runs from these buttons
pending = st.session_state.pending
if pending:
    if pending["action"] == "create":
        st.warning(f"Create ONE **{pending['instance_type']}** instance named **{pending['name']}**?")
    else:
        st.warning(f"Terminate instance **{pending['instance_id']}**? This cannot be undone.")
    c1, c2 = st.columns(2)
    if c1.button("✅ Confirm", use_container_width=True):
        try:
            with st.spinner("Working on it..."):
                if pending["action"] == "create":
                    res = do_create(pending["instance_type"], pending["name"])
                    msg = (f"✅ Instance created.\n\n- ID: `{res['id']}`\n- Type: {res['type']}\n"
                           f"- Public IP: `{res['public_ip']}`\n- Private IP: `{res['private_ip']}`")
                else:
                    res = do_terminate(pending["instance_id"])
                    msg = f"✅ Termination started for `{res['id']}`."
        except (ClientError, NoCredentialsError) as e:
            msg = f"❌ AWS error: {e}"
        st.session_state.chat.append(("assistant", msg))
        st.session_state.llm.append({"role": "user", "content": f"[SYSTEM EVENT] The user pressed Confirm. Result: {msg}"})
        st.session_state.pending = None
        st.rerun()
    if c2.button("❌ Cancel", use_container_width=True):
        st.session_state.chat.append(("assistant", "Cancelled. Nothing was changed."))
        st.session_state.llm.append({"role": "user", "content": "[SYSTEM EVENT] The user pressed Cancel. Nothing was done."})
        st.session_state.pending = None
        st.rerun()

prompt = st.chat_input("e.g. create a small instance called web-test", disabled=bool(pending))
if prompt:
    st.session_state.chat.append(("user", prompt))
    with st.chat_message("user"):
        st.markdown(prompt)
    try:
        with st.spinner("Thinking..."):
            reply = run_agent(llm_client, prompt)
    except Exception as e:
        reply = f"⚠️ LLM error: {e}"
    st.session_state.chat.append(("assistant", reply))
    st.rerun()
