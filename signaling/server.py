# signaling/server.py
import os
import json
import asyncio
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

SIGNALING_SECRET = os.environ.get("SIGNALING_SECRET", "please_change")
WEBAPP_DIR = os.environ.get("WEBAPP_DIR", "../webapp")  # relative path to web assets

app = FastAPI()
app.mount("/", StaticFiles(directory=WEBAPP_DIR, html=True), name="webapp")

# rooms: code -> {"participants": {peer_id: websocket}, "lock": asyncio.Lock()}
rooms = {}

async def broadcast(room_code, message, exclude=None):
    room = rooms.get(room_code)
    if not room:
        return
    to_remove = []
    for pid, ws in list(room["participants"].items()):
        if exclude and pid == exclude:
            continue
        try:
            await ws.send_json(message)
        except:
            to_remove.append(pid)
    for pid in to_remove:
        await remove_participant(room_code, pid)

async def remove_participant(room_code, peer_id):
    room = rooms.get(room_code)
    if not room:
        return
    ws = room["participants"].pop(peer_id, None)
    # notify others
    await broadcast(room_code, {"type": "peer_left", "peer_id": peer_id})

@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    peer_id = None
    room_code = None
    try:
        while True:
            data = await ws.receive_json()
            typ = data.get("type")
            if typ == "join":
                room_code = data.get("code")
                peer_id = data.get("peer_id")
                if room_code not in rooms:
                    rooms[room_code] = {"participants": {}, "lock": asyncio.Lock()}
                rooms[room_code]["participants"][peer_id] = ws
                # send existing peers list
                existing = [p for p in rooms[room_code]["participants"].keys() if p != peer_id]
                await ws.send_json({"type": "peers", "peers": existing})
                # notify others
                await broadcast(room_code, {"type": "new_peer", "peer_id": peer_id}, exclude=peer_id)
            elif typ in ("offer", "answer", "ice"):
                target = data.get("target")
                # forward to target if exists
                room = rooms.get(data.get("code"))
                if room and target in room["participants"]:
                    try:
                        await room["participants"][target].send_json(data)
                    except:
                        pass
            elif typ == "leave":
                await remove_participant(data.get("code"), data.get("peer_id"))
            else:
                # unknown — ignore
                pass
    except WebSocketDisconnect:
        if room_code and peer_id:
            await remove_participant(room_code, peer_id)
    except Exception as e:
        print("WS error:", e)
        if room_code and peer_id:
            await remove_participant(room_code, peer_id)

@app.post("/end_room")
async def end_room(req: Request):
    payload = await req.json()
    if payload.get("secret") != SIGNALING_SECRET:
        raise HTTPException(status_code=403, detail="Forbidden")
    code = payload.get("code")
    if not code:
        return JSONResponse({"ok": False, "reason": "no code"}, status_code=400)
    room = rooms.pop(code, None)
    if room:
        # notify and close websockets
        for pid, ws in list(room["participants"].items()):
            try:
                await ws.send_json({"type": "room_closed"})
                await ws.close()
            except:
                pass
    return {"ok": True}

# Simple healthcheck
@app.get("/ping")
async def ping():
    return {"ok": True}
