"""A local stand-in for the Messages API that makes Claude Code run an exact list of tool calls.

No model is involved: each request that carries the Bash tool is answered with the next scripted call, and the result
Claude Code sends back is recorded. That makes a measurement repeatable, free, and possible without an API key.
"""
import http.server
import json
import threading


def text_of(content):
    if isinstance(content, str):
        return content
    return "\n".join(block.get("text", "") for block in content or [] if isinstance(block, dict))


SUBAGENT = ("Agent", {"description": "scripted", "prompt": "run the scripted calls", "subagent_type": "general-purpose"})


class FakeApi:
    """calls: [(tool name, input)]. results[i] is what Claude Code answered to calls[i].

    after: called with the index of a call when its result arrives, before the next call is sent.
    subagent: another FakeApi, with the calls of the subagent that the call SUBAGENT starts."""

    def __init__(self, calls, after=None, subagent=None):
        self.calls, self.results, self.extras, self.after = calls, {}, {}, after
        self.subagent = subagent
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                self.reply(b"{}", "application/json")

            do_HEAD = do_GET

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
                if "count_tokens" in self.path:
                    return self.reply(b'{"input_tokens": 10}', "application/json")
                if "/messages" not in self.path:
                    return self.reply(b"{}", "application/json")
                message = outer.answer(body)
                if body.get("stream"):
                    self.reply(events(message), "text/event-stream")
                else:
                    self.reply(json.dumps(message).encode(), "application/json")

            def reply(self, data, kind):
                self.send_response(200)
                self.send_header("content-type", kind)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def answer(self, body):
        names = {tool.get("name") for tool in body.get("tools") or []}
        if "Bash" not in names:
            return reply_message(body, [{"type": "text", "text": "ok"}], "end_turn")
        if self.subagent and SUBAGENT[1]["prompt"] in text_of(body["messages"][0].get("content")):
            return self.subagent.answer(body)
        done = 0
        for message in body.get("messages") or []:
            if not isinstance(message.get("content"), list):
                continue
            blocks = [b for b in message["content"] if isinstance(b, dict)]
            for block in blocks:
                if block.get("type") == "tool_result" and str(block.get("tool_use_id", "")).startswith("toolu_scripted_"):
                    index = int(block["tool_use_id"].rsplit("_", 1)[1])
                    if self.after and index not in self.results:
                        self.after(index)
                    self.results[index] = (text_of(block.get("content")), bool(block.get("is_error")))
                    self.extras[index] = [b["text"] for b in blocks if b.get("type") == "text"]
                    done = max(done, index + 1)
        if done >= len(self.calls):
            return reply_message(body, [{"type": "text", "text": "done"}], "end_turn")
        name, given = self.calls[done]
        block = {"type": "tool_use", "id": "toolu_scripted_%d" % done, "name": name, "input": given}
        return reply_message(body, [block], "tool_use")


def reply_message(body, content, stop):
    return {"id": "msg_scripted", "type": "message", "role": "assistant", "model": body.get("model", "fake"),
            "content": content, "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 10}}


def events(message):
    out = []

    def send(kind, **data):
        out.append("event: %s\ndata: %s\n\n" % (kind, json.dumps(dict(data, type=kind))))

    send("message_start", message=dict(message, content=[], stop_reason=None))
    for index, block in enumerate(message["content"]):
        if block["type"] == "text":
            send("content_block_start", index=index, content_block={"type": "text", "text": ""})
            send("content_block_delta", index=index, delta={"type": "text_delta", "text": block["text"]})
        else:
            send("content_block_start", index=index, content_block=dict(block, input={}))
            send("content_block_delta", index=index,
                 delta={"type": "input_json_delta", "partial_json": json.dumps(block["input"])})
        send("content_block_stop", index=index)
    send("message_delta", delta={"stop_reason": message["stop_reason"], "stop_sequence": None},
         usage={"output_tokens": 10})
    send("message_stop")
    return "".join(out).encode()
