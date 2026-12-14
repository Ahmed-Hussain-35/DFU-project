import os
from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Depends, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, EmailStr
from sqlalchemy.orm import Session

from ..models import get_db, Doctor, User
from ..auth import hash_password, verify_password, create_access_token, get_user_from_token_sync
from ..email_utils import send_email, build_platform_email

router = APIRouter(prefix="/admin", tags=["admin"])
ADMIN_KEY = os.getenv("ADMIN_KEY", "change-me-admin-key")
ADMIN_INVITE_KEY = os.getenv("ADMIN_INVITE_KEY") or ADMIN_KEY


class AdminRegisterIn(BaseModel):
    email: EmailStr
    password: str
    full_name: str
    admin_key: str


class AdminLoginIn(BaseModel):
    email: EmailStr
    password: str


def _get_admin_actor(
    request: Request,
    x_admin_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Allow either a Bearer JWT for a User(role='admin') OR the X-Admin-Key header."""
    auth_hdr = request.headers.get("authorization", "")
    if auth_hdr.lower().startswith("bearer "):
        token = auth_hdr.split(" ", 1)[1].strip()
        user = get_user_from_token_sync(token, db)
        if user and user.role == "admin":
            return user
        raise HTTPException(403, "Admin account required")
    if x_admin_key and x_admin_key == ADMIN_KEY:
        return None
    raise HTTPException(403, "Invalid admin credentials")


def _find_doctor(db: Session, ref: str):
    doc = db.query(Doctor).filter(Doctor.public_id == ref).first()
    if not doc and ref.isdigit():
        doc = db.query(Doctor).filter(Doctor.id == int(ref)).first()
    return doc


def _fmt(d: Doctor) -> dict:
    return {
        "doctor_id": d.public_id or str(d.id),
        "doctor_user_id": d.user_id,
        "full_name": d.user.full_name,
        "email": d.user.email,
        "license_number": d.license_number,
        "medical_council": d.medical_council,
        "specialty": d.specialty,
        "has_license_doc": bool(d.license_doc_path),
        "is_verified": d.is_verified,
    }


@router.post("/register")
def admin_register(req: AdminRegisterIn, db: Session = Depends(get_db)):
    if req.admin_key != ADMIN_INVITE_KEY:
        raise HTTPException(403, "Invalid admin invite key")
    if not req.full_name.strip():
        raise HTTPException(400, "Full name is required")
    if len(req.password) < 6:
        raise HTTPException(400, "Password must be at least 6 characters")
    if db.query(User).filter(User.email == req.email).first():
        raise HTTPException(400, "Email already registered")
    user = User(
        email=req.email.lower().strip(),
        hashed_password=hash_password(req.password),
        role="admin",
        full_name=req.full_name.strip(),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    token = create_access_token({"sub": str(user.id), "role": "admin"})
    return {
        "access_token": token,
        "token_type": "bearer",
        "user_id": user.id,
        "role": "admin",
        "full_name": user.full_name,
        "email": user.email,
    }


@router.post("/login")
def admin_login(req: AdminLoginIn, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == req.email.lower().strip(), User.role == "admin").first()
    if not user or not verify_password(req.password, user.hashed_password):
        raise HTTPException(401, "Incorrect admin email or password")
    token = create_access_token({"sub": str(user.id), "role": "admin"})
    return {
        "access_token": token,
        "token_type": "bearer",
        "user_id": user.id,
        "role": "admin",
        "full_name": user.full_name,
        "email": user.email,
    }


@router.get("/team")
def list_admins(db: Session = Depends(get_db), _=Depends(_get_admin_actor)):
    admins = db.query(User).filter(User.role == "admin").order_by(User.id).all()
    return [{"user_id": a.id, "full_name": a.full_name, "email": a.email} for a in admins]


@router.get("/pending-doctors")
def pending_doctors(db: Session = Depends(get_db), _=Depends(_get_admin_actor)):
    doctors = db.query(Doctor).filter(Doctor.is_verified == False).join(User).all()
    return [_fmt(d) for d in doctors]


@router.get("/verified-doctors")
def verified_doctors(db: Session = Depends(get_db), _=Depends(_get_admin_actor)):
    doctors = db.query(Doctor).filter(Doctor.is_verified == True).join(User).all()
    return [_fmt(d) for d in doctors]


@router.get("/doctor-license/{doctor_ref}")
def get_license_doc(doctor_ref: str, db: Session = Depends(get_db), _=Depends(_get_admin_actor)):
    doctor = _find_doctor(db, doctor_ref)
    if not doctor or not doctor.license_doc_path or not os.path.exists(doctor.license_doc_path):
        raise HTTPException(404, "No document uploaded")
    return FileResponse(doctor.license_doc_path)


@router.post("/approve-doctor/{doctor_ref}")
def approve_doctor(doctor_ref: str, background_tasks: BackgroundTasks, db: Session = Depends(get_db), _=Depends(_get_admin_actor)):
    doctor = _find_doctor(db, doctor_ref)
    if not doctor:
        raise HTTPException(404, "Doctor not found")
    doctor.is_verified = True
    db.commit()
    if doctor.user and doctor.user.email:
        doc_pid = doctor.public_id or str(doctor.id)
        plain, html_body = build_platform_email(
            title="Clinician Account Approved",
            greeting=f"Hello Dr. {doctor.user.full_name},",
            intro="Great news - an administrator verified your credentials and approved your clinician account on DFU Analyser.",
            details=[
                ("Doctor ID", f"#{doc_pid}"),
                ("License Number", doctor.license_number or "On file"),
                ("Medical Council", doctor.medical_council or "On file"),
                ("Account Status", "Verified & Active"),
            ],
            action_note="Patients can now select you during registration or doctor switching, upload wound scans for your review, and consult with you via live chat.",
            accent="#30d158",
        )
        background_tasks.add_task(
            send_email,
            doctor.user.email,
            "Your Clinician Account is Approved - DFU Analyser",
            plain,
            html_body,
        )
    return {"status": "approved", "doctor_id": doctor.public_id or str(doctor.id)}


@router.post("/reject-doctor/{doctor_ref}")
def reject_doctor(doctor_ref: str, background_tasks: BackgroundTasks, db: Session = Depends(get_db), _=Depends(_get_admin_actor)):
    doctor = _find_doctor(db, doctor_ref)
    if not doctor:
        raise HTTPException(404, "Doctor not found")
    doctor.is_verified = False
    db.commit()
    if doctor.user and doctor.user.email:
        doc_pid = doctor.public_id or str(doctor.id)
        plain, html_body = build_platform_email(
            title="Clinician Verification Requires Attention",
            greeting=f"Hello Dr. {doctor.user.full_name},",
            intro="Your clinician account verification status on DFU Analyser has been set to pending / unverified.",
            details=[
                ("Doctor ID", f"#{doc_pid}"),
                ("Account Status", "Pending Verification"),
            ],
            action_note="Next step: Sign in to your Clinician Portal to upload or update your medical license certificate, and check Messages for any questions from an administrator.",
            accent="#ff9f0a",
        )
        background_tasks.add_task(
            send_email,
            doctor.user.email,
            "Clinician Verification Update - DFU Analyser",
            plain,
            html_body,
        )
    return {"status": "rejected", "doctor_id": doctor.public_id or str(doctor.id)}
