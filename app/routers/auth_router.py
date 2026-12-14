import os, secrets
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, EmailStr
from sqlalchemy.orm import Session

from ..models import get_db, User, Patient, Doctor
from ..auth import hash_password, verify_password, create_access_token, require_role, get_current_user

router = APIRouter(prefix="/auth", tags=["auth"])
LICENSE_DIR = os.getenv("LICENSE_DIR", "./licenses")
ALLOWED_LICENSE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".pdf"}
MAX_LICENSE_BYTES = 10 * 1024 * 1024  # 10 MB


def _get_google_client_id() -> str:
    return os.getenv("GOOGLE_CLIENT_ID", "").strip()


from typing import Union


def _find_doctor(db: Session, ref: Union[int, str, None], verified_only: bool = False):
    if ref is None or str(ref).strip() == "":
        return None
    s = str(ref).strip()
    q = db.query(Doctor)
    if verified_only:
        q = q.filter(Doctor.is_verified == True)
    doc = q.filter(Doctor.public_id == s).first()
    if not doc and s.isdigit():
        doc = q.filter(Doctor.id == int(s)).first()
    return doc


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str
    full_name: str
    role: str  # "patient" | "doctor"
    doctor_id: Union[int, str, None] = None
    license_number: str | None = None   # self-reported, when role == "doctor"
    medical_council: str | None = None  # e.g. "Telangana State Medical Council"


class ChangeDoctorRequest(BaseModel):
    doctor_id: Union[int, str]


class GoogleAuthRequest(BaseModel):
    id_token: str
    role: str | None = None
    doctor_id: Union[int, str, None] = None
    license_number: str | None = None
    medical_council: str | None = None


def _verify_google_token(token: str) -> dict:
    client_id = _get_google_client_id()
    if not client_id:
        raise HTTPException(503, "Google Sign-In is not configured on this server")
    try:
        from google.oauth2 import id_token as google_id_token
        from google.auth.transport import requests as google_requests
    except ImportError:
        raise HTTPException(500, "Server missing google-auth dependency")
    try:
        info = google_id_token.verify_oauth2_token(
            token, google_requests.Request(), client_id, clock_skew_in_seconds=60
        )
        if not info.get("email") or not info.get("email_verified", False):
            raise HTTPException(401, "Google account email is not verified")
        return info
    except HTTPException:
        raise
    except Exception as e:
        print(f"[google-auth error] {type(e).__name__}: {e}")
        raise HTTPException(401, f"Google token verification failed: {e}")


@router.get("/config")
def auth_config():
    return {"google_client_id": _get_google_client_id() or None}


@router.get("/doctors")
def list_doctors(db: Session = Depends(get_db)):
    """Public list for the patient signup dropdown and change-doctor picker.
    Only ADMIN-VERIFIED doctors show up here — a freshly self-registered
    doctor account is invisible to patients until approved."""
    doctors = db.query(Doctor).join(User).filter(Doctor.is_verified == True).all()
    return [{"doctor_id": d.public_id or str(d.id), "full_name": d.user.full_name, "specialty": d.specialty} for d in doctors]


@router.post("/register")
def register(req: RegisterRequest, db: Session = Depends(get_db)):
    if req.role not in ("patient", "doctor"):
        raise HTTPException(400, "role must be 'patient' or 'doctor'")
    if not req.full_name.strip():
        raise HTTPException(400, "Full name is required")
    if len(req.password) < 6:
        raise HTTPException(400, "Password must be at least 6 characters")
    if db.query(User).filter(User.email == req.email).first():
        raise HTTPException(400, "Email already registered")
    assigned_doc = None
    if req.role == "patient" and req.doctor_id is not None and str(req.doctor_id).strip() != "":
        assigned_doc = _find_doctor(db, req.doctor_id, verified_only=True)
        if not assigned_doc:
            raise HTTPException(400, "Selected doctor not found or not verified")

    user = User(email=req.email, hashed_password=hash_password(req.password),
                role=req.role, full_name=req.full_name.strip())
    db.add(user)
    db.flush()

    if req.role == "patient":
        db.add(Patient(user_id=user.id, assigned_doctor_id=assigned_doc.id if assigned_doc else None))
    else:
        db.add(Doctor(user_id=user.id, license_number=req.license_number,
                      medical_council=req.medical_council, is_verified=False))
    db.commit()
    db.refresh(user)

    token = create_access_token({"sub": str(user.id), "role": user.role})
    return {
        "access_token": token, "token_type": "bearer",
        "user_id": user.id, "role": user.role, "full_name": user.full_name,
        "is_verified": False if user.role == "doctor" else True,
    }


@router.post("/login")
def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == form_data.username).first()
    if not user or not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(401, "Incorrect email or password")
    token = create_access_token({"sub": str(user.id), "role": user.role})
    resp = {"access_token": token, "token_type": "bearer", "user_id": user.id, "role": user.role, "full_name": user.full_name}
    if user.role == "doctor":
        doctor = db.query(Doctor).filter(Doctor.user_id == user.id).first()
        resp["is_verified"] = doctor.is_verified if doctor else False
    return resp


@router.get("/me")
def get_me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    resp = {"user_id": user.id, "email": user.email, "role": user.role, "full_name": user.full_name}
    if user.role == "doctor":
        doctor = db.query(Doctor).filter(Doctor.user_id == user.id).first()
        resp["is_verified"] = doctor.is_verified if doctor else False
    return resp


@router.post("/google")
def google_auth(req: GoogleAuthRequest, db: Session = Depends(get_db)):
    info = _verify_google_token(req.id_token)
    email = info["email"].lower().strip()
    full_name = (info.get("name") or email.split("@")[0]).strip()

    user = db.query(User).filter(User.email == email).first()
    if user:
        token = create_access_token({"sub": str(user.id), "role": user.role})
        resp = {
            "access_token": token, "token_type": "bearer",
            "user_id": user.id, "role": user.role, "full_name": user.full_name,
        }
        if user.role == "doctor":
            doctor = db.query(Doctor).filter(Doctor.user_id == user.id).first()
            resp["is_verified"] = doctor.is_verified if doctor else False
        return resp

    if not req.role:
        return {"needs_onboarding": True, "email": email, "full_name": full_name}

    if req.role not in ("patient", "doctor"):
        raise HTTPException(400, "role must be 'patient' or 'doctor'")
    assigned_doc = None
    if req.role == "patient" and req.doctor_id is not None and str(req.doctor_id).strip() != "":
        assigned_doc = _find_doctor(db, req.doctor_id, verified_only=True)
        if not assigned_doc:
            raise HTTPException(400, "Selected doctor not found or not verified")

    user = User(
        email=email,
        hashed_password=hash_password(secrets.token_hex(32)),
        role=req.role,
        full_name=full_name,
    )
    db.add(user)
    db.flush()
    if req.role == "patient":
        db.add(Patient(user_id=user.id, assigned_doctor_id=assigned_doc.id if assigned_doc else None))
    else:
        db.add(Doctor(user_id=user.id, license_number=req.license_number,
                      medical_council=req.medical_council, is_verified=False))
    db.commit()
    db.refresh(user)

    token = create_access_token({"sub": str(user.id), "role": user.role})
    return {
        "access_token": token, "token_type": "bearer",
        "user_id": user.id, "role": user.role, "full_name": user.full_name,
        "is_verified": False if user.role == "doctor" else True,
    }


@router.post("/doctor/upload-license")
async def upload_license(file: UploadFile = File(...), user: User = Depends(require_role("doctor")),
                         db: Session = Depends(get_db)):
    """Doctor uploads their license certificate (image or PDF) for admin review."""
    doctor = db.query(Doctor).filter(Doctor.user_id == user.id).first()
    if not doctor:
        raise HTTPException(404, "Doctor profile not found")
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ALLOWED_LICENSE_EXTS:
        raise HTTPException(400, "Unsupported license file type. Upload JPG, PNG, WEBP, or PDF.")
    raw = await file.read()
    if len(raw) > MAX_LICENSE_BYTES:
        raise HTTPException(400, "License file too large (max 10 MB)")
    os.makedirs(LICENSE_DIR, exist_ok=True)
    fname = f"{secrets.token_hex(8)}{ext}"
    path = os.path.join(LICENSE_DIR, fname)
    with open(path, "wb") as f:
        f.write(raw)
    doctor.license_doc_path = path
    db.commit()
    return {"status": "uploaded"}


@router.post("/patient/change-doctor")
def change_doctor(req: ChangeDoctorRequest, user: User = Depends(require_role("patient")),
                  db: Session = Depends(get_db)):
    patient = db.query(Patient).filter(Patient.user_id == user.id).first()
    if not patient:
        raise HTTPException(404, "Patient profile not found")
    doctor = _find_doctor(db, req.doctor_id, verified_only=True)
    if not doctor:
        raise HTTPException(400, "Selected doctor not found or not verified")
    patient.assigned_doctor_id = doctor.id
    patient.assigned_at = datetime.utcnow()
    db.commit()
    return {"status": "updated", "doctor_id": doctor.public_id or str(doctor.id), "doctor_name": doctor.user.full_name}


@router.get("/doctor/status")
def doctor_status(user: User = Depends(require_role("doctor")), db: Session = Depends(get_db)):
    doctor = db.query(Doctor).filter(Doctor.user_id == user.id).first()
    if not doctor:
        raise HTTPException(404, "Doctor profile not found")
    return {"is_verified": doctor.is_verified}
