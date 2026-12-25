#!/usr/bin/env python3
"""A stand-in for both vendors' model APIs, for check_permissions.py. No model is involved.

    fake_api.py STEPS.json LOG.jsonl

STEPS.json holds {"codex": [...], "claude": [...], "answer": TEXT, "refuse": BOOL}. The n-th
request of a conversation is answered with the n-th tool call of that CLI, [tool name,
input], and with TEXT when there is none left. With "refuse" every request is answered as
one with a wrong key. LOG.jsonl gets one line per request: the key that came with it, the
model and the effort asked for, the tools offered and the tool results received so far.
It listens on 127.0.0.1:8089 of its container.
"""

import http.server
import json
import re
import sys


def text_of(value):
    """The text of a tool result, which is a string or a list of parts."""
    if isinstance(value, list):
        return "\n".join(text_of(part.get("text", "") if isinstance(part, dict) else part) for part in value)
    return str(value)


def claude_results(request):
    return [{"text": text_of(part.get("content", "")), "error": bool(part.get("is_error"))}
            for message in request.get("messages", []) if isinstance(message.get("content"), list)
            for part in message["content"] if part.get("type") == "tool_result"]


def codex_results(request):
    return [{"text": text_of(item.get("output", "")), "error": None} for item in request.get("input", [])
            if item.get("type") == "function_call_output"]


def tool_names(request):
    """Names of the tools the CLI offers.

    Codex sends them as an input item, grouped in namespaces, and describes the tools a model
    really uses under headings in the description of the one called exec.
    """
    offered = list(request.get("tools") or [])
    for item in request.get("input", []):
        if isinstance(item, dict) and item.get("type") == "additional_tools":
            offered += item.get("tools", [])
    names = set()
    for tool in offered:
        name = str(tool.get("name") or tool.get("type"))
        names |= set("%s.%s" % (name, inner.get("name")) for inner in tool["tools"]) if "tools" in tool else {name}
        for inner in tool.get("tools", []):
            names |= set("exec/" + nested for nested in re.findall(r"^### `([^`]+)`", str(inner.get("description")), re.M))
    return sorted(names)


def claude_events(model, step, number, answer):
    usage = {"input_tokens": 1, "output_tokens": 1}
    if step is None:
        block, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": answer}
    else:
        block = {"type": "tool_use", "id": "toolu_%d" % number, "name": step[0], "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(step[1])}
    return [
        ("message_start", {"message": {"id": "msg_%d" % number, "type": "message", "role": "assistant", "model": model,
                                       "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}}),
        ("content_block_start", {"index": 0, "content_block": block}),
        ("content_block_delta", {"index": 0, "delta": delta}),
        ("content_block_stop", {"index": 0}),
        ("message_delta", {"delta": {"stop_reason": "end_turn" if step is None else "tool_use",
                                     "stop_sequence": None}, "usage": usage}),
        ("message_stop", {})]


def codex_events(model, step, number, answer):
    if step is None:
        item = {"type": "message", "id": "m%d" % number, "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": answer, "annotations": []}]}
    else:
        item = {"type": "function_call", "id": "f%d" % number, "call_id": "c%d" % number, "name": step[0],
                "arguments": json.dumps(step[1]), "status": "completed"}
    response = {"id": "r%d" % number, "object": "response", "model": model, "status": "in_progress", "output": []}
    usage = {"input_tokens": 1, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 1,
             "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 2}
    return [("response.created", {"response": response}),
            ("response.output_item.done", {"output_index": 0, "item": item}),
            ("response.completed", {"response": dict(response, status="completed", output=[item], usage=usage)})]


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    steps = log = None

    def log_message(self, *arguments):
        pass

    def reply(self, status, body, kind="application/json"):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_HEAD(self):
        self.reply(200, "")

    def do_GET(self):
        # Codex asks for a WebSocket first; 426 sends it to plain HTTP at once.
        self.reply(426 if self.headers.get("Upgrade") else 404, "{}")

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        path = self.path.split("?")[0]
        if path == "/v1/messages":
            cli, results, events = "claude", claude_results(request), claude_events
            key = self.headers.get("x-api-key")
        elif path == "/v1/responses":
            cli, results, events = "codex", codex_results(request), codex_events
            key = (self.headers.get("Authorization") or "").partition("Bearer ")[2]
        else:
            return self.reply(404, "{}")
        with open(self.log, "a", encoding="utf-8") as log:
            log.write(json.dumps({"cli": cli, "key": key, "model": request.get("model"), "results": results,
                                  "effort": (request.get("reasoning") or request.get("output_config") or {}).get("effort"),
                                  "tools": tool_names(request)}) + "\n")
        if self.steps["refuse"]:
            return self.reply(401, json.dumps({"type": "error", "error": {
                "type": "authentication_error", "code": "invalid_api_key", "message": "invalid API key"}}))
        steps, number = self.steps[cli], len(results)
        step = steps[number] if number < len(steps) else None
        self.reply(200, "".join("event: %s\ndata: %s\n\n" % (name, json.dumps(dict(data, type=name)))
                                for name, data in events(request.get("model"), step, number, self.steps["answer"])),
                   "text/event-stream")


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as handle:
        Handler.steps = json.load(handle)
    Handler.log = sys.argv[2]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 8089), Handler)
    open(Handler.log, "a", encoding="utf-8").close()  # says that the server listens
    server.serve_forever()
