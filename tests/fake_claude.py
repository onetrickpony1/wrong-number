"""A stand-in for the claude CLI that speaks its stream-json protocol.

Each user message is answered according to its text:
- "ask NAME": asks permission for Bash, then reports the answer
- "suggest", "suggest unsafe", "suggest plan": a prompt with permission_suggestions; reports updatedPermissions
- "question": asks an AskUserQuestion question
- "cancelme": asks permission, then withdraws the request
- "big": a very long reply
- "crash": exits with code 3
- "hold": a turn that runs until the message "release" comes (side questions are answered meanwhile)
- "agents2": two subagents at once, the second starting one of its own
- "hush": a tool call that takes a moment, then only "[quiet]"
- "numbered": after a second, a numbered list (which must not count as a vote in a poll sent meanwhile)
- "sleepcrash": exits with code 3 after a second
- "bgagent": a subagent in the background, finished by task_updated and then task_notification
- "bgbash": a background command (task "tb1") and "bgsub": a background subagent (task "ts1") that run until a
  stop_task request names them: then task_updated (killed) and task_notification (stopped), as the real CLI
  does (2.1.341). stop_task answers success for any ID, known or not, like the real CLI. A task ID starting
  with "deaf" is taken but never ends (a stop that doesn't happen).
- mcp_status lists FAKE_CLAUDE_MCP's servers (env, "name=status,..."; with config holding secrets, which must
  never be shown); mcp_reconnect marks one connected, or errors "Server not found: NAME" (one named
  "unreachable" errors with the address it dialled, as the real CLI does). With FAKE_CLAUDE_MCP
  set, init's mcp_servers lists them too.
- "effort?": replies with the --effort the process was started with
- side_question control requests are answered at any time: "fail ..." gives an error, "busy" the CLI's
  side_question_busy, "silent" no answer at all, "null" a null response; otherwise "side:" + the question
  and how many earlier pairs came with it
- containing "slowturn": waits for the next message and folds it into this turn
  (one result for both), like the real CLI does with a message sent during a tool call
- "fill NN": the context is NN% full from now on (get_context_usage), then echoes
- "compactauto": compacts by itself (a compact_boundary event, trigger auto), the context drops to 20%
- "ctxsilent": echoes, and the next get_context_usage gets no answer
- get_context_usage control requests are answered at any time (like the real CLI 2.1.341, no model call), unless
  FAKE_CLAUDE_NO_CONTEXT is set (an older CLI: an error). FAKE_CLAUDE_CONTEXT_PCT sets how full the context starts
  (12), FAKE_CLAUDE_CONTEXT_EMPTY makes the answer an empty object
- each turn costs 0.0123, and total_cost_usd counts up for the whole process like the real CLI's; a resumed
  process starts from 0.5, the session's earlier total. init carries apiKeySource from FAKE_CLAUDE_API_KEY_SOURCE
  ("none", a subscription, by default)
- anything else: echoes it back
"""
import json
import os
import sys
import uuid

argv = sys.argv[1:]
sid = argv[argv.index("--session-id") + 1] if "--session-id" in argv else argv[argv.index("--resume") + 1]
resumed = "--resume" in argv
replay = "--replay-user-messages" in argv
effort = argv[argv.index("--effort") + 1] if "--effort" in argv else ""
running_tasks = {}  # task ID -> tool use ID, of background tasks that run until stopped
mcp = [dict(zip(("name", "status"), item.split("=", 1))) for item in
       filter(None, __import__("os").environ.get("FAKE_CLAUDE_MCP", "").split(","))]
for server in mcp:
    server.update(transport="stdio", config={"command": "server", "args": ["--token", "SECRET-ARG"],
                                             "env": {"API_KEY": "SECRET-ENV"}, "url": "https://secret.example/x"})


def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def text(t):
    out({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [{"type": "text", "text": t}]}})


cost = {"total": 0.5 if resumed else 0.0}


def result():
    cost["total"] += 0.0123
    out({"type": "result", "subtype": "success", "is_error": False, "session_id": sid,
         "total_cost_usd": round(cost["total"], 6)})


context = {"pct": int(os.environ.get("FAKE_CLAUDE_CONTEXT_PCT", "12")), "silent": False}


def context_usage(msg):
    """Answer get_context_usage as the real CLI does (checked with 2.1.341; categories shortened)."""
    rid = msg["request_id"]
    if os.environ.get("FAKE_CLAUDE_NO_CONTEXT"):
        out({"type": "control_response", "response": {"subtype": "error", "request_id": rid, "error": "unsupported"}})
        return
    if context["silent"]:
        context["silent"] = False
        return
    if os.environ.get("FAKE_CLAUDE_CONTEXT_EMPTY"):
        out({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": {}}})
        return
    total = context["pct"] * 10000
    out({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": {
        "categories": [
            {"id": "system_prompt", "name": "System prompt", "tokens": 3487, "kind": "used"},
            {"id": "system_tools", "name": "System tools", "tokens": 6414, "kind": "used"},
            {"id": "system_tools_deferred", "name": "System tools (deferred)", "tokens": 19832, "kind": "deferred",
             "isDeferred": True},
            {"id": "messages", "name": "Messages", "tokens": total - 9901, "kind": "used"},
            {"id": "autocompact_buffer", "name": "Autocompact buffer", "tokens": 33000, "kind": "buffer"},
            {"id": "free_space", "name": "Free space", "tokens": 1000000 - total - 33000, "kind": "free"}],
        "totalTokens": total, "maxTokens": 1000000, "rawMaxTokens": 1000000, "percentage": context["pct"],
        "model": "claude-fake-1", "autoCompactThreshold": 967000, "isAutoCompactEnabled": True, "apiUsage": None}}})


def side(msg):
    """Answer a side_question control request, as the real CLI does (checked with 2.1.332)."""
    rid, q = msg["request_id"], msg["request"].get("question", "")
    out({"type": "system", "subtype": "control_request_progress", "request_id": rid, "status": "started"})
    if q.startswith("fail"):
        out({"type": "control_response", "response": {"subtype": "error", "request_id": rid, "error": "it broke"}})
    elif q == "busy":
        out({"type": "control_response", "response": {"subtype": "error", "request_id": rid, "error": "side_question_busy"}})
    elif q == "silent":
        pass
    else:
        answer = None if q == "null" else f"side:{q}|history:{len(msg['request'].get('history') or [])}"
        out({"type": "control_response", "response": {"subtype": "success", "request_id": rid,
                                                      "response": {"response": answer, "synthetic": False}}})


def control(request):
    rid = str(uuid.uuid4())
    out({"type": "control_request", "request_id": rid, "request": request})
    while True:
        msg = json.loads(sys.stdin.readline())
        if msg.get("type") == "control_request" and msg["request"].get("subtype") == "side_question":
            side(msg)
        elif msg.get("type") == "control_request" and msg["request"].get("subtype") == "get_context_usage":
            context_usage(msg)
        elif msg.get("type") == "control_response" and msg["response"]["request_id"] == rid:
            return msg["response"]["response"]


def tool_use(parent, tid, name, tool_input):
    out({"type": "assistant", "parent_tool_use_id": parent, "message": {"content": [{"type": "tool_use", "id": tid, "name": name, "input": tool_input}]}})


def tool_result(parent, tid, content):
    out({"type": "user", "parent_tool_use_id": parent, "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": content}]}})


out({"type": "system", "subtype": "init", "session_id": sid,
     "mcp_servers": [{"name": m["name"], "status": m["status"]} for m in mcp],
     "apiKeySource": os.environ.get("FAKE_CLAUDE_API_KEY_SOURCE", "none")})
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
        elif sub == "side_question":
            side(msg)
        elif sub == "stop_task":
            tid = msg["request"].get("task_id")
            out({"type": "control_response", "response": {"subtype": "success", "request_id": msg["request_id"], "response": {}}})
            if tid in running_tasks and not tid.startswith("deaf"):
                use = running_tasks.pop(tid)
                out({"type": "system", "subtype": "task_updated", "task_id": tid, "patch": {"status": "killed"}})
                out({"type": "system", "subtype": "task_notification", "task_id": tid, "tool_use_id": use,
                     "status": "stopped", "output_file": f"/tmp/{tid}.output", "summary": "stopped"})
        elif sub == "mcp_status":
            out({"type": "control_response", "response": {"subtype": "success", "request_id": msg["request_id"],
                                                          "response": {"mcpServers": mcp}}})
        elif sub == "mcp_reconnect":
            name = msg["request"].get("serverName")
            found = next((m for m in mcp if m["name"] == name), None)
            if found is None:
                out({"type": "control_response", "response": {"subtype": "error", "request_id": msg["request_id"],
                                                              "error": f"Server not found: {name}"}})
            elif name == "unreachable":  # the real CLI names the address it dialled
                out({"type": "control_response", "response": {"subtype": "error", "request_id": msg["request_id"],
                                                              "error": "TypeError dialing http://10.1.2.3:9999/ (ECONNREFUSED)"}})
            else:
                found["status"] = "connected"
                out({"type": "control_response", "response": {"subtype": "success", "request_id": msg["request_id"]}})
        elif sub == "get_context_usage":
            context_usage(msg)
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
    if body.startswith("[The user posted a poll"):
        question = body.split("\n\nPoll: ", 1)[1].split("\n", 1)[0]
        text({"pick2": "2", "reason": "1 - it is the cheapest\nAnd quick.", "words": "I can't choose.",
              "many": "1, 3", "named": "2. Blue"}.get(question, question))
    elif body.startswith("ask"):
        out({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "rm x"}}]}})
        r = control({"subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "rm x"}})
        text(f"{r['behavior']}:{r.get('message', '')}")
    elif body.startswith("suggest"):
        # A prompt carrying the CLI's own "don't ask again" suggestions (shapes seen from claude 2.1:
        # Bash rules come for localSettings, modes and folders for the session), plus unsafe ones.
        # Reports the answer and the updatedPermissions it came with; acceptEdits switches mode, as the CLI does.
        safe = [{"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "git status:*"}],
                 "behavior": "allow", "destination": "localSettings"},
                {"type": "setMode", "mode": "acceptEdits", "destination": "session"},
                {"type": "addDirectories", "directories": ["/work/other"], "destination": "session"}]
        unsafe = [{"type": "setMode", "mode": "bypassPermissions", "destination": "session"},
                  {"type": "setMode", "mode": "plan", "destination": "session"},
                  {"type": "addRules", "rules": [{"toolName": "Bash"}], "behavior": "allow", "destination": "session"},
                  {"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "rm:*"}], "behavior": "deny",
                   "destination": "userSettings"},
                  {"type": "replaceRules", "rules": [], "behavior": "deny", "destination": "session"},
                  {"type": "removeDirectories", "directories": ["/"], "destination": "session"}]
        tool, tool_input, sugg = "Bash", {"command": "git status"}, safe + unsafe
        if body == "suggest unsafe":
            sugg = unsafe
        elif body == "suggest plan":
            tool, tool_input = "ExitPlanMode", {"plan": "do it"}
        r = control({"subtype": "can_use_tool", "tool_name": tool, "input": tool_input, "permission_suggestions": sugg})
        perms = r.get("updatedPermissions")
        if any(p.get("type") == "setMode" for p in perms or []):
            out({"type": "system", "subtype": "status", "status": None, "permissionMode": "acceptEdits"})
        text(f"{r['behavior']}:perms={json.dumps(perms)}")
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
    elif body == "hold":
        tool_use(None, "th", "Bash", {"command": "sleep 20"})
        while True:
            held = json.loads(sys.stdin.readline())
            if held.get("type") == "control_request" and held["request"].get("subtype") == "side_question":
                side(held)
            elif held.get("type") == "control_request" and held["request"].get("subtype") == "get_context_usage":
                context_usage(held)
            elif held.get("type") == "user":
                if replay:
                    out({**held, "isReplay": True})
                if held["message"]["content"].endswith("release"):  # a line with the time may come first
                    break
        tool_result(None, "th", "")
        text("held done")
    elif body == "agents2":
        a, b, c = "toolu_a", "toolu_b", "toolu_c"
        tool_use(None, a, "Agent", {"description": "Find the auth code", "subagent_type": "Explore", "prompt": "Look for the login code."})
        tool_use(None, b, "Agent", {"description": "Check the tests", "subagent_type": "general-purpose", "prompt": "Run the tests."})
        out({"type": "system", "subtype": "task_started", "task_id": "ta", "tool_use_id": a, "description": "Find the auth code"})
        out({"type": "system", "subtype": "task_started", "task_id": "tb", "tool_use_id": b, "description": "Check the tests"})
        out({"type": "user", "parent_tool_use_id": a, "message": {"content": [{"type": "text", "text": "Look for the login code."}]}})
        tool_use(a, "toolu_a1", "Grep", {"pattern": "login"})
        tool_use(b, "toolu_b1", "Bash", {"command": "pytest -q"})
        tool_result(a, "toolu_a1", "auth.py:3")
        out({"type": "assistant", "parent_tool_use_id": a, "message": {"content": [{"type": "text", "text": "Found it in auth.py."}]}})
        tool_use(b, c, "Agent", {"description": "Read the failing test", "subagent_type": "Explore", "prompt": "Read test_x."})
        tool_use(c, "toolu_c1", "Read", {"file_path": "/x/test_x.py"})
        tool_result(c, "toolu_c1", "...")
        tool_result(b, c, [{"type": "text", "text": "test_x expects 3."}])
        tool_result(None, a, [{"type": "text", "text": "The login code is in auth.py:3."}])
        out({"type": "user", "parent_tool_use_id": None, "message": {"content": [{"type": "tool_result", "tool_use_id": b, "is_error": True, "content": "crashed"}]}})
        text("both done")
    elif body == "bgagent":
        g = "toolu_g"
        tool_use(None, g, "Agent", {"description": "Watch the build", "subagent_type": "general-purpose", "prompt": "Watch it.", "run_in_background": True})
        out({"type": "system", "subtype": "task_started", "task_id": "tg", "tool_use_id": g, "description": "Watch the build"})
        tool_result(None, g, "Async agent launched successfully.")
        tool_use(g, "toolu_g1", "Bash", {"command": "make"})
        text("started it")
        result()
        out({"type": "system", "subtype": "task_updated", "task_id": "tg", "patch": {"status": "completed"}})
        out({"type": "system", "subtype": "task_notification", "task_id": "tg", "tool_use_id": g, "status": "completed", "summary": "The build passed."})
        continue
    elif body == "bgstuck":
        # A background subagent that never ends (until the process stops)
        g = "toolu_s"
        tool_use(None, g, "Agent", {"description": "Watch forever", "subagent_type": "general-purpose", "prompt": "Watch.", "run_in_background": True})
        out({"type": "system", "subtype": "task_started", "task_id": "ts1", "tool_use_id": g, "description": "Watch forever"})
        tool_result(None, g, "Async agent launched successfully.")
        text("started bg")
    elif body in ("bgbash", "deafbash"):
        tid = "tb1" if body == "bgbash" else "deaf1"
        tool_use(None, "toolu_bash", "Bash", {"command": "sleep 120", "run_in_background": True})
        out({"type": "system", "subtype": "task_started", "task_id": tid, "tool_use_id": "toolu_bash",
             "description": "Sleep for 120 seconds", "is_backgrounded": True, "task_type": "local_bash"})
        tool_result(None, "toolu_bash", f"Command running in background with ID: {tid}.")
        running_tasks[tid] = "toolu_bash"
        text("started")
    elif body == "bgsub":
        g = "toolu_s"
        tool_use(None, g, "Agent", {"description": "Watch the logs", "subagent_type": "general-purpose", "prompt": "Watch.", "run_in_background": True})
        out({"type": "system", "subtype": "task_started", "task_id": "ts1", "tool_use_id": g, "description": "Watch the logs"})
        tool_result(None, g, "Async agent launched successfully.")
        running_tasks["ts1"] = g
        text("started it")
    elif body == "effort?":
        text("effort:" + (effort or "none"))
    elif body == "hush":
        import time
        tool_use(None, "toolu_h", "Bash", {"command": "true"})
        time.sleep(0.5)
        tool_result(None, "toolu_h", "ok")
        text("[quiet]")
    elif body == "numbered":
        import time
        time.sleep(1.0)  # still working: a poll sent now waits in stdin
        text("1. I ran the tests\n2. They pass")
    elif body == "sleepcrash":
        import time
        time.sleep(1.0)
        sys.exit(3)
    elif body.startswith("fill "):
        context["pct"] = int(body.split()[1])
        text("echo:" + body)
    elif body == "ctxsilent":
        context["silent"] = True
        text("echo:" + body)
    elif body == "compactauto":
        out({"type": "system", "subtype": "status", "status": "compacting", "session_id": sid})
        out({"type": "system", "subtype": "status", "status": None, "compact_result": "success", "session_id": sid})
        out({"type": "system", "subtype": "compact_boundary", "session_id": sid, "compact_metadata": {
            "trigger": "auto", "pre_tokens": 870000, "post_tokens": 31000, "duration_ms": 2732}})
        context["pct"] = 20
        text("compacted")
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
