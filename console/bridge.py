"""Antigravity stdio endpoint. No file access tools or command execution."""
import sys, json, time, os, secrets
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from server import STATE, ORIGIN, read, save

TOOLS=[
 dict(name="monolith_status",description="Return the local coding agent's availability and most recent console run status only.",
      inputSchema=dict(type="object",properties={},additionalProperties=False)),
 dict(name="monolith_draft",description="Prepare a task for local human review. The console operator selects files and checks before starting. Do not include secrets.",
      inputSchema=dict(type="object",properties={"task":{"type":"string","maxLength":8000}},required=["task"],additionalProperties=False))]


def respond(msg):
    method=msg["method"]
    params=msg.get("params",{})
    if method=="initialize":
        version=params.get("protocolVersion")
        if version not in ("2024-11-05","2025-03-26","2025-06-18","2025-11-25"):
            version="2025-06-18"
        client=params.get("clientInfo",{}).get("name","unknown")
        save(STATE/"bridge.json",dict(client=str(client)[:80],at=time.time()))
        return dict(protocolVersion=version,capabilities={"tools":{}},serverInfo={"name":"monolith","version":"1.0.0"})
    if method=="ping":
        return {}
    if method=="tools/list":
        return {"tools":TOOLS}
    if method=="tools/call":
        name=params["name"]
        if name=="monolith_status":
            last=max(STATE.glob("run-*.json"),default=None)
            status=read(last,{}).get("status","unknown") if last else "no console runs"
            text=f"Latest recorded console status: {status}. Review at {ORIGIN}"
        elif name=="monolith_draft":
            task=params["arguments"]["task"]
            if not isinstance(task,str) or not task.strip() or len(task)>8000:
                raise ValueError("Invalid task")
            if (STATE/"draft.json").exists():
                return dict(isError=True,content=[dict(type="text",text="A draft is already waiting for review.")])
            save(STATE/"draft.json",dict(task=task,id=secrets.token_hex(12)))
            text=f"Draft waiting for local review at {ORIGIN}. No code executed."
        else:
            raise ValueError("Unknown tool")
        return {"content":[{"type":"text","text":text}]}
    raise LookupError(method)


if __name__=="__main__":
    os.umask(0o077)
    for line in sys.stdin:
        reply={"jsonrpc":"2.0","id":None}
        try:
            msg=json.loads(line)
            if "id" not in msg:
                continue
            reply["id"]=msg["id"]
            reply["result"]=respond(msg)
        except Exception as exc:
            reply["error"]={"code":-32601 if type(exc)==LookupError else -32602,"message":"Unsupported method or invalid params"}
        print(json.dumps(reply),flush=True)
