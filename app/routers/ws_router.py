import json, asyncio
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query

from ..models import SessionLocal, User, Patient, Doctor, Message
from ..auth import get_user_from_token_sync
from ..email_utils import send_role_message_email

router = APIRouter()


class ConnectionManager:
    """In-memory registry: user_id -> set of open WebSocket connections, plus peer presence watchers."""
    def __init__(self):
        self.active = {}
        self.watchers = {}  # target_user_id -> set of watcher WebSockets

    def is_online(self, user_id: int) -> bool:
        return bool(self.active.get(user_id))

    async def connect(self, user_id, ws):
        await ws.accept()
        was_online = self.is_online(user_id)
        self.active.setdefault(user_id, set()).add(ws)
        if not was_online:
            await self.broadcast_presence(user_id, True)

    async def disconnect(self, user_id, ws):
        for wset in list(self.watchers.values()):
            wset.discard(ws)
        if user_id in self.active:
            self.active[user_id].discard(ws)
            if not self.active[user_id]:
                del self.active[user_id]
                await self.broadcast_presence(user_id, False)

    def watch(self, target_user_id: int, ws):
        self.watchers.setdefault(target_user_id, set()).add(ws)

    async def broadcast_presence(self, target_user_id: int, online: bool):
        payload = {"type": "presence", "user_id": target_user_id, "online": online}
        for ws in list(self.watchers.get(target_user_id, [])):
            try:
                await ws.send_json(payload)
            except Exception:
                pass

    async def send_to(self, user_id, data):
        for ws in list(self.active.get(user_id, [])):
            try:
                await ws.send_json(data)
            except Exception:
                pass


manager = ConnectionManager()


def _pair_allowed(db, user, other_user_id) -> bool:
    """Allow:
    - patient <-> their assigned doctor
    - doctor <-> their assigned patients OR any admin
    - admin <-> any doctor
    """
    if user.role == "patient":
        patient = db.query(Patient).filter(Patient.user_id == user.id).first()
        if not patient or not patient.assigned_doctor_id:
            return False
        doctor = db.query(Doctor).filter(Doctor.id == patient.assigned_doctor_id).first()
        return bool(doctor and doctor.user_id == other_user_id)
    if user.role == "doctor":
        other = db.query(User).filter(User.id == other_user_id).first()
        if other and other.role == "admin":
            return True
        doctor = db.query(Doctor).filter(Doctor.user_id == user.id).first()
        if not doctor:
            return False
        patient = db.query(Patient).filter(Patient.user_id == other_user_id,
                                           Patient.assigned_doctor_id == doctor.id).first()
        return patient is not None
    if user.role == "admin":
        other = db.query(User).filter(User.id == other_user_id).first()
        return bool(other and other.role == "doctor")
    return False


@router.websocket("/ws/chat")
async def chat_ws(websocket: WebSocket, token: str = Query(...)):
    db = SessionLocal()
    user = get_user_from_token_sync(token, db)
    if not user:
        await websocket.close(code=4001)
        db.close()
        return

    await manager.connect(user.id, websocket)
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                continue

            if payload.get("type") == "watch":
                try:
                    peer_id = int(payload["peer_id"])
                except (KeyError, ValueError, TypeError):
                    continue
                if _pair_allowed(db, user, peer_id):
                    manager.watch(peer_id, websocket)
                    await websocket.send_json({
                        "type": "presence",
                        "user_id": peer_id,
                        "online": manager.is_online(peer_id),
                    })
                continue

            try:
                to_user_id = int(payload["to_user_id"])
                content = payload["content"].strip()
            except (KeyError, ValueError, AttributeError):
                continue
            if not content or not _pair_allowed(db, user, to_user_id):
                continue

            msg = Message(sender_id=user.id, receiver_id=to_user_id, content=content)
            db.add(msg)
            db.commit()
            db.refresh(msg)

            iso = msg.created_at.isoformat()
            if not (iso.endswith("Z") or "+" in iso):
                iso += "Z"
            out = {"id": msg.id, "sender_id": user.id, "sender_name": user.full_name,
                  "content": content, "created_at": iso}
            await manager.send_to(to_user_id, out)
            await manager.send_to(user.id, out)  # echo to sender's other tabs

            receiver = db.query(User).filter(User.id == to_user_id).first()
            if receiver:
                asyncio.create_task(asyncio.to_thread(
                    send_role_message_email,
                    receiver.email,
                    user.full_name,
                    user.role,
                    receiver.full_name,
                    receiver.role,
                    content,
                ))
    except WebSocketDisconnect:
        pass
    finally:
        await manager.disconnect(user.id, websocket)
        db.close()
