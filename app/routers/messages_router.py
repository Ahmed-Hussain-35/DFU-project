from datetime import datetime
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..models import get_db, User, Patient, Doctor, Message, Visit
from ..auth import require_role
from ..email_utils import send_role_message_email

router = APIRouter(prefix="/messages", tags=["messages"])


class SendRequest(BaseModel):
    content: str


def _iso_utc(dt: datetime | None) -> str | None:
    if not dt:
        return None
    s = dt.isoformat()
    return s if (s.endswith("Z") or "+" in s) else s + "Z"


def _fmt(m: Message, users_by_id: dict) -> dict:
    return {
        "id": m.id,
        "sender_id": m.sender_id,
        "sender_name": users_by_id.get(m.sender_id, "Unknown"),
        "content": m.content,
        "created_at": _iso_utc(m.created_at),
        "read_at": _iso_utc(m.read_at),
    }


def _thread(db: Session, user_a_id: int, user_b_id: int):
    msgs = (db.query(Message)
            .filter(((Message.sender_id == user_a_id) & (Message.receiver_id == user_b_id)) |
                    ((Message.sender_id == user_b_id) & (Message.receiver_id == user_a_id)))
            .order_by(Message.created_at).all())
    ids = {user_a_id, user_b_id}
    users = {u.id: u.full_name for u in db.query(User).filter(User.id.in_(ids)).all()}
    return [_fmt(m, users) for m in msgs]


def _find_patient(db: Session, ref: str):
    p = db.query(Patient).filter(Patient.public_id == ref).first()
    if not p and ref.isdigit():
        p = db.query(Patient).filter(Patient.id == int(ref)).first()
    return p


def _find_doctor(db: Session, ref: str):
    d = db.query(Doctor).filter(Doctor.public_id == ref).first()
    if not d and ref.isdigit():
        d = db.query(Doctor).filter(Doctor.id == int(ref)).first()
    return d


@router.get("/patient/contact")
def patient_contact(user: User = Depends(require_role("patient")), db: Session = Depends(get_db)):
    """Assigned doctor's info — returns assigned=False if patient hasn't picked a doctor yet."""
    patient = db.query(Patient).filter(Patient.user_id == user.id).first()
    if not patient or not patient.assigned_doctor_id:
        return {"assigned": False, "user_id": None, "doctor_id": None, "full_name": None, "specialty": None}
    doctor = db.query(Doctor).filter(Doctor.id == patient.assigned_doctor_id).first()
    if not doctor:
        return {"assigned": False, "user_id": None, "doctor_id": None, "full_name": None, "specialty": None}
    return {"assigned": True, "user_id": doctor.user_id, "doctor_id": doctor.public_id or str(doctor.id),
            "full_name": doctor.user.full_name, "specialty": doctor.specialty}


@router.get("/patient/summary")
def patient_message_summary(user: User = Depends(require_role("patient")), db: Session = Depends(get_db)):
    """Count unread messages (and total messages) received from clinicians."""
    unread = (db.query(Message)
              .filter(Message.receiver_id == user.id, Message.read_at.is_(None))
              .count())
    total_received = db.query(Message).filter(Message.receiver_id == user.id).count()
    return {"unread_count": unread, "received_count": total_received}


@router.post("/patient/mark-read")
def patient_mark_read(user: User = Depends(require_role("patient")), db: Session = Depends(get_db)):
    now = datetime.utcnow()
    (db.query(Message)
     .filter(Message.receiver_id == user.id, Message.read_at.is_(None))
     .update({"read_at": now}, synchronize_session=False))
    db.commit()
    return {"status": "ok"}


@router.get("/patient/thread")
def patient_thread(user: User = Depends(require_role("patient")), db: Session = Depends(get_db)):
    patient = db.query(Patient).filter(Patient.user_id == user.id).first()
    if not patient or not patient.assigned_doctor_id:
        raise HTTPException(404, "No doctor assigned")
    doctor = db.query(Doctor).filter(Doctor.id == patient.assigned_doctor_id).first()
    return _thread(db, user.id, doctor.user_id)


def _deliver_and_notify(
    db: Session,
    background_tasks: BackgroundTasks,
    sender: User,
    receiver: User | None,
    content: str,
) -> dict:
    """Persist a chat message and queue an asynchronous SMTP notification."""
    if not receiver:
        raise HTTPException(404, "Recipient not found")
    db.add(Message(sender_id=sender.id, receiver_id=receiver.id, content=content))
    db.commit()
    background_tasks.add_task(
        send_role_message_email,
        receiver.email,
        sender.full_name,
        sender.role,
        receiver.full_name,
        receiver.role,
        content,
    )
    return {"status": "sent"}


@router.post("/patient/send")
def patient_send(req: SendRequest, background_tasks: BackgroundTasks, user: User = Depends(require_role("patient")), db: Session = Depends(get_db)):
    patient = db.query(Patient).filter(Patient.user_id == user.id).first()
    if not patient or not patient.assigned_doctor_id:
        raise HTTPException(404, "No doctor assigned")
    doctor = db.query(Doctor).filter(Doctor.id == patient.assigned_doctor_id).first()
    receiver = db.query(User).filter(User.id == doctor.user_id).first() if doctor else None
    return _deliver_and_notify(db, background_tasks, user, receiver, req.content)


@router.get("/doctor/thread/{patient_ref}")
def doctor_thread(patient_ref: str, user: User = Depends(require_role("doctor")), db: Session = Depends(get_db)):
    doctor = db.query(Doctor).filter(Doctor.user_id == user.id).first()
    if not doctor:
        raise HTTPException(404, "Doctor profile not found")
    patient = _find_patient(db, patient_ref)
    if not patient:
        raise HTTPException(404, "Patient not found")
    if patient.assigned_doctor_id != doctor.id:
        has_history = (
            db.query(Visit).filter(Visit.patient_id == patient.id, (Visit.doctor_id == doctor.id) | (Visit.reviewed_by_id == user.id)).first() is not None
            or db.query(Message).filter(
                ((Message.sender_id == user.id) & (Message.receiver_id == patient.user_id)) |
                ((Message.sender_id == patient.user_id) & (Message.receiver_id == user.id))
            ).first() is not None
        )
        if not has_history:
            raise HTTPException(404, "Patient not found or not assigned to you")
    return _thread(db, user.id, patient.user_id)


@router.post("/doctor/send/{patient_ref}")
def doctor_send(patient_ref: str, req: SendRequest, background_tasks: BackgroundTasks, user: User = Depends(require_role("doctor")), db: Session = Depends(get_db)):
    doctor = db.query(Doctor).filter(Doctor.user_id == user.id).first()
    patient = _find_patient(db, patient_ref)
    if not doctor or not patient or patient.assigned_doctor_id != doctor.id:
        raise HTTPException(404, "Patient not found or not assigned to you")
    receiver = db.query(User).filter(User.id == patient.user_id).first()
    return _deliver_and_notify(db, background_tasks, user, receiver, req.content)


@router.get("/doctor/summary")
def doctor_message_summary(user: User = Depends(require_role("doctor")), db: Session = Depends(get_db)):
    """Return total unread messages for this doctor plus per-patient and per-admin breakdowns."""
    unread_rows = (db.query(Message)
                   .filter(Message.receiver_id == user.id, Message.read_at.is_(None))
                   .all())
    if not unread_rows:
        return {"unread_count": 0, "by_patient": {}, "by_admin": {}}
    sender_ids = {m.sender_id for m in unread_rows}
    pts = db.query(Patient).filter(Patient.user_id.in_(sender_ids)).all()
    uid_to_pid = {p.user_id: (p.public_id or str(p.id)) for p in pts}
    admins = db.query(User).filter(User.id.in_(sender_ids), User.role == "admin").all()
    admin_uids = {a.id for a in admins}

    by_patient = {}
    by_admin = {}
    for m in unread_rows:
        pid = uid_to_pid.get(m.sender_id)
        if pid:
            by_patient[pid] = by_patient.get(pid, 0) + 1
        elif m.sender_id in admin_uids:
            k = str(m.sender_id)
            by_admin[k] = by_admin.get(k, 0) + 1
    return {
        "unread_count": sum(by_patient.values()) + sum(by_admin.values()),
        "by_patient": by_patient,
        "by_admin": by_admin,
    }


@router.post("/doctor/mark-read/{patient_ref}")
def doctor_mark_read(patient_ref: str, user: User = Depends(require_role("doctor")), db: Session = Depends(get_db)):
    patient = _find_patient(db, patient_ref)
    if not patient:
        raise HTTPException(404, "Patient not found")
    now = datetime.utcnow()
    (db.query(Message)
     .filter(Message.receiver_id == user.id, Message.sender_id == patient.user_id, Message.read_at.is_(None))
     .update({"read_at": now}, synchronize_session=False))
    db.commit()
    return {"status": "ok"}


@router.get("/doctor/admins")
def doctor_list_admins(user: User = Depends(require_role("doctor")), db: Session = Depends(get_db)):
    """Only return admins who have already messaged or exchanged messages with this doctor."""
    rows = (db.query(Message.sender_id, Message.receiver_id)
            .filter(or_(Message.sender_id == user.id, Message.receiver_id == user.id))
            .all())
    peer_ids = {r[0] if r[1] == user.id else r[1] for r in rows}
    if not peer_ids:
        return []
    admins = db.query(User).filter(User.id.in_(peer_ids), User.role == "admin").order_by(User.id).all()
    return [{"user_id": a.id, "full_name": a.full_name} for a in admins]


@router.get("/doctor/admin-thread/{admin_user_id}")
def doctor_admin_thread(admin_user_id: int, user: User = Depends(require_role("doctor")), db: Session = Depends(get_db)):
    admin = db.query(User).filter(User.id == admin_user_id, User.role == "admin").first()
    if not admin:
        raise HTTPException(404, "Admin not found")
    return _thread(db, user.id, admin.id)


@router.post("/doctor/admin-send/{admin_user_id}")
def doctor_admin_send(admin_user_id: int, req: SendRequest, background_tasks: BackgroundTasks, user: User = Depends(require_role("doctor")), db: Session = Depends(get_db)):
    admin = db.query(User).filter(User.id == admin_user_id, User.role == "admin").first()
    if not admin:
        raise HTTPException(404, "Admin not found")
    return _deliver_and_notify(db, background_tasks, user, admin, req.content)


@router.post("/doctor/mark-read-admin/{admin_user_id}")
def doctor_mark_read_admin(admin_user_id: int, user: User = Depends(require_role("doctor")), db: Session = Depends(get_db)):
    now = datetime.utcnow()
    (db.query(Message)
     .filter(Message.receiver_id == user.id, Message.sender_id == admin_user_id, Message.read_at.is_(None))
     .update({"read_at": now}, synchronize_session=False))
    db.commit()
    return {"status": "ok"}


@router.get("/admin/summary")
def admin_message_summary(user: User = Depends(require_role("admin")), db: Session = Depends(get_db)):
    unread_rows = (db.query(Message)
                   .filter(Message.receiver_id == user.id, Message.read_at.is_(None))
                   .all())
    if not unread_rows:
        return {"unread_count": 0, "by_doctor": {}}
    sender_ids = {m.sender_id for m in unread_rows}
    docs = db.query(Doctor).filter(Doctor.user_id.in_(sender_ids)).all()
    uid_to_did = {d.user_id: (d.public_id or str(d.id)) for d in docs}
    by_doctor = {}
    for m in unread_rows:
        did = uid_to_did.get(m.sender_id)
        if did:
            by_doctor[did] = by_doctor.get(did, 0) + 1
    return {"unread_count": sum(by_doctor.values()), "by_doctor": by_doctor}


@router.get("/admin/doctor-thread/{doctor_ref}")
def admin_doctor_thread(doctor_ref: str, user: User = Depends(require_role("admin")), db: Session = Depends(get_db)):
    doctor = _find_doctor(db, doctor_ref)
    if not doctor:
        raise HTTPException(404, "Doctor not found")
    return _thread(db, user.id, doctor.user_id)


@router.post("/admin/send/{doctor_ref}")
def admin_doctor_send(doctor_ref: str, req: SendRequest, background_tasks: BackgroundTasks, user: User = Depends(require_role("admin")), db: Session = Depends(get_db)):
    doctor = _find_doctor(db, doctor_ref)
    if not doctor:
        raise HTTPException(404, "Doctor not found")
    receiver = db.query(User).filter(User.id == doctor.user_id).first()
    return _deliver_and_notify(db, background_tasks, user, receiver, req.content)


@router.post("/admin/mark-read/{doctor_ref}")
def admin_mark_read(doctor_ref: str, user: User = Depends(require_role("admin")), db: Session = Depends(get_db)):
    doctor = _find_doctor(db, doctor_ref)
    if not doctor:
        raise HTTPException(404, "Doctor not found")
    now = datetime.utcnow()
    (db.query(Message)
     .filter(Message.receiver_id == user.id, Message.sender_id == doctor.user_id, Message.read_at.is_(None))
     .update({"read_at": now}, synchronize_session=False))
    db.commit()
    return {"status": "ok"}
