"""A stand-in for the claude CLI that speaks its stream-json protocol.

Each user message is answered according to its text:
- "ask NAME": asks permission for Bash, then reports the answer
- "question": asks an AskUserQuestion question
- "cancelme": asks permission, then withdraws the request
- "big": a very long reply
- "crash": exits with code 3
- containing "slowturn": waits for the next message and folds it into this turn
  (one result for both), like the real CLI does with a message sent during a tool call
- anything else: echoes it back
"""
import json
import sys
import uuid

argv = sys.argv[1:]
sid = argv[argv.index("--session-id") + 1] if "--session-id" in argv else argv[argv.index("--resume") + 1]
resumed = "--resume" in argv
replay = "--replay-user-messages" in argv


def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def text(t):
    out({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [{"type": "text", "text": t}]}})


def result():
    out({"type": "result", "subtype": "success", "is_error": False, "session_id": sid})


def control(request):
    rid = str(uuid.uuid4())
    out({"type": "control_request", "request_id": rid, "request": request})
    while True:
        msg = json.loads(sys.stdin.readline())
        if msg.get("type") == "control_response" and msg["response"]["request_id"] == rid:
            return msg["response"]["response"]


out({"type": "system", "subtype": "init", "session_id": sid})
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("type") == "control_request":
        sub = msg["request"]["subtype"]
        if sub == "interrupt":
            out({"type": "control_response", "response": {"subtype": "success", "request_id": msg["request_id"]}})
        elif sub == "set_model":
            model = msg["request"]["model"]
            if model == "bogus":
                out({"type": "control_response", "response": {"subtype": "error", "request_id": msg["request_id"], "error": "unknown model bogus"}})
            else:
                out({"type": "control_response", "response": {"subtype": "success", "request_id": msg["request_id"], "response": {"model": "claude-" + model}}})
        elif sub == "set_permission_mode":
            out({"type": "control_response", "response": {"subtype": "success", "request_id": msg["request_id"], "response": {"mode": msg["request"]["mode"]}}})
        continue
    if msg.get("type") != "user":
        continue
    if replay:
        out({**msg, "isReplay": True})
    body = msg["message"]["content"]
    if isinstance(body, list):
        kinds = ",".join(b["type"] for b in body)
        texts = " ".join(b.get("text", "") for b in body if b["type"] == "text")
        text(f"blocks:{kinds}|{texts}")
        result()
        continue
    if body.startswith("ask"):
        out({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "rm x"}}]}})
        r = control({"subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "rm x"}})
        text(f"{r['behavior']}:{r.get('message', '')}")
    elif body == "question":
        q = {"question": "Which colour?", "options": [{"label": "Red"}, {"label": "Blue"}]}
        r = control({"subtype": "can_use_tool", "tool_name": "AskUserQuestion", "input": {"questions": [q]}})
        text("answer:" + r["updatedInput"]["answers"]["Which colour?"])
    elif body == "cancelme":
        rid = str(uuid.uuid4())
        out({"type": "control_request", "request_id": rid, "request": {"subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "sleep 1"}}})
        import time
        time.sleep(0.5)
        out({"type": "control_cancel_request", "request_id": rid})
        text("cancelled")
    elif body == "agent":
        aid = "toolu_agent1"
        out({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [{"type": "tool_use", "id": aid, "name": "Agent", "input": {"description": "Find the bug", "subagent_type": "Explore", "prompt": "x"}}]}})
        out({"type": "system", "subtype": "task_started", "task_id": "t1", "tool_use_id": aid, "description": "Find the bug"})
        out({"type": "assistant", "parent_tool_use_id": aid, "message": {"content": [{"type": "tool_use", "id": "toolu_n1", "name": "Grep", "input": {"pattern": "submit"}}]}})
        out({"type": "user", "parent_tool_use_id": aid, "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_n1", "content": "form.js:12"}]}})
        out({"type": "system", "subtype": "task_notification", "task_id": "t1", "tool_use_id": aid, "status": "completed", "output_file": "/tmp/agent.log"})
        out({"type": "user", "parent_tool_use_id": None, "message": {"content": [{"type": "tool_result", "tool_use_id": aid, "content": [{"type": "text", "text": "The handler is attached twice in form.js:12."}]}]}})
        text("found it")
    elif body == "tools":
        for i in range(3):
            out({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [{"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": f"step {i}"}}]}})
        out({"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {"five_hour": {"utilization": 0.43, "resetsAt": 1795811400, "status": "allowed"}}}})
    elif body == "bigedit":
        r = control({"subtype": "can_use_tool", "tool_name": "Edit", "input": {"file_path": "/x/app.py", "old_string": "a\n", "new_string": "line\n" * 600}})
        text(f"{r['behavior']}:")
    elif body == "planexit":
        r = control({"subtype": "can_use_tool", "tool_name": "ExitPlanMode", "input": {"plan": "do it"}})
        out({"type": "system", "subtype": "status", "permissionMode": "default"})
        text(f"{r['behavior']}:")
    elif body.startswith("write "):
        r = control({"subtype": "can_use_tool", "tool_name": "Write", "input": {"file_path": body[6:], "content": "NEW CONTENT"}})
        text(f"{r['behavior']}:")
    elif "slowturn" in body:
        out({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [{"type": "tool_use", "id": "ts", "name": "Bash", "input": {"command": "sleep 300"}}]}})
        folded = json.loads(sys.stdin.readline())  # arrives while the tool runs
        if replay:
            out({**folded, "isReplay": True})
        out({"type": "user", "parent_tool_use_id": None, "message": {"content": [{"type": "tool_result", "tool_use_id": "ts", "content": ""}]}})
        text("slow done, also answered: " + folded["message"]["content"].split("\n")[1])
    elif body == "big":
        text("ħ" * 30000)
    elif body == "crash":
        sys.exit(3)
    elif body == "giant":
        sys.stdout.write("x" * (65 * 1024 * 1024) + "\n")
        sys.stdout.flush()
        import time
        time.sleep(60)
    elif body == "orphan":
        import subprocess
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])  # keeps stdout open
        sys.exit(4)
    else:
        text(("resumed " if resumed else "") + "echo:" + body)
    result()
